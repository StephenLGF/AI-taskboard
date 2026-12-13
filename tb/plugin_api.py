"""JSON stdin/stdout adapter used by the DSH TB console Host.

This module only composes the existing store, worker, setup configuration and
Pipeline primitives.  It deliberately has no queue or scheduler of its own.
"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from tb.attachments import MAX_PLAN_REQUEST_BYTES
from tb.config import (
    CLAUDE_FIELDS,
    ConfigConflict,
    claude_settings,
    load_config,
    save_config,
    task_executor,
    worker_config,
)
from tb.drift import drift_report
from tb.dsh import register_setup_provider
from tb.context_metrics import build_context_metrics
from tb.paths import DATA_DIR, STATUSES, TIERS
from tb.pipeline import (
    delete_pipeline,
    is_allowed_step_failure,
    list_pipelines,
    load_pipeline,
    pause_pipeline,
    reconcile_state,
    record_goal_check,
    resume_pipeline,
    retry_pipeline,
    submit_pipeline,
)
from tb.review import request_step_review
from tb.runlog import read_execution
from tb.store import (
    TaskStateConflict,
    cancel_task,
    counts,
    enqueue_task,
    requeue_task,
    find_task,
    iter_tasks,
)
from tb.worker import maybe_autostart, start_worker, stop_worker, worker_status

MAX_REQUEST_BYTES = 1024 * 1024
TASK_SUMMARY_FIELDS = (
    "id",
    "tier",
    "executor",
    "title",
    "status",
    "created_at",
    "updated_at",
    "started_at",
    "finished_at",
    "worker",
    "attempt_id",
    "manual",
    "artifact",
    "error",
    "pipeline_id",
    "step_id",
)
STEP_DETAIL_FIELDS = (
    "id",
    "title",
    "status",
    "tier",
    "items",
    "deliverables",
    "files",
    "changes",
    "artifact",
    "accept",
    "scope",
    "error",
)
SETUP_FIELDS = (
    "provider",
    "model",
    "dsh_provider",
    "dsh_profile",
    "dsh_home",
    "dsh_timeout_seconds",
    "use_proxy",
    "proxy_url",
)
WORKER_FIELDS = frozenset(
    {
        "pid",
        "running",
        "starting",
        "worker",
        "current_task",
        "current_title",
        "current_tasks",
        "tier",
        "model",
        "provider",
        "concurrency",
        "heartbeat_at",
        "idle_since",
        "stopped_at",
    }
)
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
MAX_OUTPUT_STEPS = 20
MAX_OUTPUT_FILES = 20
MAX_GOAL_CHECK_NOTE = 200
MAX_FILE_PATH = 1000
MAX_FILE_PREVIEW_BYTES = 256 * 1024


class ApiError(ValueError):
    """A stable, client-safe API failure."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _data_dir() -> Path:
    return Path(os.environ.get("TB_DATA_DIR", DATA_DIR)).expanduser()


def _is_secret_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    return normalized in {
        "api_key",
        "authorization",
        "cookie",
        "credentials",
        "dsh_api_key",
        "password",
        "secret",
        "token",
    } or normalized.endswith(("_api_key", "_password", "_secret", "_token"))


def _public(value: Any) -> Any:
    """Remove internal fields and secret values without changing TB state."""
    if isinstance(value, dict):
        return {
            str(key): _public(item)
            for key, item in value.items()
            if not str(key).startswith("_") and not _is_secret_key(str(key))
        }
    if isinstance(value, list):
        return [_public(item) for item in value]
    return value


def _public_pipeline(pipeline: Any) -> Any:
    """Return client-safe pipeline JSON without bulky internal step baselines."""
    cleaned = _public(pipeline)
    if not isinstance(cleaned, dict):
        return cleaned
    cleaned.pop("baseline", None)
    steps = cleaned.get("steps")
    if isinstance(steps, list):
        for step in steps:
            if isinstance(step, dict):
                step.pop("baseline", None)
    return cleaned


def _task_summary(task: dict[str, Any]) -> dict[str, Any]:
    # An allowlist is intentional: prompt, workspace, result and arbitrary
    # future metadata must not accidentally become part of overview responses.
    return {field: _public(task.get(field)) for field in TASK_SUMMARY_FIELDS}


def _plan_public(task: dict[str, Any]) -> dict[str, Any] | None:
    plan = task.get("plan")
    if not isinstance(plan, dict):
        return None
    return {
        "task_id": task.get("id"),
        "task_status": task.get("status"),
        "status": plan.get("status"),
        "goal": plan.get("goal"),
        "workspace": plan.get("workspace"),
        "workspaces": plan.get("workspaces") or ([plan["workspace"]] if plan.get("workspace") else []),
        "pipeline_id": plan.get("pipeline_id"),
        "error": plan.get("error"),
        "title": plan.get("title"),
        "attachments": plan.get("attachments", []),
        "fallback": plan.get("fallback"),
        "created_at": task.get("created_at"),
        "updated_at": task.get("updated_at"),
        "started_at": task.get("started_at"),
        "finished_at": task.get("finished_at"),
    }


