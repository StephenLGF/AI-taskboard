from __future__ import annotations

import json
import math
import os
from copy import deepcopy
from pathlib import Path
from typing import Any

from tb.paths import DATA_DIR, TIERS, ensure_layout
from tb.store import FileLock, atomic_write_text

TASK_EXECUTORS = ("dsh", "claude_cli")
CLAUDE_MODELS = {"high": "opus", "mid": "sonnet", "low": "haiku"}
CLAUDE_FIELDS = ("model", "reasoning_effort", "claude_command", "use_proxy", "proxy_url")

DEFAULT_CONFIG: dict[str, Any] = {
    "config_revision": 0,
    "idle_timeout_seconds": 120,
    "poll_interval_seconds": 2,
    "auto_start_workers": True,
    "accept_retry_limit": 1,
    "worker_concurrency": 1,
    "knowledge_dir": "",
    # high/mid/low are model tiers. They are not queues, priorities or
    # independent worker processes; one Worker reads the claimed task's tier.
    "workers": {
        tier: {
            "model": "",
            "provider": "stub",
            "base_url": "",
            "api_key_env": f"TB_{tier.upper()}_API_KEY",
            "concurrency": 1,
            "dsh_command": "",
            "dsh_profile": "headless",
            "dsh_provider": "deepseek-official",
            "dsh_timeout_seconds": 0,
            "use_proxy": False,
            "proxy_url": "",
        }
        for tier in TIERS
    },
}

PROVIDER_ALIASES = {
    "": "stub",  # Legacy empty provider meant the safe local executor.
    "stub": "stub",
    "dry-run": "stub",
    "dryrun": "stub",
    "openai": "openai_compatible",
    "openai_compatible": "openai_compatible",
    "openai-compatible": "openai_compatible",
    "dsh": "dsh",
    "deepseek-harness": "dsh",
    "agent": "dsh",
}
# Retained only for parsing legacy snapshots. Model tiers do not schedule
# work: the single queue is strictly arrival ordered.
PRIORITIES = {tier: index for index, tier in enumerate(TIERS)}
RETRY_KINDS = ("transient", "timeout", "lease_expired", "rejected")
SNAPSHOT_FIELDS = (
    "tier",
    "priority",
    "profile",
    "executor",
    "provider",
    "model",
    "base_url",
    "api_key_env",
    "dsh_api_key_env",
    "dsh_command",
    "dsh_profile",
    "dsh_provider",
    "dsh_timeout_seconds",
    "dsh_home",
    "use_proxy",
    "proxy_url",
    "reasoning_effort",
    "resources",
    "retry",
    "timeout_seconds",
)


class ConfigConflict(ValueError):
    code = "CONFIG_CONFLICT"


def _deep_update(base: dict, override: dict) -> dict:
    out = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_update(out[key], value)
        else:
            out[key] = deepcopy(value)
    return out


def _merge_loaded_config(loaded: dict[str, Any]) -> dict[str, Any]:
    """Add defaults without making defaulted keys look explicitly configured."""
    merged = _deep_update(DEFAULT_CONFIG, {k: v for k, v in loaded.items() if k != "workers"})
    workers = deepcopy(DEFAULT_CONFIG["workers"])
    raw_workers = loaded.get("workers") or {}
    if not isinstance(raw_workers, dict):
        raise ValueError("workers 必须是映射")
    for queue, raw in raw_workers.items():
        # In particular, do not inject legacy concurrency=1 beside an explicit
        # resources.concurrency=2; only the latter was actually written.
        workers[queue] = deepcopy(raw)
    merged["workers"] = workers
    merged.setdefault("config_revision", 0)
    return merged


def _parse_scalar(text: str) -> Any:
    lowered = text.lower()
    if lowered in {"true", "yes", "on"}:
        return True
    if lowered in {"false", "no", "off"}:
        return False
    if lowered in {"null", "none"}:
        return None
    if (text.startswith('"') and text.endswith('"')) or text.startswith(("[", "{")):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
    if text.startswith("'") and text.endswith("'"):
        return text[1:-1]
    try:
        if any(marker in text.lower() for marker in (".", "e")):
            return float(text)
        return int(text)
    except ValueError:
        return text


