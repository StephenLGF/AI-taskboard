"""Run one task in a supervised DeepSeek Harness headless session."""

from __future__ import annotations

import json
import os
import queue
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib import request
from urllib.parse import urlsplit

from tb.config import resolve_api_key
from tb.runlog import ToolCallCounter
from tb.store import FileLock, now_iso
from tb.task_policy import build_execution_prompt


@dataclass
class ExecutionResult:
    text: str
    executor: str
    session_id: str | None = None
    tool_calls: int = 0
    events_path: str | None = None
    stderr_path: str | None = None
    fallback_from: str | None = None
    fallback_to: str | None = None
    input_request: dict[str, Any] | None = None
    workspace_request: dict[str, Any] | None = None
    # True only when every observed tool is known to be read-only.  None means
    # the caller did not provide enough evidence for safe exit-and-requeue.
    side_effect_free: bool | None = None
    model: str | None = None
    usage: dict[str, int] | None = None
    diagnostics: list[str] = field(default_factory=list)
    # First/final acceptance probes captured during automatic accept retries.
    # Only verdicts and errors are stored here; context text never is.
    acceptance_history: dict[str, Any] | None = None

    def metadata(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "executor": self.executor,
            "session_id": self.session_id,
            "tool_calls": self.tool_calls,
            "events_path": self.events_path,
            "stderr_path": self.stderr_path,
        }
        if self.model:
            data["model"] = self.model
        if self.usage:
            data["usage"] = dict(self.usage)
        if self.acceptance_history:
            data["acceptance_history"] = dict(self.acceptance_history)
        if self.fallback_from or self.fallback_to:
            data["fallback_from"] = self.fallback_from
            data["fallback_to"] = self.fallback_to
        if self.diagnostics:
            data["diagnostics"] = list(self.diagnostics)
        return data


_ACTIVE_LOCK = threading.Lock()
_ACTIVE: dict[int, subprocess.Popen[str]] = {}


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def runtime_path(task_id: str, data_dir: Path) -> Path:
    return data_dir / "runs" / task_id / "runtime.json"


