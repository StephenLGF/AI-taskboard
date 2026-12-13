from __future__ import annotations

import json
import os
import shutil
import signal
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from tb.config import (
    load_config,
    persisted_task_executor,
    resolve_api_key,
    worker_concurrency,
    worker_config,
)
from tb.dsh import ExecutionResult, execute_claude, execute_dsh, terminate_active
from tb.paths import (
    DATA_DIR,
    TIERS,
    ensure_layout,
    worker_log_path,
    worker_pid_path,
    worker_state_path,
)
from tb.store import (
    TaskStateConflict,
    claim_next,
    fail_task,
    find_task,
    finish_task,
    iter_tasks,
    now_iso,
    pending_count,
    settle_submission,
)
from tb.task_policy import build_execution_prompt


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _data_dir_for(tier: str | Path | None, data_dir: Path) -> Path:
    """Accept the legacy tier argument without letting it choose a file path."""
    if isinstance(tier, Path):
        return tier
    if isinstance(tier, str) and tier not in TIERS:
        return Path(tier)
    return Path(data_dir)


def read_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def worker_status(tier: str | Path | None = None, data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """Return the one Worker's state.

    A ``tier`` string is accepted for callers that still pass a model tier, but
    it is ignored: high/mid/low never select a worker state file.
    """
    data_dir = _data_dir_for(tier, data_dir)
    ensure_layout(data_dir)
    pid_path = worker_pid_path(data_dir)
    state = read_json(worker_state_path(data_dir)) or {}
    pid = None
    if pid_path.exists():
        try:
            pid = int(pid_path.read_text(encoding="utf-8").strip() or "0")
        except ValueError:
            pid = None
    running = bool(pid and _pid_alive(pid))
    state.update({"pid": pid if running else None, "running": running})
    if not running:
        state.setdefault("current_task", None)
        state.setdefault("current_title", None)
        state.setdefault("tier", None)
    return state


def all_worker_statuses(data_dir: Path = DATA_DIR) -> dict[str, dict[str, Any]]:
    """Compatibility view: one process serves every model tier.

    The runtime state is identical for all tiers; only the task's own tier
    chooses the model.
    """
    data_dir = Path(data_dir)
    status = worker_status(data_dir=data_dir)
    return {tier: dict(status) for tier in TIERS}


def stop_worker(
    tier: str | Path | None = None,
    data_dir: Path = DATA_DIR,
    timeout: float = 8.0,
) -> bool:
    data_dir = _data_dir_for(tier, data_dir)
    status = worker_status(data_dir=data_dir)
    pid = status.get("pid")
    if not status.get("running") or not pid:
        _cleanup_pid(data_dir)
        return False
    os.kill(int(pid), signal.SIGTERM)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _pid_alive(int(pid)):
            _cleanup_pid(data_dir)
            return True
        time.sleep(0.1)
    os.kill(int(pid), signal.SIGKILL)
    _cleanup_pid(data_dir)
    return True


def _cleanup_pid(data_dir: Path) -> None:
    pid_path = worker_pid_path(data_dir)
    if pid_path.exists():
        pid_path.unlink()
    state_path = worker_state_path(data_dir)
    state = read_json(state_path) or {}
    state.update(
        {
            "running": False,
            "pid": None,
            "current_task": None,
            "current_title": None,
            "tier": None,
            "stopped_at": now_iso(),
        }
    )
    write_json(state_path, state)


def start_worker(tier: str | Path | None = None, data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """Start the single Worker process.

    The optional tier argument is a legacy no-op; it never starts a per-tier
    process or writes a per-tier file.
    """
    data_dir = _data_dir_for(tier, data_dir)
    status = worker_status(data_dir=data_dir)
    if status.get("running"):
        return status
    ensure_layout(data_dir)
    log_path = worker_log_path(data_dir)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    package_root = str(Path(__file__).resolve().parents[1])
    env = os.environ.copy()
    env["PYTHONPATH"] = package_root + os.pathsep + env.get("PYTHONPATH", "")
    env["TB_DATA_DIR"] = str(data_dir)
    import subprocess
    log_fp = open(log_path, "a", encoding="utf-8")
    proc = subprocess.Popen(
        [python, "-m", "tb.worker"],
        stdout=log_fp,
        stderr=log_fp,
        env=env,
        start_new_session=True,
        cwd=package_root,
    )
    log_fp.close()
    for _ in range(20):
        time.sleep(0.05)
        status = worker_status(data_dir=data_dir)
        if status.get("running"):
            return status
    return {"pid": proc.pid, "running": _pid_alive(proc.pid), "starting": True}


_LOG_LOCK = threading.Lock()


def append_log(message: str, data_dir: Path = DATA_DIR) -> None:
    path = worker_log_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOG_LOCK:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{now_iso()} {message}\n")


class StopRequested(Exception):
    pass


def run_worker_loop(data_dir: Path | None = None) -> int:
    """Drain the single pending queue in arrival order with one process.

    Up to ``worker_concurrency`` tasks execute concurrently in worker threads.
    The claimed task's ``tier`` only chooses which model configuration runs it.
    """
    data_dir = Path(data_dir or Path(os.environ.get("TB_DATA_DIR", DATA_DIR)))
    ensure_layout(data_dir)
    stop = {"flag": False}
    wake_event = threading.Event()
    state_lock = threading.Lock()
    active: dict[str, dict[str, Any]] = {}
    threads: set[threading.Thread] = set()

    def _handle(signum: int, _frame: object) -> None:
        stop["flag"] = True
        terminate_active()
        wake_event.set()

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    pid_path = worker_pid_path(data_dir)
    pid_path.write_text(str(os.getpid()), encoding="utf-8")
    cfg = load_config(data_dir / "config.yaml")
    worker_name = f"worker-{os.getpid()}"
    limit = worker_concurrency(cfg)
    idle_timeout = int(cfg.get("idle_timeout_seconds") or 120)
    poll_interval = float(cfg.get("poll_interval_seconds") or 2)
    idle_since = time.time()
    idle_since_iso = now_iso()

    def write_state_locked() -> None:
        items = list(active.values())
        first = items[0] if items else None
        payload = {
            "pid": os.getpid(),
            "running": True,
            "worker": worker_name,
            "current_task": first["id"] if first else None,
            "current_title": first["title"] if first else None,
            "current_tasks": [dict(item) for item in items],
            "tier": first["tier"] if first else None,
            "model": first["model"] if first else "",
            "provider": first["provider"] if first else "stub",
            "concurrency": limit,
            "heartbeat_at": now_iso(),
            "idle_since": None if items else idle_since_iso,
        }
        write_json(worker_state_path(data_dir), payload)

    def write_state() -> None:
        with state_lock:
            write_state_locked()

    def _run_one(task: dict[str, Any]) -> None:
        nonlocal idle_since, idle_since_iso
        task_id = str(task["id"])
        tier = str(task["tier"])
        try:
            cfg = load_config(data_dir / "config.yaml")
            task_cfg = resolve_task_config(task, cfg)
            executor = str(task_cfg.get("executor") or "dsh")
            with state_lock:
                if task_id in active:
                    active[task_id].update(
                        {
                            "model": task_cfg.get("resolved_model") or task_cfg.get("model") or "",
                            "provider": task_cfg.get("provider") or "stub",
                        }
                    )
                    write_state_locked()
            route_note = f" model={task_cfg.get('resolved_model') or task_cfg.get('model') or '-'}"
            append_log(
                f"claimed {task_id} {task.get('title')} executor={executor} tier={tier}{route_note}",
                data_dir,
            )
            result, precomputed_error, accept_retries = _execute_with_accept_retry(task, task_cfg, data_dir)
            status = _finish_execution(
                task,
                result,
                data_dir,
                precomputed_error=precomputed_error,
                accept_retries=accept_retries,
            )
            append_log(
                f"{status} {task_id} executor={result.executor} tool_calls={result.tool_calls}"
                + (f" accept_retries={accept_retries}" if accept_retries else ""),
                data_dir,
            )
        except TaskStateConflict as exc:
            append_log(f"ignored late result {task_id}: {exc}", data_dir)
        except Exception as exc:  # noqa: BLE001
            try:
                fail_task(
                    task_id,
                    f"{type(exc).__name__}: {exc}",
                    data_dir,
                    attempt_id=task.get("attempt_id"),
                )
                append_log(f"failed {task_id}: {exc}\n{traceback.format_exc()}", data_dir)
            except FileNotFoundError:
                # Pipeline deletion intentionally removes task records while
                # an executor may still be returning its final result.
                append_log(f"ignored result for deleted task {task_id}", data_dir)
            except TaskStateConflict as conflict:
                append_log(f"ignored late failure {task_id}: {conflict}", data_dir)
        try:
            from tb.pipeline import on_task_settled

            on_task_settled(task_id, data_dir)
        except Exception as exc:  # noqa: BLE001
            append_log(f"pipeline settle failed {task_id}: {exc}", data_dir)
        finally:
            with state_lock:
                active.pop(task_id, None)
                if not active:
                    idle_since = time.time()
                    idle_since_iso = now_iso()
                write_state_locked()
            wake_event.set()

    write_state()
    append_log(f"worker started pid={os.getpid()} concurrency={limit}", data_dir)
    try:
        while not stop["flag"]:
            try:
                cfg = load_config(data_dir / "config.yaml")
                limit = worker_concurrency(cfg)
                idle_timeout = int(cfg.get("idle_timeout_seconds") or 120)
                poll_interval = float(cfg.get("poll_interval_seconds") or 2)
            except Exception as exc:  # noqa: BLE001
                append_log(f"config reload failed: {exc}", data_dir)

            threads = {t for t in threads if t.is_alive()}

            while not stop["flag"]:
                with state_lock:
                    has_slot = len(active) < limit
                if not has_slot:
                    break
                # One queue: the oldest pending task wins, regardless of tier.
                task = claim_next(None, worker_name, data_dir)
                if task is None:
                    break
                task_id = str(task["id"])
                with state_lock:
                    active[task_id] = {
                        "id": task_id,
                        "title": task.get("title"),
                        "tier": str(task["tier"]),
                        "model": "",
                        "provider": "stub",
                    }
                    idle_since = time.time()
                    write_state_locked()
                thread = threading.Thread(
                    target=_run_one,
                    args=(task,),
                    name=f"tb-task-{task_id}",
                    daemon=True,
                )
                threads.add(thread)
                thread.start()

            with state_lock:
                active_count = len(active)
                if active_count > 0:
                    idle_since = time.time()
                write_state_locked()

            if active_count == 0:
                # A parked task does not occupy this slot; idle workers also
                # drive its deadline and can still claim any other ready work.
                if (time.time() - idle_since >= idle_timeout
                        and next(iter_tasks(data_dir, status="needs_input"), None) is None):
                    append_log(f"idle for {idle_timeout}s, exiting", data_dir)
                    break

            wake_event.wait(timeout=poll_interval)
            wake_event.clear()
    finally:
        for thread in list(threads):
            thread.join(timeout=15.0)
        if pid_path.exists():
            try:
                if pid_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                    pid_path.unlink()
            except OSError:
                pass
        write_json(
            worker_state_path(data_dir),
            {
                "pid": None,
                "running": False,
                "worker": worker_name,
                "current_task": None,
                "current_title": None,
                "current_tasks": [],
                "tier": None,
                "concurrency": limit,
                "stopped_at": now_iso(),
            },
        )
        append_log("worker stopped", data_dir)
    return 0


_NEXT_TIER = {"high": "mid", "mid": "low"}
_CAPACITY_MARKERS = (
    "subscription sharing usage limit",
    "usage limit",
    "rate limit",
    "api error (429)",
    "api error: 429",
    "http 429",
    "insufficient_quota",
    "quota exceeded",
    "resource_exhausted",
    "too many requests",
    "quota reached",
    "individual quota",
    "quota exhausted",
    "out of quota",
    "exceeded your",
)
_TRANSIENT_MARKERS = (
    "api error: 5",
    "api error (500)",
    "api error (502)",
    "api error (503)",
    "api error (504)",
    "http 500",
    "http 502",
    "http 503",
    "http 504",
    "服务暂时不可用",
    "service unavailable",
    "bad gateway",
    "gateway timeout",
    "inference gateway",
    "overloaded",
    "eligibility check failed",
    "connection refused",
    "connection reset",
    ": eof",
    "unexpected eof",
)


def _service_unavailable(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _TRANSIENT_MARKERS)


def resolve_task_config(task: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Resolve the execution route for one task from its requested executor."""
    tier = str(task["tier"])
    explicit = task.get("executor")
    return worker_config(config, tier, persisted_task_executor(explicit))


def _capacity_limited(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _CAPACITY_MARKERS)


def _route(wcfg: dict[str, Any]) -> tuple[str, str]:
    provider = str(wcfg.get("provider") or "").strip().lower()
    if provider == "claude_cli":
        return ("claude_cli", str(wcfg.get("model") or "").strip())
    return (str(wcfg.get("dsh_provider") or "").strip(), str(wcfg.get("model") or "").strip())


def _fallback_worker(tier: str, current: dict[str, Any], data_dir: Path) -> dict[str, Any] | None:
    """Use the next configured DSH tier when the current subscription is exhausted."""
    if not (Path(data_dir) / "config.yaml").is_file():
        return None
    config = load_config(Path(data_dir) / "config.yaml")
    seen = {_route(current)}
    while True:
        tier = _NEXT_TIER.get(tier)
        if not tier:
            return None
        alt = worker_config(config, tier)
        if str(alt.get("provider") or "").strip().lower() != "dsh":
            continue
        route = _route(alt)
        if not route[0] or route in seen:
            seen.add(route)
            continue
        return alt


_UNCHECKED = object()


def _acceptance_verdict(error: Any) -> dict[str, Any]:
    """Store only an acceptance verdict and a bounded, redacted reason."""
    if error is None:
        return {"status": "passed", "error": None}
    from tb.guardrails import redact_text

    reason = redact_text(str(error)).strip()
    return {"status": "rejected", "error": reason[-500:]}


def _accept_retry_limit(task: dict[str, Any], data_dir: Path) -> int:
    raw = task.get("accept_retry_limit")
    if raw is None:
        cfg = load_config(Path(data_dir) / "config.yaml")
        raw = cfg.get("accept_retry_limit", 1)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 0
    return max(0, min(value, 3))


def _preview_acceptance_error(task: dict[str, Any], result_text: str, data_dir: Path) -> str | None:
    if task.get("pipeline_id"):
        from tb.pipeline import preview_step_acceptance

        return preview_step_acceptance(task, result_text, data_dir)
    if isinstance(task.get("plan"), dict):
        from tb.brain import preview_plan_acceptance

        return preview_plan_acceptance(task, result_text)
    if task.get("accept"):
        from tb.pipeline import check_accept

        return check_accept(task["accept"], result_text, default_cwd=task.get("workspace"))
    return None


def _readonly_violation(before: dict[str, list[int]] | None, workspace: Any) -> str | None:
    if before is None or not workspace:
        return None
    from tb.changes import diff as diff_changes, snapshot as snapshot_changes

    delta = diff_changes(before, snapshot_changes(workspace))
    touched: list[str] = []
    for key in ("added", "modified", "deleted"):
        touched.extend(delta.get(key) or [])
    if not touched:
        return None
    preview = ", ".join(touched[:10])
    more = f" 等共 {len(touched)} 处" if len(touched) > 10 else ""
    return f"只读任务违反约束，修改了工作区文件: {preview}{more}"


def _workspace_request(task: dict[str, Any], result: ExecutionResult) -> dict[str, Any] | None:
    if not task.get("pipeline_id"):
        return None
    from tb.workspace_requests import from_final

    return result.workspace_request if result.workspace_request is not None else from_final(result.text)


def _execute_with_accept_retry(
    task: dict[str, Any],
    task_cfg: dict[str, Any],
    data_dir: Path,
) -> tuple[ExecutionResult, Any, int]:
    """Run one task and retry with exact acceptance error feedback when rejected."""
    provider = str(task_cfg.get("provider") or "").strip().lower()
    label = "Claude Code CLI" if provider == "claude_cli" else "DSH"
    raw_timeout = task.get("timeout_seconds")
    if raw_timeout is None:
        raw_timeout = task_cfg.get("dsh_timeout_seconds")
    timeout_budget = float(raw_timeout) if raw_timeout is not None else 0.0
    deadline = time.monotonic() + timeout_budget if timeout_budget > 0 else None

    def execute_within_budget(attempt: dict[str, Any]) -> ExecutionResult:
        if deadline is None:
            return execute_task(attempt, task_cfg, data_dir)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"{label} 执行超过 {timeout_budget:g} 秒（含验收重试）")
        bounded = dict(attempt)
        # Acceptance retries share the task's original budget instead of each
        # starting another full DSH/Claude timeout window.
        bounded["timeout_seconds"] = remaining
        try:
            return execute_task(bounded, task_cfg, data_dir)
        except TimeoutError as exc:
            raise TimeoutError(
                f"{label} 执行超过 {timeout_budget:g} 秒（含验收重试）"
            ) from exc

    readonly_before: dict[str, list[int]] | None = None
    if task.get("readonly") and task.get("workspace"):
        from tb.changes import snapshot as snapshot_changes

        readonly_before = snapshot_changes(task["workspace"])
    result = execute_within_budget(task)
    readonly_error = _readonly_violation(readonly_before, task.get("workspace"))
    if readonly_error is not None:
        return result, readonly_error, 0
    if _workspace_request(task, result) is not None:
        return result, _UNCHECKED, 0
    if result.input_request is not None:
        return result, _UNCHECKED, 0
    if task.get("input_enabled"):
        from tb.step_input import from_final

        if from_final(result.text) is not None:
            return result, _UNCHECKED, 0
    limit = _accept_retry_limit(task, data_dir)
    if limit <= 0:
        return result, _UNCHECKED, 0

    retries = 0
    error = _preview_acceptance_error(task, result.text, data_dir)
    accept_configured = bool(
        task.get("accept") or task.get("pipeline_id") or isinstance(task.get("plan"), dict)
    )
    history: dict[str, Any] | None = None
    if accept_configured:
        history = {"first": _acceptance_verdict(error), "final": _acceptance_verdict(error)}
    while error is not None and retries < limit:
        current = find_task(str(task["id"]), data_dir)
        if (
            current is None
            or current.get("status") != "running"
            or current.get("attempt_id") != task.get("attempt_id")
        ):
            raise TaskStateConflict(f"task {task['id']} is no longer active; accept retry aborted")
        retries += 1
        prev = task.get("retry_feedback")
        attempt = int(prev.get("attempt") or 0) + 1 if isinstance(prev, dict) else 1
        task["retry_feedback"] = {
            "attempt": attempt,
            "previous_status": "rejected",
            "reason": str(error).strip()[-1200:],
            "recorded_at": now_iso(),
        }
        append_log(
            f"accept retry {retries}/{limit} for {task['id']}: {error.splitlines()[0][:200]}",
            data_dir,
        )
        result = execute_within_budget(task)
        readonly_error = _readonly_violation(readonly_before, task.get("workspace"))
        if readonly_error is not None:
            if history is not None:
                history["final"] = None
                result.acceptance_history = history
            return result, readonly_error, retries
        if _workspace_request(task, result) is not None:
            if history is not None:
                history["final"] = None
                result.acceptance_history = history
            return result, _UNCHECKED, retries
        if result.input_request is not None:
            if history is not None:
                history["final"] = None
                result.acceptance_history = history
            return result, _UNCHECKED, retries
        if task.get("input_enabled"):
            from tb.step_input import from_final

            if from_final(result.text) is not None:
                if history is not None:
                    history["final"] = None
                    result.acceptance_history = history
                return result, _UNCHECKED, retries
        error = _preview_acceptance_error(task, result.text, data_dir)
    if history is not None:
        history["final"] = _acceptance_verdict(error)
        result.acceptance_history = history
    return result, error, retries


def _finish_execution(
    task: dict[str, Any],
    result: ExecutionResult,
    data_dir: Path,
    *,
    precomputed_error: Any = _UNCHECKED,
    accept_retries: int = 0,
) -> str:
    metadata = result.metadata()
    if accept_retries > 0:
        metadata["accept_retries"] = accept_retries
    request = _workspace_request(task, result)
    if request is not None:
        from tb.workspace_requests import park

        return park(
            task, request, metadata, data_dir,
            side_effect_free=(result.tool_calls == 0 or result.side_effect_free is True),
        )
    if result.input_request is not None or task.get("input_enabled"):
        from tb.step_input import from_final, park

        request = result.input_request if result.input_request is not None else from_final(result.text)
        if request is not None:
            return park(task, request, metadata, data_dir)
    # Pipeline settlement already runs the step's acceptance and maintains its
    # rejected-step state. Run standalone acceptance before marking its task done.
    if (task.get("accept") or task.get("readonly")) and not task.get("pipeline_id"):
        if precomputed_error is _UNCHECKED:
            if task.get("accept"):
                from tb.pipeline import check_accept

                error = check_accept(task["accept"], result.text, default_cwd=task.get("workspace"))
            else:
                error = None
        else:
            error = precomputed_error
        settled = settle_submission(
            task["id"], None, result.text, error, data_dir,
            attempt_id=task["attempt_id"], execution=metadata,
        )
    elif task.get("pipeline_id") and precomputed_error is None:
        # Acceptance already passed during worker pre-check; record verdict so
        # on_task_settled does not re-run the command while still checking
        # deliverables, changes, scope, and pipeline gate.
        settled = settle_submission(
            task["id"], None, result.text, None, data_dir,
            attempt_id=task["attempt_id"], execution=metadata,
        )
    else:
        settled = finish_task(
            task["id"], result.text, data_dir,
            attempt_id=task["attempt_id"], execution=metadata,
        )
    return settled["status"]


def execute_task(task: dict[str, Any], wcfg: dict[str, Any], data_dir: Path = DATA_DIR) -> ExecutionResult:
    tier = str(task["tier"])
    first_route = _route(wcfg)
    seen = {first_route}
    current = wcfg
    pending: list[dict[str, Any]] = []
    while True:
        try:
            result = _execute_configured(task, current, data_dir)
        except Exception as exc:
            provider = str(current.get("provider") or "").strip().lower()
            text = str(exc).lower()
            capacity_limited = _capacity_limited(exc)
            # A region-blocked API cannot run the task, but an arbitrary 400
            # (e.g. invalid request parameters) is not a fallback signal.
            region_blocked = "user location is not supported for the api use" in text
            if not (region_blocked or capacity_limited or _service_unavailable(exc)):
                raise

            if provider == "dsh":
                # Exhaust configured lower DSH tiers before giving up.
                candidate = current
                next_tier = str(current.get("tier") or tier)
                while (candidate := _fallback_worker(next_tier, candidate, data_dir)) is not None:
                    next_tier = str(candidate["tier"])
                    if _route(candidate) not in seen:
                        pending.insert(0, candidate)
                        break

            while pending:
                alt = pending.pop(0)
                route = _route(alt)
                if route in seen:
                    continue
                reason = "region" if region_blocked else "quota" if capacity_limited else "service"
                append_log(f"{reason} fallback {'/'.join(_route(current))} -> {'/'.join(route)}", data_dir)
                seen.add(route)
                current = alt
                break
            else:
                raise
        else:
            if _route(current) != first_route:
                result.fallback_from = "/".join(first_route)
                result.fallback_to = "/".join(_route(current))
            return result


def _execute_configured(task: dict[str, Any], wcfg: dict[str, Any], data_dir: Path = DATA_DIR) -> ExecutionResult:
    tier = str(task["tier"])
    provider = str(wcfg.get("provider") or "stub").strip().lower()
    model = str(wcfg.get("model") or "").strip()
    prompt = build_execution_prompt(task)
    if provider in {"stub", "dry-run", "dryrun", ""}:
        return ExecutionResult(
            text=(
                f"[stub:{tier}] model={model or 'unset'}\n"
                f"title: {task['title']}\n"
                "LLM is not connected yet. Run `tb setup` to select a DSH Agent profile.\n"
            ),
            executor="stub",
        )
    if provider in {"openai", "openai_compatible", "openai-compatible"}:
        return ExecutionResult(text=_call_openai_compatible(prompt, wcfg, model), executor="openai")
    if provider in {"dsh", "deepseek-harness", "agent"}:
        return execute_dsh(task, wcfg, data_dir)
    if provider == "claude_cli":
        return execute_claude(task, wcfg, data_dir)
    raise ValueError(f"unsupported provider: {provider}")


def _call_openai_compatible(prompt: str, wcfg: dict[str, Any], model: str) -> str:
    if not model:
        raise ValueError("workers.*.model is empty")
    base_url = str(wcfg.get("base_url") or "").rstrip("/")
    if not base_url:
        raise ValueError("workers.*.base_url is empty")
    api_key = resolve_api_key(wcfg)
    if not api_key:
        raise ValueError(
            f"API key not found: set {wcfg.get('api_key_env')} for the legacy executor, or run tb setup to switch to DSH"
        )
    url = base_url + "/chat/completions"
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LLM HTTP {exc.code}: {detail}") from exc
    choices = payload.get("choices") or []
    if not choices:
        raise RuntimeError("LLM returned no choices")
    message = choices[0].get("message") or {}
    content = message.get("content")
    if not content:
        raise RuntimeError("LLM returned empty content")
    return str(content)


def maybe_autostart(tier: str | Path | None = None, data_dir: Path = DATA_DIR) -> dict[str, Any] | None:
    """Start the single Worker when ordinary pending tasks exist.

    ``tier`` is a legacy no-op: one Worker drains every tier and the claimed
    task's own tier chooses the model.
    """
    data_dir = _data_dir_for(tier, data_dir)
    cfg = load_config(Path(data_dir) / "config.yaml")
    if not cfg.get("auto_start_workers", True):
        return None
    waiting = sum(
        pending_count(name, data_dir, include_manual=False)
        for name in TIERS
    )
    if waiting <= 0:
        return None
    if worker_status(data_dir=data_dir).get("running"):
        return None
    return start_worker(data_dir=data_dir)


if __name__ == "__main__":
    # `start_worker` launches this module directly so the Worker does not need
    # the CLI (and its unrelated command imports) to be loadable.
    raise SystemExit(run_worker_loop())