def load_simple_yaml(path: Path) -> dict[str, Any]:
    """Minimal YAML subset with mappings and inline JSON-compatible lists."""
    raw = path.read_text(encoding="utf-8")
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict]] = [(-1, root)]
    for lineno, original in enumerate(raw.splitlines(), 1):
        if not original.strip() or original.lstrip().startswith("#"):
            continue
        indent = len(original) - len(original.lstrip(" "))
        line = original.strip()
        if ":" not in line:
            raise ValueError(f"{path}:{lineno}: invalid line: {original}")
        key, _, rest = line.partition(":")
        key = key.strip()
        value_text = rest.strip()
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if value_text == "":
            new_map: dict[str, Any] = {}
            parent[key] = new_map
            stack.append((indent, new_map))
        else:
            parent[key] = _parse_scalar(value_text)
    return root


def dump_simple_yaml(data: dict[str, Any], indent: int = 0) -> str:
    lines: list[str] = []
    prefix = "  " * indent
    for key, value in data.items():
        if isinstance(value, dict):
            lines.append(f"{prefix}{key}:")
            lines.append(dump_simple_yaml(value, indent + 1))
        elif isinstance(value, bool):
            lines.append(f"{prefix}{key}: {'true' if value else 'false'}")
        elif value is None:
            lines.append(f"{prefix}{key}: null")
        elif isinstance(value, (list, tuple)):
            lines.append(f"{prefix}{key}: {json.dumps(value, ensure_ascii=False)}")
        else:
            text = str(value)
            if not text or any(ch in text for ch in [":", "#", " ", '"', "\\", "\n"]):
                text = json.dumps(text, ensure_ascii=False)
            lines.append(f"{prefix}{key}: {text}")
    return "\n".join(lines) + ("\n" if indent == 0 else "")


def _resolve_path(path: Path | None) -> Path:
    if path is not None:
        return Path(path)
    data_dir = Path(os.environ.get("TB_DATA_DIR", DATA_DIR))
    return data_dir / "config.yaml"


def worker_concurrency(config: dict[str, Any]) -> int:
    """Resolve the maximum number of tasks the single Worker runs in parallel."""
    raw = config.get("worker_concurrency")
    top = _integer(raw if raw is not None else 1, "worker_concurrency", minimum=1, maximum=64)
    if config.get("concurrency") is not None:
        alias = _integer(config["concurrency"], "concurrency", minimum=1, maximum=64)
        top = max(top, alias)
    if top > 1:
        return top
    tier_max = max(worker_config(config, tier)["concurrency"] for tier in TIERS)
    return max(top, tier_max)


def _validate_config(config: dict[str, Any]) -> None:
    claude = config.get("claude_cli", {})
    if not isinstance(claude, dict) or set(claude) - set(TIERS):
        raise ValueError("claude_cli 必须按 high、mid、low 配置")
    for tier in TIERS:
        worker_config(config, tier)
        claude_settings(config, tier)
    worker_concurrency(config)


def _load_config_unlocked(path: Path, *, create: bool) -> dict[str, Any]:
    ensure_layout(path.parent)
    if not path.exists():
        if not create:
            return _merge_loaded_config({})
        atomic_write_text(path, dump_simple_yaml(DEFAULT_CONFIG))
        return deepcopy(DEFAULT_CONFIG)
    loaded = load_simple_yaml(path)
    if not isinstance(loaded, dict):
        raise ValueError("config.yaml 必须是映射")
    return _merge_loaded_config(loaded)


def _read_config_field_unlocked(data_dir: Path, key: str) -> str:
    """Read a top-level string config field without taking FileLock (safe inside store locks)."""
    path = Path(data_dir) / "config.yaml"
    if not path.is_file():
        return ""
    try:
        loaded = load_simple_yaml(path)
    except (OSError, ValueError):
        return ""
    if not isinstance(loaded, dict):
        return ""
    raw = loaded.get(key)
    return str(raw).strip() if isinstance(raw, str) else ""


def knowledge_dir_for(data_dir: Path = DATA_DIR) -> Path:
    """Resolve where TB persists task Markdown notes and INDEX.md."""
    raw = os.environ.get("TB_KNOWLEDGE_DIR", "").strip() or _read_config_field_unlocked(Path(data_dir), "knowledge_dir")
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path(data_dir) / "artifacts" / "tasks").resolve()