def _worker_settings(config: dict[str, Any], tier: str) -> dict[str, Any]:
    resolved = worker_config(config, tier)
    settings = {field: _public(resolved.get(field)) for field in SETUP_FIELDS}
    # This is the editable DSH target configuration, not a legacy executor's
    # credentials/route.  A legacy tier opens as a safe DSH-default form.
    if resolved.get("provider") != "dsh":
        settings["model"] = ""
        settings["dsh_provider"] = ""
    settings["provider"] = "dsh"
    if not settings.get("model"):
        settings["dsh_provider"] = ""
    return settings


def _public_worker(value: dict[str, Any]) -> dict[str, Any]:
    return {key: _public(value[key]) for key in sorted(WORKER_FIELDS) if key in value}


def _is_scratch_workspace(path_str: str) -> bool:
    normalized = path_str.replace("\\", "/")
    return (
        "/.tb/attachments/" in normalized
        or normalized.endswith("/.tb/attachments")
        or "/.tb/runs/" in normalized
        or "/.tb/artifacts/" in normalized
    )


def _dsh_homes(config: dict[str, Any]) -> list[Path]:
    homes: list[Path] = []
    seen: set[str] = set()

    def add(raw: Any) -> None:
        if not isinstance(raw, (str, Path)) or not str(raw).strip():
            return
        try:
            resolved = Path(raw).expanduser().resolve()
        except OSError:
            return
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            homes.append(resolved)

    if os.environ.get("DSH_HOME"):
        add(os.environ["DSH_HOME"])
    workers = config.get("workers") if isinstance(config, dict) else None
    if isinstance(workers, dict):
        for tier in TIERS:
            entry = workers.get(tier)
            if isinstance(entry, dict) and entry.get("dsh_home"):
                add(entry["dsh_home"])
    add(Path.home() / ".dsh")
    return homes