def _update_runtime(path: Path, **changes: Any) -> None:
    value: dict[str, Any] = {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    value.update(changes)
    value["updated_at"] = now_iso()
    _write_json(path, value)


def dsh_command(wcfg: dict[str, Any]) -> list[str]:
    configured = str(wcfg.get("dsh_command") or os.environ.get("TB_DSH_COMMAND") or "").strip()
    if configured:
        command = shlex.split(configured)
        if not command:
            raise ValueError("dsh_command 不能为空")
        return command
    executable = shutil.which("dsh")
    if executable:
        return [executable]

    cli = Path("/Applications/DSH Desktop.app/Contents/Resources/app/node_modules/@deepseek-ai/dsh/lib/bin.js")
    bundled_node = Path.home() / ".dsh/dsh-runtimes/dsh-plugin-desktop-primary-runtime/dependencies/node/bin/node"
    node = str(bundled_node) if os.access(bundled_node, os.X_OK) else shutil.which("node")
    if cli.exists() and node:
        return [node, str(cli)]
    raise ValueError("找不到 dsh；请安装 DSH 或设置 TB_DSH_COMMAND / workers.<queue>.dsh_command")


def setup_home(wcfg: dict[str, Any], data_dir: Path | None = None) -> Path:
    fallback = data_dir / "dsh-home" if data_dir is not None else Path.home() / ".dsh"
    home = str(wcfg.get("dsh_home") or "").strip() or os.environ.get("DSH_HOME") or fallback
    return Path(home).expanduser().resolve()


def _dsh_environment(wcfg: dict[str, Any], data_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    home = str(wcfg.get("dsh_home") or "").strip()
    if home:
        env["DSH_HOME"] = str(Path(home).expanduser().resolve())
    else:
        env.setdefault("DSH_HOME", str(data_dir / "dsh-home"))
    provider = str(wcfg.get("dsh_provider") or "deepseek-official")
    target = str(wcfg.get("dsh_api_key_env") or ("DEEPSEEK_API_KEY" if provider == "deepseek-official" else ""))
    if target and (api_key := resolve_api_key(wcfg, data_dir)):
        env[target] = api_key
    base_url = str(wcfg.get("base_url") or "").strip()
    if base_url and provider == "deepseek-official":
        env["DEEPSEEK_BASE_URL"] = base_url.rstrip("/")
    return env


def apply_model_proxy(env: dict[str, str], settings: dict[str, Any]) -> None:
    if not settings.get("use_proxy"):
        return
    proxy = settings.get("proxy_url")
    if not proxy:
        proxies = request.getproxies()
        proxy = proxies.get("https") or proxies.get("http")
        # NO_PROXY alone can cause getproxies() to skip the macOS settings.
        if not proxy and hasattr(request, "getproxies_macosx_sysconf"):
            proxies = request.getproxies_macosx_sysconf()
            proxy = proxies.get("https") or proxies.get("http")
    if not proxy:
        raise ValueError("已开启模型代理，但未找到 HTTP 或 HTTPS 代理。请在模型配置中填写代理地址。")
    try:
        address = urlsplit(proxy)
        if address.scheme not in ("http", "https") or not address.hostname:
            raise ValueError
        _ = address.port
    except ValueError:
        raise ValueError("模型代理地址无效，需要 HTTP 或 HTTPS 代理地址。") from None

    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env[key] = proxy
    env["NODE_USE_ENV_PROXY"] = "1"
    bypass = dict.fromkeys(
        part.strip()
        for value in (env.get("no_proxy", ""), env.get("NO_PROXY", ""), "localhost,127.0.0.1,::1,[::1]")
        for part in value.split(",")
        if part.strip() not in ("", "*")
    )
    env["NO_PROXY"] = env["no_proxy"] = ",".join(bypass)


def _plugin_for_provider(desktop: Path, provider: str) -> tuple[str, str] | None:
    """Find the Desktop plugin bundle that implements ``provider`` as an adapter.

    Provider adapters supplied by a plugin are not described in
    ``cordis.patch.yml``; they exist only once the plugin is in the profile.
    """
    try:
        manifest = json.loads((desktop / "package.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    dependencies = manifest.get("dependencies") or {}
    wanted = (f"'{provider}'", f'"{provider}"')
    for bundle in (manifest.get("dsh", {}).get("profile", {}).get("bundles") or []):
        entry = desktop / "node_modules" / bundle / "index.js"
        try:
            source = entry.read_text(encoding="utf-8")
        except OSError:
            continue
        if any(f"PROVIDER = {token}" in source for token in wanted):
            version = str(dependencies.get(bundle) or "")
            return bundle, version if version and not version.startswith(("link:", "file:")) else ""
    return None


def _register_plugin_provider(wcfg: dict[str, Any], data_dir: Path, provider: str, profile: str) -> bool:
    """Install the plugin providing ``provider`` into ``profile``; True if it owns the provider."""
    profiles = setup_home(wcfg, data_dir) / "profiles"
    found = _plugin_for_provider(profiles / "desktop", provider)
    if found is None:
        return False
    bundle, version = found
    target = profiles / profile
    try:
        bundles = (json.loads((target / "package.json").read_text(encoding="utf-8"))
                   .get("dsh", {}).get("profile", {}).get("bundles") or [])
    except (OSError, json.JSONDecodeError):
        bundles = []
    if bundle in bundles and (target / "node_modules" / bundle).exists():
        return True
    env = _dsh_environment(wcfg, data_dir)
    runtime = setup_home(wcfg, data_dir) / "dsh-runtimes/dsh-plugin-desktop-primary-runtime/dependencies"
    node, pnpm = runtime / "node/bin/node", runtime / "pnpm/bin/pnpm.mjs"
    try:
        with FileLock(target), tempfile.TemporaryDirectory(prefix="tb-pnpm-") as shim:
            if node.is_file() and pnpm.is_file():
                # Profiles are linked by Desktop's bundled pnpm; a different
                # global pnpm major rejects their store (ERR_PNPM_UNEXPECTED_STORE).
                launcher = Path(shim) / "pnpm"
                launcher.write_text(f'#!/bin/sh\nexec "{node}" "{pnpm}" "$@"\n', encoding="utf-8")
                launcher.chmod(0o755)
                env["PATH"] = f"{shim}{os.pathsep}{env.get('PATH', '')}"
            result = subprocess.run(
                [*dsh_command(wcfg), "plugin", "--profile", profile, "add", f"{bundle}@{version}" if version else bundle],
                env=env, stdin=subprocess.DEVNULL,
                capture_output=True, timeout=180, check=False,
            )
    except subprocess.TimeoutExpired:
        raise ValueError(f"安装 DSH 插件 {bundle} 超时") from None
    if result.returncode != 0:
        raise ValueError(f"无法把提供 {provider} 的插件 {bundle} 注册到 Profile {profile}")
    return True


def register_setup_provider(wcfg: dict[str, Any], data_dir: Path) -> None:
    """Import a Desktop-defined provider into the selected headless profile."""
    provider = str(wcfg.get("dsh_provider") or "")
    profile = str(wcfg.get("dsh_profile") or "headless")
    if not provider or not wcfg.get("model") or profile in {"desktop", "web"}:
        return
    if Path(profile).name != profile or profile in {".", ".."}:
        raise ValueError("无效的 DSH Profile 名称")
    profiles = setup_home(wcfg, data_dir) / "profiles"
    source = profiles / "desktop" / "cordis.patch.yml"
    target = profiles / profile / "cordis.patch.yml"
    if not source.is_file() or not target.parent.is_dir():
        return
    if _register_plugin_provider(wcfg, data_dir, provider, profile):
        return

    launcher = Path(shutil.which("dsh") or "/nonexistent").resolve()
    desktop = Path("/Applications/DSH Desktop.app/Contents/Resources/app")
    yaml_locations = (
        launcher.parent.parent / "node_modules/yaml",
        profiles / "desktop/node_modules/yaml",
        desktop / "node_modules/yaml",
    )
    yaml_parser = next((path for path in yaml_locations if path.is_dir()), None)
    node = shutil.which("node") or shutil.which(str(
        setup_home(wcfg, data_dir)
        / "dsh-runtimes/dsh-plugin-desktop-primary-runtime/dependencies/node/bin/node"
    ))
    if not node or not yaml_parser:
        raise ValueError("无法读取 DSH Provider 配置：缺少 DSH 安装中的 Node 或 YAML 解析器")
    try:
        with FileLock(target.parent):
            result = subprocess.run(
                [node, str(Path(__file__).with_name("dsh_register_provider.mjs")),
                 str(yaml_parser), str(source), str(target), provider],
                capture_output=True, timeout=10, check=False,
            )
    except subprocess.TimeoutExpired:
        raise ValueError("同步 DSH Provider 配置超时") from None
    if result.returncode != 0:
        raise ValueError(f"无法同步 DSH Provider {provider} 到 Profile {profile}，请检查 Profile 配置")


def discover_models(wcfg: dict[str, Any], data_dir: Path) -> dict[str, list[str]]:
    """Boot the chosen DSH profile without an Agent or an inference request."""
    profile = str(wcfg.get("dsh_profile") or "headless")
    if profile in {"desktop", "web"}:
        return {}
    plugin = Path(__file__).with_name("dsh_catalog.mjs").resolve()
    patch = [
        {"id": "headless-startup", "disabled": True},
        {"id": "headless-runner", "disabled": True},
        {"insert": [{"id": "tb-model-catalog", "name": str(plugin)}]},
    ]
    try:
        with tempfile.TemporaryDirectory(prefix="tb-dsh-catalog-") as temp:
            path = Path(temp) / "catalog.json"
            path.write_text(json.dumps(patch), encoding="utf-8")
            result = subprocess.run(
                [*dsh_command(wcfg), "--profile", profile, "--patch", str(path)],
                env=_dsh_environment(wcfg, data_dir), stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
            )
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                if line.startswith("TB_DSH_CATALOG "):
                    value = json.loads(line.removeprefix("TB_DSH_CATALOG "))
                    if isinstance(value, dict):
                        return {
                            key: list(dict.fromkeys(models)) for key, models in value.items()
                            if key and isinstance(models, list) and models
                            and all(isinstance(model, str) and model for model in models)
                        }
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return {}


def _model_patch(run_dir: Path, wcfg: dict[str, Any]) -> Path | None:
    model = str(wcfg.get("model") or "").strip()
    if not model:
        return None
    # JSON is a YAML subset, and avoids putting credentials into a profile patch.
    patch = [
        {
            "id": "agent-default-model",
            "config": {
                "provider": str(wcfg.get("dsh_provider") or "deepseek-official"),
                "model": model,
            },
        }
    ]
    reasoning_effort = str(wcfg.get("reasoning_effort") or "").strip()
    if reasoning_effort:
        patch[0]["config"]["reasoningEffort"] = reasoning_effort
    path = run_dir / "model-patch.json"
    path.write_text(json.dumps(patch, ensure_ascii=False), encoding="utf-8")
    return path


def _signal_process(pid: int, sig: int) -> None:
    if pid <= 0:
        return
    try:
        if os.name == "posix":
            # Executors are started in their own session; the PGID equals the PID.
            os.killpg(pid, sig)
        else:
            os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        # The child may already have exited or changed its process-group
        # ownership while timeout/cancel cleanup is running. Cleanup is best
        # effort and must not hide the original execution or timeout error.
        pass


def terminate_active() -> None:
    """Best-effort stop used by the worker's SIGTERM/SIGINT handler."""
    with _ACTIVE_LOCK:
        processes = list(_ACTIVE.values())
    for proc in processes:
        if proc.poll() is None:
            _signal_process(proc.pid, signal.SIGTERM)


def cancel_execution(task_id: str, data_dir: Path, grace_seconds: float = 3.0) -> bool:
    path = runtime_path(task_id, data_dir)
    try:
        runtime = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if runtime.get("status") != "running":
        return False
    pid = int(runtime.get("pid") or 0)
    if pid <= 0:
        return False
    _signal_process(pid, signal.SIGTERM)
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    _signal_process(pid, signal.SIGKILL)
    return True


def execute_dsh(task: dict[str, Any], wcfg: dict[str, Any], data_dir: Path) -> ExecutionResult:
    return _execute_cli(task, wcfg, data_dir, executor="dsh")


def execute_claude(task: dict[str, Any], wcfg: dict[str, Any], data_dir: Path) -> ExecutionResult:
    return _execute_cli(task, wcfg, data_dir, executor="claude_cli")


def _claude_read_dirs(task: dict[str, Any] | None, data_dir: Path | None) -> list[str]:
    """Directories outside the workspace a Claude task must be able to read.

    Upstream artifacts and attachments live under the TB data directory; without
    ``--add-dir`` Claude's acceptEdits mode denies those reads and the whole step
    fails even after the real work is done.
    """
    candidates: list[Any] = []
    if data_dir is not None:
        candidates += [Path(data_dir) / "artifacts", Path(data_dir) / "attachments"]
    if task:
        candidates += list(task.get("extra_workspaces") or [])
    workspace = str(Path(str((task or {}).get("workspace") or Path.cwd())).expanduser().resolve())
    found: list[str] = []
    for raw in candidates:
        try:
            path = Path(str(raw)).expanduser()
            if not path.is_dir():
                continue
            text = str(path.resolve())
        except OSError:
            continue
        if text != workspace and text not in found:
            found.append(text)
    return found


def _claude_command(
    wcfg: dict[str, Any],
    env: dict[str, str],
    task: dict[str, Any] | None = None,
    data_dir: Path | None = None,
) -> list[str]:
    configured = wcfg.get("claude_command") or os.environ.get("TB_CLAUDE_COMMAND")
    if configured:
        # This field is an executable path. It can contain spaces.
        command = str(Path(configured).expanduser())
    else:
        command = shutil.which("claude") or str(Path.home() / ".local/bin/claude")
    executable = shutil.which(command)
    if executable is None:
        raise ValueError("找不到 Claude Code CLI；请安装 claude 或配置 Claude CLI 路径")
    # An absolute npm launcher can still need its sibling node on Desktop's PATH.
    env["PATH"] = str(Path(executable).parent) + os.pathsep + env.get("PATH", os.defpath)
    tools = "Read,Glob,Grep" if (task and task.get("readonly")) else "Read,Edit,Write,Glob,Grep"
    args = [
        executable, "--print", "--output-format", "stream-json", "--verbose",
        "--model", wcfg["model"], "--permission-mode", "acceptEdits",
        "--tools", tools, "--strict-mcp-config",
        "--setting-sources", "user", "--disable-slash-commands", "--no-session-persistence",
    ]
    if wcfg.get("reasoning_effort"):
        args += ["--effort", wcfg["reasoning_effort"]]
    for directory in _claude_read_dirs(task, data_dir):
        args += ["--add-dir", directory]
    return args


def _execute_cli(
    task: dict[str, Any], wcfg: dict[str, Any], data_dir: Path, *, executor: str
) -> ExecutionResult:
    is_claude = executor == "claude_cli"
    label = "Claude Code CLI" if is_claude else "DSH"
    task_id = str(task["id"])
    attempt_id = str(task.get("attempt_id") or "no-attempt")
    workspace = Path(str(task.get("workspace") or Path.cwd())).expanduser().resolve()
    if not workspace.is_dir():
        raise ValueError(f"{label} 工作目录不存在: {workspace}")
    run_dir = data_dir / "runs" / task_id
    run_dir.mkdir(parents=True, exist_ok=True)
    events_path = run_dir / f"{attempt_id}.events.jsonl"
    stderr_path = run_dir / f"{attempt_id}.stderr.log"
    state_path = runtime_path(task_id, data_dir)
    raw_timeout = task.get("timeout_seconds")
    if raw_timeout is None:
        raw_timeout = wcfg.get("dsh_timeout_seconds")
    timeout: float | None = None
    if raw_timeout is not None:
        parsed_timeout = float(raw_timeout)
        if parsed_timeout < 0:
            raise ValueError(f"{label} timeout 不能小于 0")
        if parsed_timeout > 0:
            timeout = parsed_timeout

    if is_claude:
        env = os.environ.copy()
        command = _claude_command(wcfg, env, task, data_dir)
    else:
        env = _dsh_environment(wcfg, data_dir)
        command = dsh_command(wcfg)
        command += ["--profile", str(wcfg.get("dsh_profile") or "headless")]
        patch = _model_patch(run_dir, wcfg)
        if patch is not None:
            command += ["--patch", str(patch)]
        # Launcher flags must precede the first headless application flag.
        command += ["--json", "-"]
    apply_model_proxy(env, wcfg)
    env["TB_TASK_ID"] = task_id
    env["TB_ATTEMPT_ID"] = attempt_id

    prompt = build_execution_prompt(task)
    messages: queue.Queue[object] = queue.Queue()
    final_text: str | None = None
    input_request: dict[str, Any] | None = None
    workspace_request: dict[str, Any] | None = None
    side_effect_free = True
    direct_tool_events = 0
    session_id: str | None = None
    tool_calls = 0
    tool_counter = ToolCallCounter()
    usage_totals: dict[str, int] = {
        "input_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "steps": 0,
    }
    saw_usage = False
    max_tool_calls = 0
    try:
        max_tool_calls = int(task.get("max_tool_calls") or 0)
    except (TypeError, ValueError):
        max_tool_calls = 0
    # A standalone max_tool_calls remains a hard compatibility limit. Pipeline
    # tasks warn by default, including legacy queued records without the mode.
    tool_budget_mode = (
        "hard"
        if not task.get("pipeline_id") or task.get("tool_budget_mode") == "hard"
        else "warn"
    )
    diagnostics: list[str] = []
    result_error: str | None = None
    proc: subprocess.Popen[str] | None = None

    with events_path.open("a", encoding="utf-8") as events_fp, stderr_path.open("a", encoding="utf-8") as stderr_fp:
        try:
            proc = subprocess.Popen(
                command,
                cwd=str(workspace),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr_fp,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=(os.name == "posix"),
            )
            with _ACTIVE_LOCK:
                _ACTIVE[proc.pid] = proc
            _write_json(
                state_path,
                {
                    "task_id": task_id,
                    "attempt_id": attempt_id,
                    "pid": proc.pid,
                    "worker_pid": os.getpid(),
                    "status": "running",
                    "executor": executor,
                    "workspace": str(workspace),
                    "events_path": str(events_path),
                    "stderr_path": str(stderr_path),
                    "started_at": now_iso(),
                },
            )
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(prompt)
            proc.stdin.close()

            def read_stdout() -> None:
                try:
                    for line in proc.stdout:
                        # Queue arrival time distinguishes output received before
                        # the deadline from work genuinely produced afterwards.
                        messages.put((time.monotonic(), line))
                finally:
                    messages.put((time.monotonic(), None))

            reader = threading.Thread(target=read_stdout, name=f"tb-{executor}-{task_id}", daemon=True)
            reader.start()
            deadline = (time.monotonic() + timeout) if timeout is not None else None
            stopped_after_final = False

            def deadline_action(expired: bool | None = None) -> bool:
                """Keep a terminal result already read; stop an unfinished run."""
                nonlocal stopped_after_final
                if expired is None:
                    expired = deadline is not None and time.monotonic() > deadline
                if deadline is None or not expired:
                    return False
                if final_text is not None:
                    # A full final/result event is a completed agent response. Do
                    # not replace it with a timeout merely because the CLI has
                    # not exited yet; stop only the remaining process lifetime.
                    if proc.poll() is None:
                        stopped_after_final = True
                        _signal_process(proc.pid, signal.SIGTERM)
                        try:
                            proc.wait(timeout=0.2)
                        except subprocess.TimeoutExpired:
                            _signal_process(proc.pid, signal.SIGKILL)
                    return True
                _signal_process(proc.pid, signal.SIGTERM)
                time.sleep(0.2)
                if proc.poll() is None:
                    _signal_process(proc.pid, signal.SIGKILL)
                raise TimeoutError(f"{label} 执行超过 {timeout:g} 秒")

            reader_done = False
            while not reader_done:
                try:
                    received_at, line = messages.get(timeout=0.1)
                except queue.Empty:
                    if proc.poll() is not None and not reader.is_alive():
                        break
                    if deadline_action():
                        break
                    continue
                if line is None:
                    reader_done = True
                    break
                events_fp.write(str(line))
                events_fp.flush()
                try:
                    event = json.loads(str(line))
                except json.JSONDecodeError:
                    if deadline_action(deadline is not None and received_at > deadline):
                        break
                    continue
                if not isinstance(event, dict):
                    if deadline_action(deadline is not None and received_at > deadline):
                        break
                    continue
                kind = event.get("type")
                # One counter for every shape the CLI can emit: normalized
                # tool_call events and pass-through step_update events both
                # consume the same budget, so the stop matches the report.
                counted = tool_counter.feed(event)
                if counted != tool_calls:
                    tool_calls = counted
                    if kind == "tool_call":
                        from tb.workspace_requests import tool_name_is_read_only

                        direct_tool_events += 1
                        if not tool_name_is_read_only(event.get("tool") or event.get("name")):
                            side_effect_free = False
                    elif kind == "assistant":
                        from tb.workspace_requests import tool_name_is_read_only

                        message = event.get("message")
                        content = message.get("content") if isinstance(message, dict) else None
                        for block in content if isinstance(content, list) else []:
                            if not isinstance(block, dict) or block.get("type") != "tool_use":
                                continue
                            direct_tool_events += 1
                            if not tool_name_is_read_only(block.get("name")):
                                side_effect_free = False
                    else:
                        # Unknown pass-through tool shapes are not proof that an
                        # exit-and-requeue request is safe to replay.
                        side_effect_free = False
                    if max_tool_calls and tool_calls > max_tool_calls:
                        message = f"{label} 超出工具调用预算: {tool_calls} > {max_tool_calls}"
                        if tool_budget_mode == "hard":
                            _signal_process(proc.pid, signal.SIGTERM)
                            raise RuntimeError(message + "，已截停")
                        if not diagnostics:
                            diagnostics.append(message + "，告警模式继续执行")
                            _update_runtime(
                                state_path,
                                tool_calls=tool_calls,
                                diagnostics=list(diagnostics),
                            )
                if is_claude:
                    if event.get("session_id") and session_id is None:
                        session_id = str(event["session_id"])
                        _update_runtime(state_path, session_id=session_id)
                    if kind == "result":
                        raw_usage = event.get("usage")
                        if isinstance(raw_usage, dict):
                            in_tok = int(raw_usage.get("input_tokens") or 0)
                            cr_tok = int(raw_usage.get("cache_read_input_tokens") or 0)
                            cw_tok = int(raw_usage.get("cache_creation_input_tokens") or 0)
                            out_tok = int(raw_usage.get("output_tokens") or 0)
                            usage_totals["input_tokens"] += in_tok
                            usage_totals["cache_read_tokens"] += cr_tok
                            usage_totals["cache_write_tokens"] += cw_tok
                            usage_totals["output_tokens"] += out_tok
                            usage_totals["total_tokens"] += in_tok + cr_tok + cw_tok + out_tok
                            usage_totals["steps"] += 1
                            saw_usage = True
                        if event.get("is_error") or event.get("subtype") != "success":
                            result_error = str(event.get("result") or event.get("errors") or event.get("subtype"))
                        elif event.get("permission_denials"):
                            result_error = "Claude Code CLI 有工具调用未获许可"
                        else:
                            final_text = str(event.get("result") or "")
                elif kind == "session":
                    session_id = str(event.get("sessionId") or "") or None
                    _update_runtime(state_path, session_id=session_id)
                elif kind == "status":
                    raw_usage = event.get("usage")
                    if isinstance(raw_usage, dict):
                        in_tok = int(raw_usage.get("inputTokens") or raw_usage.get("input_tokens") or 0)
                        cr_tok = int(raw_usage.get("cacheReadTokens") or raw_usage.get("cache_read_tokens") or 0)
                        cw_tok = int(raw_usage.get("cacheWriteTokens") or raw_usage.get("cache_write_tokens") or 0)
                        out_tok = int(raw_usage.get("outputTokens") or raw_usage.get("output_tokens") or 0)
                        tot_tok = int(raw_usage.get("totalTokens") or raw_usage.get("total_tokens") or 0)
                        usage_totals["input_tokens"] += in_tok
                        usage_totals["cache_read_tokens"] += cr_tok
                        usage_totals["cache_write_tokens"] += cw_tok
                        usage_totals["output_tokens"] += out_tok
                        usage_totals["total_tokens"] += tot_tok or (in_tok + cr_tok + cw_tok + out_tok)
                        usage_totals["steps"] += 1
                        saw_usage = True
                elif kind == "input_request":
                    from tb.step_input import parse_request

                    if input_request is not None or not task.get("input_enabled"):
                        raise ValueError("unexpected input_request event")
                    input_request = parse_request({k: v for k, v in event.items() if k != "type"})
                elif kind == "workspace_request":
                    from tb.workspace_requests import parse_request as parse_workspace_request

                    if workspace_request is not None or not task.get("pipeline_id"):
                        raise ValueError("unexpected workspace_request event")
                    workspace_request = parse_workspace_request(
                        {k: v for k, v in event.items() if k != "type"}
                    )
                elif kind == "final":
                    final_text = str(event.get("text") or "")
                if deadline_action(deadline is not None and received_at > deadline):
                    break
            returncode = proc.wait(timeout=5)
            reader.join(timeout=1)
            if result_error:
                raise RuntimeError(f"{label}: {result_error[:1200]}；事件日志: {events_path}")
            if returncode != 0 and not stopped_after_final:
                try:
                    detail = stderr_path.read_text(encoding="utf-8", errors="replace").strip()[-1200:]
                except OSError:
                    detail = ""
                message = f"{label} 退出码 {returncode}"
                if detail:
                    message += f": {detail}"
                if "unknown model" in detail:
                    message += (
                        "（模型目录里没有这个模型：该档位配置的 provider/model 不匹配，"
                        "运行 tb setup 改选该档位模型，或留空跟随 Profile 默认模型；"
                        "改完记得重启对应 Worker）"
                    )
                raise RuntimeError(f"{message}；诊断日志: {stderr_path}")
            terminal_requests = sum(item is not None for item in (input_request, workspace_request))
            if final_text is not None and input_request is not None:
                raise ValueError("received both final and input_request events")
            if terminal_requests > 1 or (final_text is not None and terminal_requests):
                raise ValueError("received both final and request events")
            if final_text is None and not terminal_requests:
                expected = "有效结果" if is_claude else "final 事件"
                raise RuntimeError(f"{label} 没有返回{expected}；事件日志: {events_path}")
            return ExecutionResult(
                text=final_text or "",
                input_request=input_request,
                workspace_request=workspace_request,
                side_effect_free=(tool_calls == 0 or (
                    side_effect_free and direct_tool_events >= tool_calls
                )),
                executor=executor,
                session_id=session_id,
                tool_calls=tool_calls,
                events_path=str(events_path),
                stderr_path=str(stderr_path),
                model=str(wcfg.get("resolved_model") or wcfg.get("model") or "").strip() or None,
                usage=usage_totals if saw_usage else None,
                diagnostics=diagnostics,
            )
        finally:
            if proc is not None:
                if proc.poll() is None:
                    _signal_process(proc.pid, signal.SIGTERM)
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        _signal_process(proc.pid, signal.SIGKILL)
                        proc.wait(timeout=3)
                with _ACTIVE_LOCK:
                    _ACTIVE.pop(proc.pid, None)
                if proc.stdout is not None:
                    proc.stdout.close()
            _update_runtime(
                state_path,
                status="finished",
                pid=None,
                session_id=session_id,
                tool_calls=tool_calls,
                finished_at=now_iso(),
                **({"diagnostics": list(diagnostics)} if diagnostics else {}),
            )