def load_config(path: Path | None = None) -> dict[str, Any]:
    path = _resolve_path(path)
    with FileLock(path.parent):
        config = _load_config_unlocked(path, create=True)
    _validate_config(config)
    # Reads never migrate or rewrite an existing configuration file.
    return config


def _save_config_unlocked(
    config: dict[str, Any],
    path: Path,
    *,
    expected_revision: int | None,
) -> None:
    latest = _load_config_unlocked(path, create=False) if path.exists() else deepcopy(DEFAULT_CONFIG)
    current_revision = _integer(latest.get("config_revision", 0), "config_revision", minimum=0)
    # Legacy save_config callers replace their intended values without doing CAS.
    # Optimistic concurrency is opt-in through the explicit keyword argument;
    # merely carrying a config_revision field must not make old Setup flows fail.
    expected = expected_revision
    if expected is not None and expected != current_revision:
        raise ConfigConflict(
            f"config_revision 已变化: expected={expected}, current={current_revision}"
        )
    # Additive merge retains unknown legacy fields and fields concurrently added
    # by an older client. Callers carrying a revision also get optimistic CAS.
    merged = _deep_update(latest, config)
    merged["config_revision"] = current_revision + 1
    _validate_config(merged)
    atomic_write_text(path, dump_simple_yaml(merged))


def save_config(
    config: dict[str, Any],
    path: Path | None = None,
    *,
    expected_revision: int | None = None,
) -> None:
    path = _resolve_path(path)
    ensure_layout(path.parent)
    with FileLock(path.parent):
        _save_config_unlocked(config, path, expected_revision=expected_revision)


def set_config_value(key: str, value: str, path: Path | None = None) -> dict[str, Any]:
    path = _resolve_path(path)
    parts = key.split(".")
    if not parts or any(not part for part in parts):
        raise ValueError(f"invalid config key: {key}")
    ensure_layout(path.parent)
    with FileLock(path.parent):
        config = _load_config_unlocked(path, create=True)
        cursor: Any = config
        for part in parts[:-1]:
            if part not in cursor or not isinstance(cursor[part], dict):
                cursor[part] = {}
            cursor = cursor[part]
        cursor[parts[-1]] = _parse_scalar(value)
        _save_config_unlocked(config, path, expected_revision=config.get("config_revision", 0))
        # _save_config_unlocked increments only its persisted copy.
        config["config_revision"] = int(config.get("config_revision", 0)) + 1
    return config


def normalize_executor(value: Any) -> str:
    text = str(value or "stub").strip().lower()
    try:
        return PROVIDER_ALIASES[text]
    except KeyError as exc:
        raise ValueError(f"unknown executor/provider: {text}") from exc