def _read_dsh_workspaces(config: dict[str, Any]) -> list[str]:
    """Read workspace paths directly from DSH's ``storages/workspace.json``."""
    found: list[str] = []
    seen: set[str] = set()
    for home in _dsh_homes(config):
        storage = home / "storages" / "workspace.json"
        try:
            if not storage.is_file():
                continue
            payload = json.loads(storage.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        tables = payload.get("tables")
        raw_workspaces = tables.get("workspaces") if isinstance(tables, dict) else None
        if not isinstance(raw_workspaces, dict):
            continue
        global_meta = payload.get("global")
        ordered_ids: list[str] = []
        if isinstance(global_meta, dict) and isinstance(global_meta.get("workspaceIds"), list):
            ordered_ids.extend(str(item) for item in global_meta["workspaceIds"])
        for ws_id in raw_workspaces:
            ws_key = str(ws_id)
            if ws_key not in ordered_ids:
                ordered_ids.append(ws_key)
        for ws_id in ordered_ids:
            record = raw_workspaces.get(ws_id)
            if not isinstance(record, dict):
                continue
            raw_path = record.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                continue
            if raw_path not in seen:
                seen.add(raw_path)
                found.append(raw_path)
    return found


def _discover_workspaces(
    config: dict[str, Any],
    plans: list[dict[str, Any]],
    pipelines: list[dict[str, Any]],
    *,
    limit: int = 50,
) -> list[str]:
    """Collect workspaces from DSH ``workspace.json`` plus recent TB plans/pipelines."""
    ordered: list[str] = []
    seen: set[str] = set()

    def add(raw: Any) -> None:
        if not isinstance(raw, str) or not raw.strip():
            return
        try:
            resolved = str(Path(raw).expanduser().resolve())
        except OSError:
            return
        if resolved in seen or _is_scratch_workspace(resolved):
            return
        try:
            if not Path(resolved).is_dir():
                return
        except OSError:
            return
        seen.add(resolved)
        ordered.append(resolved)

    for raw_path in _read_dsh_workspaces(config):
        add(raw_path)
        if len(ordered) >= limit:
            return ordered[:limit]
    for item in plans:
        add(item.get("workspace"))
        for ws in item.get("workspaces") or []:
            add(ws)
        if len(ordered) >= limit:
            return ordered[:limit]
    for item in pipelines:
        add(item.get("workspace"))
        for ws in item.get("workspaces") or []:
            add(ws)
        if len(ordered) >= limit:
            return ordered[:limit]
    return ordered[:limit]


def _plan_state(plan: dict[str, Any], pipeline: dict[str, Any] | None) -> str | None:
    if pipeline is not None:
        return pipeline.get("status")
    if plan.get("task_status") == "canceled":
        return "canceled"
    return plan.get("status")


def _last_line(value: Any) -> str:
    lines = [line.strip() for line in str(value or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _progress_files(value: Any) -> list[dict[str, Any]]:
    """A bounded listing of a done step's declared output files."""
    files: list[dict[str, Any]] = []
    if not isinstance(value, list):
        return files
    for item in value:
        if len(files) >= MAX_OUTPUT_FILES:
            break
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if not isinstance(path, str) or not path.strip():
            continue
        size = item.get("size")
        if isinstance(size, bool) or not isinstance(size, int):
            size = 0
        files.append({"path": path, "size": size})
    return files


def _progress_changes(value: Any) -> dict[str, Any]:
    """Normalize a step change record to the documented progress shape."""
    result: dict[str, Any] = {
        "counts": {"added": 0, "modified": 0, "deleted": 0},
        "added": [],
        "modified": [],
        "deleted": [],
    }
    if not isinstance(value, dict):
        return result
    raw_counts = value.get("counts")
    for key in ("added", "modified", "deleted"):
        count = raw_counts.get(key) if isinstance(raw_counts, dict) else None
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            paths = value.get(key)
            count = len(paths) if isinstance(paths, list) else 0
        result["counts"][key] = count
        paths = value.get(key)
        if isinstance(paths, list):
            result[key] = [str(path) for path in paths[:MAX_OUTPUT_FILES]]
    return result


def _progress_outputs(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    outputs: list[dict[str, Any]] = []
    for step in steps:
        if step.get("status") != "done":
            continue
        outputs.append(
            {
                "step_id": step.get("id"),
                "title": step.get("title"),
                "files": _progress_files(step.get("files")),
                "changes": _progress_changes(step.get("changes")),
                "artifact": _public(step.get("artifact")),
            }
        )
        if len(outputs) >= MAX_OUTPUT_STEPS:
            break
    return outputs


def _empty_drift() -> dict[str, Any]:
    return {"signals": [], "goal_check": None}


def _drift_summary(pipeline: dict[str, Any] | None) -> dict[str, Any]:
    """The compact drift block shown beside a plan's progress.

    ``goal_check`` is the last explicit acknowledgement stored on the Pipeline.
    A missing or malformed pipeline yields the same empty block, never an error.
    """
    if pipeline is None:
        return _empty_drift()
    try:
        report = drift_report(pipeline)
    except Exception:
        return _empty_drift()
    signals = report.get("signals")
    if not isinstance(signals, list):
        signals = []
    return {
        "signals": [_public(item) for item in signals if isinstance(item, dict)],
        "goal_check": _public(pipeline.get("goal_check")),
    }


def _plan_progress(
    plan: dict[str, Any],
    pipeline: dict[str, Any] | None,
    tasks_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if pipeline is None:
        return {
            "state": _plan_state(plan, None),
            "done": 0,
            "total": 0,
            "attention": [],
            "retryable": False,
            "review_step": None,
            "started_at": plan.get("created_at"),
            "finished_at": None,
            "updated_at": plan.get("updated_at"),
            "outputs": [],
            "drift": _empty_drift(),
        }

    steps = [step for step in (pipeline.get("steps") or []) if isinstance(step, dict)]
    total = len(steps)
    done = sum(1 for step in steps if step.get("status") == "done")

    attention: list[dict[str, Any]] = []
    gate = pipeline.get("gate")
    gate_failed = isinstance(gate, dict) and gate.get("status") == "failed"
    step_limit = 4 if gate_failed else 5
    for step in steps:
        if step.get("status") in {"failed", "rejected", "canceled", "input_blocked", "needs_input"}:
            error = step.get("error")
            attention.append(
                {
                    "id": step.get("id"),
                    "title": step.get("title"),
                    "status": step.get("status"),
                    "error": str(error)[:200] if error is not None else None,
                }
            )
            if len(attention) >= step_limit:
                break
    if gate_failed:
        attention.append(
            {
                "id": "gate",
                "title": "收尾验收",
                "status": "failed",
                "error": _last_line(gate.get("output"))[:200],
            }
        )

    retryable = gate_failed or any(
        step.get("status") in {"failed", "rejected", "canceled"} for step in steps
    )

    review_step = None
    for step in steps:
        if step.get("status") != "rejected" or not step.get("task_id"):
            continue
        reviews = [item for item in (step.get("reviews") or []) if isinstance(item, dict)]
        if any(item.get("status") in {"pending", "running"} for item in reviews):
            continue
        review_step = step.get("id")
        break

    finished_at = None
    if pipeline.get("status") == "done":
        candidates: list[datetime] = []
        for step in steps:
            task = tasks_by_id.get(str(step.get("task_id") or ""))
            if task and task.get("finished_at"):
                parsed = _parse_time(task.get("finished_at"))
                if parsed is not None:
                    candidates.append(parsed)
        if isinstance(gate, dict) and gate.get("at"):
            parsed = _parse_time(gate.get("at"))
            if parsed is not None:
                candidates.append(parsed)
        if candidates:
            latest = max(candidates)
            finished_at = latest.isoformat(timespec="seconds")

    return {
        "state": _plan_state(plan, pipeline),
        "done": done,
        "allowed_failures": sum(is_allowed_step_failure(step) for step in steps),
        "total": total,
        "attention": attention,
        "retryable": retryable,
        "review_step": review_step,
        "started_at": plan.get("created_at"),
        "finished_at": finished_at,
        "updated_at": pipeline.get("updated_at") or plan.get("updated_at"),
        "outputs": _progress_outputs(steps),
        "drift": _drift_summary(pipeline),
    }


def _overview(data_dir: Path) -> dict[str, Any]:
    reconcile_state(data_dir, autostart=True)
    config = load_config(data_dir / "config.yaml")
    # One Worker serves every model tier.  Runtime state and editable tier
    # routes are separate objects; neither creates a per-tier Worker.
    worker = _public_worker(worker_status(data_dir))
    tiers = {tier: _worker_settings(config, tier) for tier in TIERS}
    tasks = sorted(
        iter_tasks(data_dir),
        key=lambda task: (
            str(task.get("updated_at") or task.get("created_at") or ""),
            str(task.get("id") or ""),
        ),
        reverse=True,
    )
    raw_counts = counts(data_dir)
    task_status = dict(raw_counts.get("task_status") or {})
    by_tier = dict(raw_counts.get("by_tier") or {})
    if not by_tier:
        by_tier = {
            tier: {
                status: int(raw_counts.get(tier, {}).get(status, 0))
                for status in STATUSES
            }
            for tier in TIERS
        }
    pipelines = [_public_pipeline(item) for item in list_pipelines(data_dir)]
    pipelines_by_id = {
        str(item.get("id")): item for item in pipelines if item.get("id")
    }
    tasks_by_id = {str(task.get("id")): task for task in tasks if task.get("id")}
    plans = [item for item in (_plan_public(task) for task in tasks) if item][:40]
    for plan in plans:
        pipeline = pipelines_by_id.get(str(plan.get("pipeline_id") or ""))
        plan["progress"] = _plan_progress(plan, pipeline, tasks_by_id)
    return {
        "worker": worker,
        "tiers": tiers,
        "config": {"claude_cli": {tier: claude_settings(config, tier) for tier in TIERS}},
        "workspaces": _discover_workspaces(config, plans, pipelines),
        "tasks": [_task_summary(task) for task in tasks[:100]],
        "pipelines": pipelines,
        "plans": plans,
        "counts": {"task_status": task_status, "by_tier": by_tier},
    }


def _text(value: Any, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ApiError("BAD_REQUEST", f"{field} 必须是字符串")
    return str(value).strip()


def _timeout(value: Any) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ApiError("BAD_REQUEST", "dsh_timeout_seconds 必须是大于等于 0 的有限数值")
    if not math.isfinite(value) or value < 0:
        raise ApiError("BAD_REQUEST", "dsh_timeout_seconds 必须是大于等于 0 的有限数值")
    return value


def _use_proxy(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ApiError("BAD_REQUEST", f"{field} 必须是布尔值")
    return value


def _proxy_patch(patch: dict[str, Any], field: str) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    if "use_proxy" in patch:
        normalized["use_proxy"] = _use_proxy(patch["use_proxy"], f"{field}.use_proxy")
    if "proxy_url" in patch:
        value = patch["proxy_url"]
        if value is not None and not isinstance(value, str):
            raise ApiError("BAD_REQUEST", f"{field}.proxy_url 必须是字符串")
        normalized["proxy_url"] = str(value or "").strip()
    return normalized


def _save_setup(request: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    key = "tiers" if "tiers" in request else "workers"
    patches = request.get(key)
    if not isinstance(patches, dict) or not patches:
        raise ApiError("BAD_REQUEST", f"{key} 必须是非空对象")
    unknown = set(patches) - set(TIERS)
    if unknown:
        raise ApiError("BAD_REQUEST", f"未知档位: {', '.join(sorted(map(str, unknown)))}")
    for tier, patch in patches.items():
        if not isinstance(patch, dict):
            raise ApiError("BAD_REQUEST", f"{key}.{tier} 必须是对象")
        provider = _text(patch.get("provider", "dsh"), f"{key}.{tier}.provider").lower()
        if provider != "dsh":
            raise ApiError("BAD_REQUEST", f"{key}.{tier}.provider 必须是 dsh")

    path = data_dir / "config.yaml"
    # Always reload immediately before editing.  save_config performs an
    # additive merge and the revision check prevents a stale browser tab from
    # overwriting a concurrent Setup/CLI update.
    config = load_config(path)
    updated_workers = dict(config.get("workers") or {})
    for tier, patch in patches.items():
        current = dict(updated_workers.get(tier) or {})
        previous_provider = str(current.get("executor") or current.get("provider") or "stub").lower()
        was_dsh = previous_provider in {"dsh", "deepseek-harness", "agent"}
        current["provider"] = "dsh"
        if "executor" in current:
            current["executor"] = "dsh"
        for field in ("dsh_provider", "dsh_profile", "dsh_home"):
            if field in patch:
                current[field] = _text(patch[field], f"{key}.{tier}.{field}")
        if "model" in patch:
            current["model"] = _text(patch["model"], f"{key}.{tier}.model")
        else:
            current.setdefault("model", "")
            if not was_dsh:
                current["model"] = ""
        if not current["model"]:
            # Empty model is the DSH/Profile default, not the previously
            # selected explicit provider/model route.
            current["dsh_provider"] = ""
        if "dsh_timeout_seconds" in patch:
            current["dsh_timeout_seconds"] = _timeout(patch["dsh_timeout_seconds"])
        current.update(_proxy_patch(patch, f"{key}.{tier}"))
        updated_workers[tier] = current

    for tier in patches:
        register_setup_provider(updated_workers[tier], data_dir)
    save_config(
        {**config, "workers": updated_workers},
        path,
        expected_revision=int(config.get("config_revision", 0)),
    )
    latest = load_config(path)
    return {
        key: {
            tier: _worker_settings(latest, tier)
            for tier in TIERS
        }
    }


def _save_config(request: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    executor = request.get("executor")
    if executor != "claude_cli":
        raise ApiError("BAD_REQUEST", "config_save 的 executor 必须是 claude_cli")
    path = data_dir / "config.yaml"
    config = load_config(path)
    tiers = request.get("tiers")
    if not isinstance(tiers, dict) or not tiers or set(tiers) - set(TIERS):
        raise ApiError("BAD_REQUEST", "tiers 必须按 high、mid、low 配置")
    normalized_tiers: dict[str, dict[str, Any]] = {}
    for tier, patch in tiers.items():
        if not isinstance(patch, dict) or not patch or set(patch) - set(CLAUDE_FIELDS):
            raise ApiError("BAD_REQUEST", f"tiers.{tier} 必须包含有效的 Claude CLI 配置项")
        normalized = dict(patch)
        for field in set(CLAUDE_FIELDS) - {"use_proxy", "proxy_url"}:
            if field in normalized:
                normalized[field] = _text(normalized[field], f"tiers.{tier}.{field}")
        normalized.update(_proxy_patch(normalized, f"tiers.{tier}"))
        normalized_tiers[tier] = normalized
    save_config({"claude_cli": normalized_tiers}, path, expected_revision=config["config_revision"])
    latest = load_config(path)
    return {"claude_cli": {tier: claude_settings(latest, tier) for tier in TIERS}}


def _optional_tier(request: dict[str, Any]) -> str | None:
    """Resolve an optional ``tier`` while accepting the legacy ``queue`` alias."""
    tier = request.get("tier")
    queue = request.get("queue")
    if tier in (None, "") and queue in (None, ""):
        return None
    if tier not in (None, "") and queue not in (None, "") and tier != queue:
        raise ApiError("BAD_REQUEST", f"tier={tier!r} 与 queue={queue!r} 别名不一致")
    chosen = tier if tier not in (None, "") else queue
    if chosen not in TIERS:
        raise ApiError("BAD_REQUEST", "tier 必须是 high、mid 或 low")
    return str(chosen)


def _required_id(request: dict[str, Any]) -> str:
    value = request.get("id")
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise ApiError("BAD_REQUEST", "id 必须是有效的 TB/Pipeline ID")
    return value


def _enqueue(request: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    tier = _optional_tier(request) or "mid"
    title = _text(request.get("title"), "title")
    prompt = _text(request.get("prompt"), "prompt")
    if not title or not prompt:
        raise ApiError("BAD_REQUEST", "title 和 prompt 不能为空")
    workspace = Path(
        _text(request.get("workspace"), "workspace") or str(Path.cwd())
    ).expanduser().resolve()
    if not workspace.is_dir():
        raise ApiError("BAD_REQUEST", f"workspace 不存在: {workspace}")
    manual = request.get("manual", False)
    if not isinstance(manual, bool):
        raise ApiError("BAD_REQUEST", "manual 必须是布尔值")
    meta: dict[str, Any] = {"workspace": str(workspace), "manual": manual}
    if request.get("executor") is not None:
        meta["executor"] = task_executor(request["executor"])
    if "accept_command" in request and request["accept_command"] is not None:
        raw_command = request["accept_command"]
        if isinstance(raw_command, str):
            argv = shlex.split(raw_command)
        elif isinstance(raw_command, list) and all(isinstance(item, str) for item in raw_command):
            argv = list(raw_command)
        else:
            raise ApiError("BAD_REQUEST", "accept_command 必须是命令字符串或 argv 字符串数组")
        if not argv:
            raise ApiError("BAD_REQUEST", "accept_command 不能为空")
        meta["accept"] = {"type": "command", "argv": argv}
    task = enqueue_task(tier, title, prompt, data_dir, meta=meta)
    if not manual:
        maybe_autostart(data_dir)
    return _public(task)


def _cancel(request: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    task = cancel_task(_required_id(request), data_dir)
    # Keep Pipeline state in step with the same core transition used after
    # Worker/external settlement.  This is reconciliation, not new scheduling.
    from tb.pipeline import on_task_settled

    on_task_settled(str(task["id"]), data_dir)
    return _public(task)


def _step_review(request: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    step_id = request.get("step")
    if not isinstance(step_id, str) or not SAFE_ID.fullmatch(step_id):
        raise ApiError("BAD_REQUEST", "step 必须是有效的步骤 ID")
    tier = _optional_tier(request) or "high"
    executor = request.get("executor")
    return _public(
        request_step_review(
            _required_id(request),
            step_id,
            data_dir,
            tier=tier,
            executor=task_executor(executor) if executor is not None else None,
        )
    )


def _empty_execution(attempt_id: str = "") -> dict[str, Any]:
    """The runlog shape used when there is no attempt to read."""
    return {
        "attempt_id": attempt_id,
        "found": False,
        "event_count": 0,
        "tool_calls": 0,
        "event_types": {},
        "events": [],
        "stderr_tail": "",
        "truncated": False,
    }


def _execution_detail(task: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    """Keep execution optional: a missing/corrupt run log never fails detail."""
    attempt_id = task.get("attempt_id")
    if not isinstance(attempt_id, str) or not attempt_id.strip():
        return _empty_execution()
    try:
        execution = read_execution(task, data_dir)
        if not isinstance(execution, dict):
            return _empty_execution(attempt_id.strip())
        return _public(execution)
    except Exception:
        # This is a read-only side panel; detail must still render even when a
        # log is unreadable or its path cannot be resolved.
        return _empty_execution(attempt_id.strip())


def _optional_pipeline(pipeline_id: str, data_dir: Path) -> dict[str, Any] | None:
    """Load a pipeline for read-only detail without failing on a bad file."""
    try:
        pipeline = load_pipeline(pipeline_id, data_dir)
    except Exception:
        return None
    return pipeline if isinstance(pipeline, dict) else None


def _step_detail(task: dict[str, Any], data_dir: Path) -> dict[str, Any] | None:
    """Return only the documented snapshot fields for a pipeline step."""
    pipeline_id = task.get("pipeline_id")
    step_id = task.get("step_id")
    if not isinstance(pipeline_id, str) or not pipeline_id.strip():
        return None
    if not isinstance(step_id, str) or not step_id.strip():
        return None
    pipeline = _optional_pipeline(pipeline_id.strip(), data_dir)
    if pipeline is None:
        return None
    steps = pipeline.get("steps")
    if not isinstance(steps, list):
        return None
    for step in steps:
        if not isinstance(step, dict) or str(step.get("id")) != step_id.strip():
            continue
        detail = {field: _public(step.get(field)) for field in STEP_DETAIL_FIELDS}
        if step.get("allow_failure") is True:
            detail["allow_failure"] = True
        return detail
    return None


def _task_detail(task_id: str, data_dir: Path) -> dict[str, Any]:
    task = find_task(task_id, data_dir)
    if task is None:
        raise FileNotFoundError(f"task not found: {task_id}")
    # For automatic Pipeline tasks the acceptance outcome lives on the step,
    # including older completed tasks with no acceptance field of their own.
    if task.get("pipeline_id") and task["status"] == "done":
        pipeline = _optional_pipeline(str(task["pipeline_id"]), data_dir)
        steps = pipeline.get("steps") if pipeline else None
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                continue
            if step.get("id") == task.get("step_id") and step.get("task_id") == task_id:
                adoption = step.get("review_adoption")
                adoption = adoption if isinstance(adoption, dict) else {}
                status = step.get("status")
                if status == "done" and adoption.get("attempt_id") == task.get("attempt_id") and adoption:
                    task["acceptance"] = {
                        "attempt_id": task.get("attempt_id"),
                        "status": "done",
                        "error": None,
                        "review_adoption": adoption,
                    }
                elif status in {"done", "rejected"} and not task.get("acceptance"):
                    task["acceptance"] = {
                        "attempt_id": task.get("attempt_id"),
                        "status": status,
                        "error": step.get("error"),
                    }
                break
    detail = _public(task)
    step = _step_detail(task, data_dir)
    if not isinstance(detail.get("context_metrics"), dict):
        # Legacy records did not persist a metric block. Derive the same null-
        # tolerant schema on read, using the step's verdict when one exists.
        verdict = None
        if isinstance(step, dict) and step.get("status") in {"done", "rejected"}:
            verdict = str(step.get("status"))
        detail["context_metrics"] = build_context_metrics(
            task,
            final_acceptance=verdict,
        )
    detail["execution"] = _execution_detail(task, data_dir)
    detail["step"] = step
    return detail


def _host_artifact_path(task: dict[str, Any], raw_path: str, data_dir: Path) -> Path:
    """Resolve only the current step's Host-persisted ``.txt`` artifact."""
    if not Path(raw_path).is_absolute() or raw_path.startswith("~"):
        raise ApiError("BAD_REQUEST", "Host 产物必须使用绝对路径")
    base = (data_dir / "artifacts").expanduser().resolve()
    candidate = Path(raw_path).expanduser().resolve()
    try:
        relative = candidate.relative_to(base)
    except ValueError as exc:
        raise ApiError("BAD_REQUEST", "Host 产物不能指向 artifacts 之外") from exc
    expected_pipeline = str(task.get("pipeline_id") or "")
    expected_step = str(task.get("step_id") or "")
    if (
        len(relative.parts) != 2
        or relative.suffix != ".txt"
        or relative.parts[0] != expected_pipeline
        or relative.stem != expected_step
    ):
        raise ApiError("BAD_REQUEST", "Host 产物不属于当前步骤")
    return candidate


def _task_file(request: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    """Read one workspace file named by the task detail panel, read-only.

    Paths are relative to the task workspace and must stay inside it after
    resolution, so a crafted request cannot walk out with ``..`` or an absolute
    path. Content is capped and binary data is reported without a body.
    """
    task_id = _required_id(request)
    task = find_task(task_id, data_dir)
    if task is None:
        raise FileNotFoundError(f"task not found: {task_id}")
    raw_path = request.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ApiError("BAD_REQUEST", "path 不能为空")
    rel_path = raw_path.strip()
    if len(rel_path) > MAX_FILE_PATH:
        raise ApiError("BAD_REQUEST", f"path 不能超过 {MAX_FILE_PATH} 字符")
    if "\x00" in rel_path:
        raise ApiError("BAD_REQUEST", "path 不能包含空字符")
    host_artifact = request.get("host_artifact", False)
    if not isinstance(host_artifact, bool):
        raise ApiError("BAD_REQUEST", "host_artifact 必须是布尔值")
    if host_artifact:
        candidate = _host_artifact_path(task, rel_path, data_dir)
        rel_path = str(candidate)
    else:
        if Path(rel_path).is_absolute() or rel_path.startswith("~"):
            raise ApiError("BAD_REQUEST", "path 必须是工作目录内的相对路径")
        if ".." in Path(rel_path).parts:
            raise ApiError("BAD_REQUEST", "path 不能指向工作目录之外")
        workspace = task.get("workspace")
        if not isinstance(workspace, str) or not workspace.strip():
            raise ApiError("BAD_REQUEST", "任务没有工作目录")
        base = Path(workspace).expanduser().resolve()
        if not base.is_dir():
            raise ApiError("NOT_FOUND", "工作目录不存在")
        candidate = (base / rel_path).resolve()
        try:
            candidate.relative_to(base)
        except ValueError as exc:
            raise ApiError("BAD_REQUEST", "path 不能指向工作目录之外") from exc
    if not candidate.is_file():
        raise ApiError("NOT_FOUND", f"文件不存在: {rel_path}")
    try:
        size = candidate.stat().st_size
        with candidate.open("rb") as handle:
            data = handle.read(MAX_FILE_PREVIEW_BYTES + 1)
    except OSError as exc:
        raise ApiError("IO_ERROR", f"无法读取文件: {rel_path}") from exc
    truncated = len(data) > MAX_FILE_PREVIEW_BYTES
    if truncated:
        data = data[:MAX_FILE_PREVIEW_BYTES]
    binary = b"\x00" in data[:1024]
    content = ""
    if not binary:
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            if truncated:
                # A byte cap may split a UTF-8 code point. Keep the preview
                # readable rather than mislabeling ordinary text as binary.
                content = data.decode("utf-8", errors="replace")
            else:
                binary = True
    return {
        "path": rel_path,
        "size": size,
        "truncated": truncated,
        "binary": binary,
        "content": content,
    }


def _pipeline_check(request: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    """Read drift for a Pipeline and optionally acknowledge the goal check."""
    pipeline_id = _required_id(request)
    ack = request.get("ack", False)
    if not isinstance(ack, bool):
        raise ApiError("BAD_REQUEST", "ack 必须是布尔值")
    raw_note = request.get("note")
    if raw_note is None:
        note = ""
    elif isinstance(raw_note, str):
        note = raw_note.strip()
    else:
        raise ApiError("BAD_REQUEST", "note 必须是字符串")
    if len(note) > MAX_GOAL_CHECK_NOTE:
        raise ApiError("BAD_REQUEST", f"note 不能超过 {MAX_GOAL_CHECK_NOTE} 字")
    try:
        pipeline = load_pipeline(pipeline_id, data_dir)
    except FileNotFoundError as exc:
        raise ApiError("NOT_FOUND", f"pipeline not found: {pipeline_id}") from exc
    if ack:
        # record_goal_check owns the lock/load/save boundary; this action only
        # records the acknowledgement and never advances a step or the graph.
        pipeline = record_goal_check(pipeline_id, note, data_dir)
    return {
        "drift": _public(drift_report(pipeline)),
        "goal_check": _public(pipeline.get("goal_check")),
        "acked": ack,
    }


def _worker_stop(request: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    # Accept a legacy tier/queue hint but always act on the one Worker.
    _optional_tier(request)
    stop_worker(data_dir)
    return _public_worker(worker_status(data_dir))


def _worker_start(request: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    # Omission means the one Worker; a legacy queue/tier is never a process
    # selector and is ignored after validation.
    _optional_tier(request)
    return _public_worker(start_worker(data_dir))


def dispatch(request: dict[str, Any], data_dir: Path | None = None) -> Any:
    """Execute one contract action and return its unwrapped ``data`` value."""
    if not isinstance(request, dict):
        raise ApiError("BAD_REQUEST", "请求必须是 JSON 对象")
    action = request.get("action")
    if not isinstance(action, str) or not action:
        raise ApiError("BAD_REQUEST", "action 不能为空")
    resolved_dir = (data_dir or _data_dir()).expanduser()
    if action == "overview":
        return _overview(resolved_dir)
    if action == "save_setup":
        return _save_setup(request, resolved_dir)
    if action == "config_save":
        return _save_config(request, resolved_dir)
    if action == "enqueue":
        return _enqueue(request, resolved_dir)
    if action == "cancel":
        return _cancel(request, resolved_dir)
    if action == "worker_start":
        return _worker_start(request, resolved_dir)
    if action == "worker_stop":
        return _worker_stop(request, resolved_dir)
    if action == "plan_submit":
        from tb.brain import submit_goal

        plan_tier = _optional_tier(request) or "high"
        plan_executor = request.get("executor")
        task = submit_goal(
            request.get("goal"),
            request.get("workspace"),
            resolved_dir,
            request.get("attachments"),
            workspaces=request.get("workspaces"),
            tier=plan_tier,
            executor=task_executor(plan_executor) if plan_executor is not None else None,
        )
        view = _plan_public(task)
        if view is None:
            raise ApiError("INTERNAL_ERROR", "规划任务缺少 plan 状态")
        return view
    if action == "pipeline_submit":
        document = request.get("document")
        if not isinstance(document, dict):
            raise ApiError("BAD_REQUEST", "document 必须是 Pipeline JSON 对象")
        return _public_pipeline(submit_pipeline(document, resolved_dir))
    if action == "pipeline_pause":
        note = request.get("note") or ""
        if not isinstance(note, str):
            raise ApiError("BAD_REQUEST", "note 必须是文本")
        return _public_pipeline(
            pause_pipeline(_required_id(request), resolved_dir, note=note)
        )
    if action == "pipeline_resume":
        return _public_pipeline(resume_pipeline(_required_id(request), resolved_dir))
    if action == "pipeline_check":
        return _pipeline_check(request, resolved_dir)
    if action == "pipeline_delete":
        return _public(delete_pipeline(_required_id(request), resolved_dir))
    if action == "task_retry":
        return _public(requeue_task(_required_id(request), resolved_dir, tier=_optional_tier(request)))
    if action == "pipeline_retry":
        return _public_pipeline(retry_pipeline(
            _required_id(request),
            resolved_dir,
            tier=_optional_tier(request),
            timeout_seconds=request.get("timeout_seconds"),
        ))
    if action == "step_review":
        return _step_review(request, resolved_dir)
    if action == "task":
        return _task_detail(_required_id(request), resolved_dir)
    if action == "file":
        return _task_file(request, resolved_dir)
    if action == "pipeline":
        return _public_pipeline(load_pipeline(_required_id(request), resolved_dir))
    raise ApiError("UNKNOWN_ACTION", f"未知 action: {action}")


def handle_request(request: Any, data_dir: Path | None = None) -> dict[str, Any]:
    """Convert every domain failure to the single contract response shape."""
    try:
        return {"ok": True, "data": dispatch(request, data_dir)}
    except ApiError as exc:
        return {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
    except ConfigConflict as exc:
        return {"ok": False, "error": {"code": "CONFIG_CONFLICT", "message": str(exc)}}
    except TaskStateConflict as exc:
        return {"ok": False, "error": {"code": "STATE_CONFLICT", "message": str(exc)}}
    except FileNotFoundError as exc:
        return {"ok": False, "error": {"code": "NOT_FOUND", "message": str(exc)}}
    except ValueError as exc:
        return {"ok": False, "error": {"code": "BAD_REQUEST", "message": str(exc)}}
    except OSError as exc:
        return {"ok": False, "error": {"code": "IO_ERROR", "message": str(exc)}}
    except Exception as exc:  # Keep stdout a protocol channel, never a traceback.
        return {
            "ok": False,
            "error": {"code": "INTERNAL_ERROR", "message": f"{type(exc).__name__}: {exc}"},
        }


def main(argv: list[str] | None = None) -> int:
    """Read exactly one JSON value and write exactly one JSON response."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments:
        response = {
            "ok": False,
            "error": {"code": "BAD_REQUEST", "message": "tb api 不接受命令行参数"},
        }
    else:
        try:
            raw = sys.stdin.buffer.read(MAX_PLAN_REQUEST_BYTES + 1)
            if len(raw) > MAX_PLAN_REQUEST_BYTES:
                raise ApiError("PAYLOAD_TOO_LARGE", "附件请求超过 14 MiB")
            request = json.loads(raw.decode("utf-8"))
            if len(raw) > MAX_REQUEST_BYTES and not (
                isinstance(request, dict) and request.get("action") == "plan_submit"
            ):
                raise ApiError("PAYLOAD_TOO_LARGE", "请求体超过 1MB")
            response = handle_request(request)
        except ApiError as exc:
            response = {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            error = ({"code": "PAYLOAD_TOO_LARGE", "message": "请求体超过 1MB"}
                     if len(raw) > MAX_REQUEST_BYTES else {"code": "INVALID_JSON", "message": str(exc)})
            response = {"ok": False, "error": error}
    sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
    return 0


__all__ = ["dispatch", "handle_request", "main"]