def _integer(value: Any, name: str, *, minimum: int, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限整数")
    if int(value) != value or int(value) < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise ValueError(f"{name} 必须是 {bounds} 的整数")
    return int(value)


def _number(value: Any, name: str, *, minimum: float, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限数值")
    result = float(value)
    if (positive and result <= 0) or (not positive and result < minimum):
        raise ValueError(f"{name} 必须{'大于 0' if positive else f'>= {minimum:g}'}")
    return result


def normalize_resources(
    value: Any,
    *,
    legacy_concurrency: Any = None,
    legacy_timeout: Any = None,
) -> dict[str, Any]:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError("resources 必须是映射")
    if "concurrency" in value and legacy_concurrency is not None:
        left = _integer(value["concurrency"], "resources.concurrency", minimum=1, maximum=64)
        right = _integer(legacy_concurrency, "concurrency", minimum=1, maximum=64)
        if left != right:
            raise ConfigConflict("resources.concurrency 与旧 concurrency 不一致")
    concurrency = value.get("concurrency", legacy_concurrency if legacy_concurrency is not None else 1)
    timeout = value.get(
        "execution_timeout_seconds",
        legacy_timeout if legacy_timeout is not None else 0,
    )
    resources = {
        "concurrency": _integer(concurrency, "resources.concurrency", minimum=1, maximum=64),
        "execution_timeout_seconds": _number(
            timeout, "resources.execution_timeout_seconds", minimum=0
        ),
        "lease_seconds": _number(value.get("lease_seconds", 30), "resources.lease_seconds", minimum=0, positive=True),
        "heartbeat_seconds": _number(
            value.get("heartbeat_seconds", 10), "resources.heartbeat_seconds", minimum=0, positive=True
        ),
        "stop_grace_seconds": _number(
            value.get("stop_grace_seconds", 8), "resources.stop_grace_seconds", minimum=0
        ),
    }
    if resources["heartbeat_seconds"] >= resources["lease_seconds"]:
        raise ConfigConflict("heartbeat_seconds 必须小于 lease_seconds")
    return resources


def normalize_retry(value: Any) -> dict[str, Any]:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError("retry 必须是映射")
    retry_on = value.get("retry_on", list(RETRY_KINDS))
    if not isinstance(retry_on, (list, tuple)) or any(not isinstance(item, str) for item in retry_on):
        raise ValueError("retry.retry_on 必须是字符串数组")
    unknown = set(retry_on) - set(RETRY_KINDS)
    if unknown:
        raise ValueError(f"未知 retry_on: {', '.join(sorted(unknown))}")
    return {
        "max_attempts": _integer(value.get("max_attempts", 1), "retry.max_attempts", minimum=1, maximum=100),
        "retry_backoff_seconds": _number(
            value.get("retry_backoff_seconds", 0), "retry.retry_backoff_seconds", minimum=0
        ),
        "retry_backoff_max_seconds": _number(
            value.get("retry_backoff_max_seconds", 300), "retry.retry_backoff_max_seconds", minimum=0
        ),
        "retry_on": list(dict.fromkeys(retry_on)),
    }


def task_executor(value: Any) -> str:
    if value is None:
        return "dsh"
    if value not in TASK_EXECUTORS:
        raise ValueError("executor 必须是 dsh 或 claude_cli")
    return value


def persisted_task_executor(value: Any) -> str:
    """Route the removed AGY executor only when resuming already-stored work.

    Submission APIs must use task_executor() and keep rejecting agy_cli.  A
    waiting task from an older version must not prevent overview/reconcile
    from loading every pipeline, so its future execution uses DSH instead.
    Finished execution metadata is historical and never passes through here.
    """
    if value == "agy_cli":
        return "dsh"
    return task_executor(value)


def _proxy_settings(raw: dict[str, Any], name: str) -> dict[str, Any]:
    use_proxy = raw.get("use_proxy", False)
    if not isinstance(use_proxy, bool):
        raise ValueError(f"{name}.use_proxy 必须是布尔值")
    proxy_url = raw.get("proxy_url", "")
    if not isinstance(proxy_url, str):
        raise ValueError(f"{name}.proxy_url 必须是字符串")
    return {"use_proxy": use_proxy, "proxy_url": proxy_url.strip()}


def claude_settings(config: dict[str, Any], queue: str) -> dict[str, Any]:
    raw = config.get("claude_cli", {}).get(queue, {})
    if not isinstance(raw, dict) or any(
        key not in CLAUDE_FIELDS
        or (not isinstance(value, str) if key != "use_proxy" else not isinstance(value, bool))
        for key, value in raw.items()
    ):
        raise ValueError(
            f"claude_cli.{queue} 仅支持 model、reasoning_effort、claude_command、proxy_url 字符串及 use_proxy 布尔值"
        )
    settings = {key: raw.get(key, "").strip() for key in CLAUDE_FIELDS if key != "use_proxy"}
    settings.update(_proxy_settings(raw, f"claude_cli.{queue}"))
    settings["model"] = settings["model"] or CLAUDE_MODELS[queue]
    if settings["reasoning_effort"] not in ("", "low", "medium", "high", "xhigh", "max"):
        raise ValueError(f"claude_cli.{queue}.reasoning_effort 无效")
    return settings


def worker_config(
    config: dict[str, Any],
    tier: str,
    executor: str = "dsh",
) -> dict[str, Any]:
    """Resolve execution settings for one model tier.

    The tier only selects the model/profile; it never selects a queue or a
    separate Worker process.
    """
    if tier not in TIERS:
        raise ValueError(f"unknown tier: {tier}")
    resolved_exec = task_executor(executor)
    if resolved_exec == "claude_cli":
        return {
            **claude_settings(config, tier),
            "tier": tier,
            "executor": "claude_cli",
            "provider": "claude_cli",
            "concurrency": 1,
        }
    workers = config.get("workers") or {}
    raw = workers.get(tier) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"workers.{tier} 必须是映射")
    default_worker = DEFAULT_CONFIG["workers"][tier]
    profile_value = raw.get("profile")
    # worker_config() returns ``inline:<tier>`` as derived metadata. Setup may
    # persist that normalized worker back, so it must not become a named lookup.
    if profile_value and not str(profile_value).startswith("inline:"):
        profile = str(profile_value)
        profiles = config.get("profiles") or {}
        if profile not in profiles or not isinstance(profiles[profile], dict):
            raise ConfigConflict(f"profile 不存在: {profile}")
        selected = deepcopy(profiles[profile])
        # A named profile replaces inline executor/model settings; tier-owned
        # resources and retry remain on workers.<tier>.
        defaults = deepcopy(default_worker)
        defaults["dsh_provider"] = ""
        execution = _deep_update(defaults, selected)
        # Named profiles own their proxy defaults; only explicit tier fields
        # override them. Do not copy resolved values back into shared profiles.
        execution.update({key: raw[key] for key in ("use_proxy", "proxy_url") if key in raw})
    else:
        profile = f"inline:{tier}"
        execution = _deep_update(default_worker, raw)

    execution.update(_proxy_settings(execution, f"workers.{tier}"))
    if "executor" in execution and "provider" in execution:
        executor = normalize_executor(execution["executor"])
        provider = normalize_executor(execution["provider"])
        if executor != provider:
            raise ConfigConflict(f"workers.{tier} 的 executor 与 provider 不一致")
    else:
        executor = normalize_executor(execution.get("executor", execution.get("provider", "stub")))

    priority = str(raw.get("priority") or tier)
    if priority not in PRIORITIES:
        raise ValueError(f"未知 priority: {priority}")
    resources = normalize_resources(
        raw.get("resources"),
        legacy_concurrency=raw.get("concurrency"),
        legacy_timeout=execution.get("dsh_timeout_seconds"),
    )
    retry = normalize_retry(raw.get("retry"))
    execution.update(
        {
            "tier": tier,
            "priority": priority,
            "profile": profile,
            "executor": executor,
            "provider": executor,
            "model": str(execution.get("model") or ""),
            "resources": resources,
            "retry": retry,
            "concurrency": resources["concurrency"],
        }
    )
    return execution


def execution_snapshot(
    config: dict[str, Any],
    tier: str,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve the immutable, non-secret execution configuration for one Task."""
    overrides = overrides or {}
    resolved_config = config
    if overrides.get("profile"):
        resolved_config = deepcopy(config)
        resolved_config.setdefault("workers", {}).setdefault(tier, {})["profile"] = overrides["profile"]
    worker = worker_config(resolved_config, tier)
    snapshot = {key: deepcopy(worker[key]) for key in SNAPSHOT_FIELDS if key in worker}

    priority = str(overrides.get("priority") or worker["priority"])
    if priority not in PRIORITIES:
        raise ValueError(f"未知 priority: {priority}")
    snapshot["priority"] = priority
    retry = deepcopy(worker["retry"])
    for key in ("max_attempts", "retry_backoff_seconds", "retry_on"):
        if key in overrides and overrides[key] is not None:
            retry[key] = overrides[key]
    snapshot["retry"] = normalize_retry(retry)
    timeout = overrides.get("timeout_seconds")
    if timeout is not None:
        snapshot["timeout_seconds"] = _number(timeout, "timeout_seconds", minimum=0)
    return snapshot


def resolve_api_key(worker_cfg: dict[str, Any], data_dir: Path | None = None) -> str:
    env_name = str(worker_cfg.get("api_key_env") or "")
    if not env_name:
        return ""
    value = os.environ.get(env_name, "")
    if value:
        return value
    from tb.secrets import load_secrets

    resolved_data_dir = data_dir or Path(os.environ.get("TB_DATA_DIR", DATA_DIR))
    return load_secrets(resolved_data_dir).get(env_name, "")
