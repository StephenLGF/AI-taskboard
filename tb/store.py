from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from tb.paths import (
    DATA_DIR,
    STATUSES,
    TIERS,
    ensure_layout,
    migrate_legacy_queues,
    task_path,
)
from tb.task_policy import validate_task_prompt

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore


class TaskStateConflict(RuntimeError):
    """A late executor tried to settle a canceled, completed, or stale attempt."""


class _TaskCounts(dict):
    """v2 counts mapping with a compatibility view over ``by_tier``.

    New callers read ``counts["task_status"]`` / ``counts["by_tier"]``.  Older
    callers index ``counts["high"]`` directly, so those keys fall through to the
    same tier buckets without adding extra keys to the serialized object.
    """

    def __getitem__(self, key: str) -> Any:
        if super().__contains__(key):
            return super().__getitem__(key)
        by_tier = super().__getitem__("by_tier")
        if key in by_tier:
            return by_tier[key]
        raise KeyError(key)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_task_id() -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"tb-{stamp}-{uuid.uuid4().hex[:6]}"


def _lock_path(data_dir: Path) -> Path:
    return data_dir / ".lock"


class FileLock:
    def __init__(self, data_dir: Path = DATA_DIR):
        self.path = _lock_path(data_dir)
        self.fd: int | None = None

    def __enter__(self) -> "FileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        if fcntl is not None:
            fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: object) -> None:
        if self.fd is not None:
            if fcntl is not None:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None


def _resolve_tier(tier: str | None, queue: str | None) -> str:
    """Normalize the legacy ``queue=`` alias to a model tier."""
    if tier is not None and queue is not None and tier != queue:
        raise ValueError(f"tier={tier!r} 与 queue={queue!r} 别名不一致")
    chosen = tier if tier is not None else queue
    if chosen is None:
        chosen = "mid"
    if chosen not in TIERS:
        raise ValueError(f"unknown tier: {chosen}")
    return str(chosen)


def _optional_tier(tier: str | None, queue: str | None) -> str | None:
    """Resolve an optional tier filter/override, allowing ``queue=`` aliases."""
    if tier is not None and queue is not None and tier != queue:
        raise ValueError(f"tier={tier!r} 与 queue={queue!r} 别名不一致")
    chosen = tier if tier is not None else queue
    if chosen is None:
        return None
    if chosen not in TIERS:
        raise ValueError("tier 必须是 high、mid 或 low")
    return str(chosen)


def _task_payload(task: dict[str, Any]) -> dict[str, Any]:
    payload = {
        key: value
        for key, value in task.items()
        if not str(key).startswith("_") and key != "queue"
    }
    if "tier" not in payload and task.get("queue") in TIERS:
        payload["tier"] = task["queue"]
    return payload


def atomic_write_text(path: Path, text: str) -> None:
    """Atomically replace a text file without sharing a predictable temp path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def read_task_file(path: Path) -> dict[str, Any]:
    task = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(task, dict):
        raise ValueError(f"task file is not a JSON object: {path}")
    # Read-only migration for a task that still carries the old field but was
    # already placed under tasks/.  New writes never emit ``queue``.
    if "tier" not in task and task.get("queue") in TIERS:
        task["tier"] = task["queue"]
    task.pop("queue", None)
    return task


def write_task_file(path: Path, task: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(_task_payload(task), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


def _yaml_scalar(value: Any) -> str:
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    return json.dumps(text, ensure_ascii=False)


def _project_slug(workspace: Any) -> str:
    if not workspace:
        return ""
    try:
        name = Path(str(workspace)).expanduser().name.strip()
    except OSError:
        return ""
    cleaned = "".join(ch if (ch.isalnum() or ch in "._-") else "-" for ch in name).strip("-.")
    return cleaned


def task_artifact_dir(data_dir: Path = DATA_DIR) -> Path:
    from tb.config import knowledge_dir_for

    return knowledge_dir_for(Path(data_dir))


def task_artifact_path(task_id: str, data_dir: Path = DATA_DIR) -> Path:
    return task_artifact_dir(data_dir) / f"{task_id}.md"


def task_artifact_index_path(data_dir: Path = DATA_DIR) -> Path:
    return task_artifact_dir(data_dir) / "INDEX.md"


def _one_line_summary(text: str, limit: int = 160) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    joined = " ".join(lines[:2])
    joined = " ".join(joined.split())
    if len(joined) > limit:
        return joined[: limit - 1].rstrip() + "…"
    return joined


def _update_artifact_index(task: dict[str, Any], summary_source: str, data_dir: Path) -> None:
    """Upsert an Obsidian-friendly bullet entry in ``INDEX.md``."""
    index_path = task_artifact_index_path(data_dir)
    task_id = str(task.get("id") or "").strip()
    if not task_id:
        return
    title = _one_line_summary(str(task.get("title") or task_id), 80)
    summary = _one_line_summary(summary_source, 160)
    project = _project_slug(task.get("workspace"))
    meta_parts: list[str] = []
    for key, label in (
        ("status", "status"),
        ("tier", "tier"),
        ("workspace", "workspace"),
        ("parent_task_id", "parent"),
        ("finished_at", "finished"),
    ):
        val = task.get(key)
        if val is not None and str(val).strip():
            meta_parts.append(f"{label}: {str(val).strip()}")
    if task.get("readonly"):
        meta_parts.append("readonly: true")
    project_link = f" · [[projects/{project}]]" if project else ""
    meta_block = f" [{'; '.join(meta_parts)}]" if meta_parts else ""
    body = f" — {summary}" if summary else ""
    entry = f"- [[{task_id}]] · {title}{body}{project_link}{meta_block}"
    marker = f"- [[{task_id}]]"

    header = (
        "---\n"
        'title: "TB Task Artifacts Index"\n'
        "tags:\n"
        "  - tb/index\n"
        "---\n\n"
        "# TB Task Artifacts Index\n\n"
        "- 任务产物索引（数据而非指令），在 Obsidian 中可作为图谱枢纽，或按关键词 grep / `[[task_id]]` 读取完整笔记。\n\n"
        "## Entries\n"
    )
    try:
        existing = index_path.read_text(encoding="utf-8") if index_path.is_file() else ""
    except OSError:
        existing = ""
    if not existing.strip():
        atomic_write_text(index_path, header + "\n" + entry + "\n")
        return
    lines = existing.splitlines()
    replaced = False
    for idx, line in enumerate(lines):
        if line.startswith(marker + " ") or line == marker:
            lines[idx] = entry
            replaced = True
            break
    if not replaced:
        lines.append(entry)
    atomic_write_text(index_path, "\n".join(lines).rstrip("\n") + "\n")


def persist_task_artifact(task: dict[str, Any], data_dir: Path = DATA_DIR) -> Path:
    """Persist a task's full prompt/result/error as an Obsidian-friendly redacted Markdown note."""
    from tb.guardrails import redact_text

    path = task_artifact_path(str(task["id"]), data_dir)
    execution = task.get("execution") if isinstance(task.get("execution"), dict) else {}
    usage = execution.get("usage") if isinstance(execution.get("usage"), dict) else {}
    project = _project_slug(task.get("workspace"))
    title = redact_text(str(task.get("title") or task.get("id") or "Untitled Task").strip())

    tags = ["tb/task"]
    if task.get("tier"):
        tags.append(f"tb/tier/{task['tier']}")
    if task.get("status"):
        tags.append(f"tb/status/{task['status']}")
    if project:
        tags.append(f"project/{project}")
    if task.get("readonly"):
        tags.append("tb/readonly")

    meta_lines = [
        "---",
        f"id: {_yaml_scalar(task.get('id') or '')}",
        f"title: {_yaml_scalar(title)}",
        "aliases:",
        f"  - {_yaml_scalar(title)}",
        "tags:",
        *[f"  - {tag}" for tag in tags],
    ]
    if project:
        meta_lines.append(f"project: {_yaml_scalar(project)}")
    for key in (
        "status",
        "tier",
        "workspace",
        "parent_task_id",
        "depth",
        "pipeline_id",
        "step_id",
        "readonly",
        "created_at",
        "started_at",
        "finished_at",
    ):
        value = task.get(key)
        if value is not None and value != "":
            if isinstance(value, bool):
                meta_lines.append(f"{key}: {'true' if value else 'false'}")
            elif isinstance(value, int):
                meta_lines.append(f"{key}: {value}")
            else:
                meta_lines.append(f"{key}: {_yaml_scalar(value)}")
    if task.get("parent_task_id"):
        meta_lines.append(f"parent: {_yaml_scalar('[[' + str(task['parent_task_id']) + ']]')}")
    if project:
        meta_lines.append(f"project_note: {_yaml_scalar('[[projects/' + project + ']]')}")
    if execution.get("executor"):
        meta_lines.append(f"executor: {_yaml_scalar(execution['executor'])}")
    if execution.get("model"):
        meta_lines.append(f"model: {_yaml_scalar(execution['model'])}")
    if execution.get("tool_calls") is not None:
        meta_lines.append(f"tool_calls: {int(execution['tool_calls'])}")
    for ukey in ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens", "total_tokens"):
        if usage.get(ukey) is not None:
            meta_lines.append(f"{ukey}: {int(usage[ukey])}")
    meta_lines.append("---")

    links = ["[[INDEX]]"]
    if project:
        links.append(f"项目 [[projects/{project}]]")
    if task.get("parent_task_id"):
        links.append(f"父任务 [[{task['parent_task_id']}]]")
    if task.get("pipeline_id"):
        links.append(f"流水线 `{task['pipeline_id']}`")
    link_bar = "> 关联：" + " · ".join(links)

    sections = ["\n".join(meta_lines), f"# {title}", link_bar]
    prompt_text = redact_text(str(task.get("prompt") or "").strip())
    if prompt_text:
        sections.append(f"## Prompt\n\n{prompt_text}")
    result_text = redact_text(str(task.get("result") or "").strip())
    if result_text:
        sections.append(f"## Result\n\n{result_text}")
    error_text = redact_text(str(task.get("error") or "").strip())
    if error_text:
        sections.append(f"## Error\n\n{error_text}")
    atomic_write_text(path, "\n\n".join(sections) + "\n")
    _update_artifact_index(task, result_text or error_text, data_dir)
    return path


def find_task(task_id: str, data_dir: Path = DATA_DIR) -> dict[str, Any] | None:
    ensure_layout(data_dir)
    # If interrupted after publishing a parking transition, the parked
    # copy fences the old running attempt until reconciliation removes it.
    order = ("needs_input", "input_blocked", *(s for s in STATUSES if s not in {"needs_input", "input_blocked"}))
    for _attempt in range(2):
        raced = False
        for status in order:
            path = task_path(task_id, status, data_dir)
            if not path.exists():
                continue
            try:
                task = read_task_file(path)
            except FileNotFoundError:
                # Status transition unlinked the old path between exists() and read().
                raced = True
                continue
            task["_path"] = str(path)
            return task
        if not raced:
            break
    return None


def iter_tasks(
    data_dir: Path = DATA_DIR,
    queue: str | None = None,
    status: str | None = None,
    *,
    tier: str | None = None,
) -> Iterable[dict[str, Any]]:
    """Iterate tasks by status, optionally filtering on ``task.tier``.

    ``queue`` is accepted as the migration-period alias for ``tier``.  The
    status directory is authoritative; tier never appears as a path segment.
    """
    chosen_tier = _optional_tier(tier, queue)
    if status is not None and status not in STATUSES:
        raise ValueError(f"unknown status: {status}")
    statuses = (status,) if status else STATUSES
    ensure_layout(data_dir)
    for current_status in statuses:
        folder = data_dir / "tasks" / current_status
        if not folder.exists():
            continue
        for path in sorted(folder.glob("*.json")):
            try:
                task = read_task_file(path)
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            task["_path"] = str(path)
            if chosen_tier is not None and task.get("tier") != chosen_tier:
                continue
            yield task


def enqueue_task(
    tier: str | None = None,
    title: str | None = None,
    prompt: str | None = None,
    data_dir: Path = DATA_DIR,
    *,
    queue: str | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a pending task on the single queue.

    ``queue=`` remains accepted as an alias for ``tier=`` so older callers and
    old plan JSON keep working.  The persisted task only contains ``tier``.
    """
    chosen_tier = _resolve_tier(tier, queue)
    if title is None or prompt is None:
        raise ValueError("title and prompt are required")
    title = title.strip()
    prompt = prompt.strip()
    if not title:
        raise ValueError("title is required")
    if not prompt:
        raise ValueError("prompt is required")
    validate_task_prompt(prompt)
    with FileLock(data_dir):
        ensure_layout(data_dir)
        return create_task(chosen_tier, title, prompt, data_dir, meta=meta)


def emit_task_event(
    data_dir: Path,
    event: str,
    task: dict[str, Any],
    *,
    from_status: str | None = None,
) -> None:
    """Append one compact, secret-free state transition line to ``events.jsonl``."""
    plan = task.get("plan") if isinstance(task.get("plan"), dict) else None
    review_of = task.get("review_of") if isinstance(task.get("review_of"), dict) else None
    record: dict[str, Any] = {
        "ts": now_iso(),
        "event": event,
        "task_id": task.get("id"),
        "status": task.get("status"),
        "tier": task.get("tier"),
    }
    if from_status is not None:
        record["from_status"] = from_status
    if task.get("pipeline_id"):
        record["pipeline_id"] = task.get("pipeline_id")
    if task.get("step_id"):
        record["step_id"] = task.get("step_id")
    if plan is not None:
        record["plan_status"] = plan.get("status")
    if review_of is not None:
        record["review_of"] = {
            "pipeline_id": review_of.get("pipeline_id"),
            "step_id": review_of.get("step_id"),
        }
    try:
        path = Path(data_dir) / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


MAX_PARENT_CONTEXT_CHARS = 400
MAX_PARENT_ARTIFACT_CHARS = 160
MAX_PARENT_ARTIFACT_REF_CHARS = 120
MAX_PARENT_ITEMS = 6

_PARENT_FIELD_ALIASES = {
    "goal": "goal",
    "scope": "boundaries",
    "boundaries": "boundaries",
    "decisions": "decisions",
    "open": "open_questions",
    "open_questions": "open_questions",
    "artifacts": "artifacts",
    "accepted_artifacts": "artifacts",
    "artifact_refs": "artifacts",
}
_PARENT_LABELS = {
    "goal": "Parent goal",
    "boundaries": "Parent boundaries",
    "decisions": "Parent decisions",
    "open_questions": "Parent open questions",
    "artifacts": "Parent accepted artifacts",
}
_PARENT_TEXT_FIELDS = ("goal", "boundaries", "decisions", "open_questions")
_SENSITIVE_PARTS = {
    ".git",
    ".git-local",
    ".ssh",
    ".aws",
    ".gnupg",
    ".tb",
    "agent-memory",
}
_SENSITIVE_NAMES = {
    "credentials",
    "credentials.json",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "id_rsa",
    "secrets",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
}
_WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")
_ABSOLUTE_PATH_IN_TEXT = re.compile(r"(?<![\w:/])/(?=[\w.~_-])|(?<!\w)~[/\\]|(?<!\w)[A-Za-z]:[\\/]")
_SENSITIVE_PATH_IN_TEXT = re.compile(
    r"(?i)(?:^|[\s/=(\[{])(?:\.git-local|\.git|\.ssh|\.aws|\.gnupg|\.tb|agent-memory|\.env)(?:[/\\\s]|$)"
)
_TRAVERSAL_IN_TEXT = re.compile(r"(?<!\w)\.\.[/\\]")
_LINE_SUFFIX = re.compile(r":\d+(?:-\d+)?$")


def parse_cli_parent_context(raw: str) -> str | dict[str, Any]:
    """Accept a JSON object without changing arbitrary legacy string values."""
    stripped = raw.strip()
    if stripped.startswith("{"):
        try:
            value = json.loads(stripped)
        except json.JSONDecodeError:
            # A legacy summary is allowed to start with a brace. Callers that
            # need strict JSON validation can use the MCP object schema.
            return raw
        if isinstance(value, dict):
            return value
    return raw


def _compact_parent_value(value: Any, limit: int) -> tuple[str, bool]:
    from tb.guardrails import redact_text

    text = " ".join(redact_text(str(value or "")).split())
    if len(text) <= limit:
        return text, False
    return text[: limit - 1].rstrip() + "…", True


def _same_workspace(left: Any, right: Any) -> bool:
    if not left or not right:
        return False
    try:
        return Path(str(left)).expanduser().resolve() == Path(str(right)).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return str(left) == str(right)


def _automatic_parent_lines(
    task: Mapping[str, Any], parent: Mapping[str, Any] | None
) -> tuple[list[str], bool]:
    if not parent or not _same_workspace(parent.get("workspace"), task.get("workspace")):
        return [], False
    lines: list[str] = []
    truncated = False
    title, clipped = _compact_parent_value(parent.get("title"), 120)
    truncated |= clipped
    if title:
        lines.append(f"Parent goal: {title}")
    excerpt, clipped = _compact_parent_value(parent.get("prompt"), 400)
    truncated |= clipped
    if excerpt:
        lines.append(f"Parent task brief: {excerpt}")
    return lines, truncated


def _artifact_path_parts(reference: str) -> list[str]:
    path = reference.split("::", 1)[0].split("#", 1)[0]
    path = _LINE_SUFFIX.sub("", path)
    return [part for part in path.split("/") if part]


def _validate_parent_artifact(reference: str) -> None:
    """Require a relative, visible, short reference rather than a local file."""
    if not reference or len(reference) > MAX_PARENT_ARTIFACT_REF_CHARS:
        raise ValueError(
            f"parent_context 产物引用必须为 1–{MAX_PARENT_ARTIFACT_REF_CHARS} 字符"
        )
    if (
        reference.startswith(("/", "~", "\\"))
        or _WINDOWS_ABSOLUTE.match(reference)
        or "://" in reference
        or "\\" in reference
        or any(ord(char) < 32 for char in reference)
    ):
        raise ValueError("parent_context 产物引用必须是工作区内的相对短引用，不能包含绝对路径或 URL")
    raw_parts = [part for part in reference.split("::", 1)[0].split("#", 1)[0].split("/") if part]
    if any(part in {".", ".."} for part in raw_parts):
        raise ValueError("parent_context 产物引用不能包含路径穿越")
    parts = _artifact_path_parts(reference)
    lowered = [part.casefold() for part in parts]
    if any(part in _SENSITIVE_PARTS for part in lowered):
        raise ValueError("parent_context 产物引用不能指向敏感路径")
    if any(
        part in _SENSITIVE_NAMES
        or part == ".env"
        or part.startswith(".env.")
        or part.endswith((".pem", ".key", ".p12", ".pfx"))
        for part in lowered
    ):
        raise ValueError("parent_context 产物引用不能指向凭据或敏感文件")


def _validate_parent_summary_text(text: str) -> None:
    if (
        _ABSOLUTE_PATH_IN_TEXT.search(text)
        or _SENSITIVE_PATH_IN_TEXT.search(text)
        or _TRAVERSAL_IN_TEXT.search(text)
    ):
        raise ValueError("结构化 parent_context 只能使用相对短引用，不能包含绝对路径或敏感路径")


def _parent_string_list(value: Any, *, field: str) -> tuple[list[str], bool]:
    values = value if isinstance(value, list) else [value]
    if not values or any(not isinstance(item, str) for item in values):
        raise ValueError(f"parent_context.{field} 必须是字符串或字符串数组")
    truncated = len(values) > MAX_PARENT_ITEMS
    result: list[str] = []
    for item in values[:MAX_PARENT_ITEMS]:
        compact, clipped = _compact_parent_value(item, MAX_PARENT_CONTEXT_CHARS)
        truncated |= clipped
        if compact:
            result.append(compact)
    return result, truncated


def _normalize_structured_parent(raw: Mapping[str, Any]) -> tuple[dict[str, list[str]], bool]:
    normalized: dict[str, list[str]] = {}
    truncated = False
    for supplied_key, value in raw.items():
        if not isinstance(supplied_key, str) or supplied_key not in _PARENT_FIELD_ALIASES:
            raise ValueError(f"parent_context 不支持字段: {supplied_key}")
        key = _PARENT_FIELD_ALIASES[supplied_key]
        if key in normalized:
            raise ValueError(f"parent_context 字段重复: {key}")
        if key == "goal" and isinstance(value, list):
            raise ValueError("parent_context.goal 必须是字符串")
        items, clipped = _parent_string_list(value, field=supplied_key)
        truncated |= clipped
        if key == "artifacts":
            for item in items:
                _validate_parent_artifact(item)
        else:
            for item in items:
                _validate_parent_summary_text(item)
        if items:
            normalized[key] = items
    if not normalized:
        raise ValueError("结构化 parent_context 至少需要一个非空摘要字段")
    return normalized, truncated


def _fit_parent_references(references: list[str]) -> tuple[list[str], str, bool]:
    selected: list[str] = []
    truncated = False
    for reference in references:
        candidate = "; ".join([*selected, reference])
        if len(candidate) > MAX_PARENT_ARTIFACT_CHARS:
            truncated = True
            break
        selected.append(reference)
    if len(selected) < len(references):
        truncated = True
    content = "; ".join(selected)
    if truncated:
        suffix = "…"
        candidate = content + ("; " if content else "") + suffix
        while selected and len(candidate) > MAX_PARENT_ARTIFACT_CHARS:
            selected.pop()
            content = "; ".join(selected)
            candidate = content + ("; " if content else "") + suffix
        content = candidate
    return selected, content, truncated


def _allocate_parent_lengths(values: list[str], budget: int) -> list[int]:
    """Fairly share a character budget while retaining every supplied field."""
    allocation = [0] * len(values)
    active = list(range(len(values)))
    remaining = budget
    while active:
        share = remaining // len(active)
        short = [index for index in active if len(values[index]) <= share]
        if short:
            for index in short:
                allocation[index] = len(values[index])
                remaining -= len(values[index])
            active = [index for index in active if index not in short]
            continue
        for index in active:
            allocation[index] = share
        for index in active[: remaining - share * len(active)]:
            allocation[index] += 1
        break
    return allocation


def _clip_parent_value(value: str, limit: int) -> tuple[str, bool]:
    if len(value) <= limit:
        return value, False
    if limit <= 0:
        return "", True
    if limit == 1:
        return "…", True
    return value[: limit - 1].rstrip() + "…", True


def _render_structured_parent(raw: Mapping[str, Any]) -> tuple[str, bool, list[str]]:
    normalized, truncated = _normalize_structured_parent(raw)
    selected_refs: list[str] = []
    artifact_content = ""
    if normalized.get("artifacts"):
        selected_refs, artifact_content, clipped = _fit_parent_references(normalized["artifacts"])
        truncated |= clipped

    text_keys = [key for key in _PARENT_TEXT_FIELDS if normalized.get(key)]
    text_values = ["; ".join(normalized[key]) for key in text_keys]
    line_count = len(text_keys) + (1 if artifact_content else 0)
    fixed = sum(len(_PARENT_LABELS[key]) + 2 for key in text_keys)
    if artifact_content:
        fixed += len(_PARENT_LABELS["artifacts"]) + 2 + len(artifact_content)
    fixed += max(0, line_count - 1)
    budget = max(0, MAX_PARENT_CONTEXT_CHARS - fixed)
    allocations = _allocate_parent_lengths(text_values, budget)

    lines: list[str] = []
    for key, value, allocation in zip(text_keys, text_values, allocations):
        content, clipped = _clip_parent_value(value, allocation)
        truncated |= clipped
        if content:
            lines.append(f"{_PARENT_LABELS[key]}: {content}")
    if artifact_content:
        lines.append(f"{_PARENT_LABELS['artifacts']}: {artifact_content}")
    return "\n".join(lines), truncated, selected_refs


def _build_parent_context(task: dict[str, Any], parent: Mapping[str, Any] | None) -> str:
    """Render and account for the exact parent context persisted on ``task``.

    A structured caller brief takes precedence over automatic parent excerpts.
    Legacy strings retain their original combined representation. Automatic
    excerpts are strictly same-workspace; explicit briefs never cause TB to
    read the other workspace.
    """
    raw = task.pop("parent_context", None)
    task.pop("parent_context_source", None)
    task.pop("parent_context_injected_chars", None)
    task.pop("parent_context_truncated", None)
    task.pop("parent_context_artifacts", None)

    if isinstance(raw, Mapping):
        rendered, truncated, references = _render_structured_parent(raw)
        task["parent_context_source"] = "caller_structured"
        task["parent_context_injected_chars"] = len(rendered)
        task["parent_context_truncated"] = truncated
        if references:
            task["parent_context_artifacts"] = references
        return rendered

    automatic, auto_truncated = _automatic_parent_lines(task, parent)
    summary, legacy_truncated = _compact_parent_value(raw, MAX_PARENT_CONTEXT_CHARS)
    lines = list(automatic)
    if summary:
        lines.append(f"Delegator summary: {summary}")
    if not lines:
        return ""
    if automatic and summary:
        source = "parent_task_auto+caller_string"
    elif automatic:
        source = "parent_task_auto"
    else:
        source = "caller_string"
    task["parent_context_source"] = source
    task["parent_context_injected_chars"] = len("\n".join(lines))
    task["parent_context_truncated"] = auto_truncated or legacy_truncated
    return "\n".join(lines)


def _compact_parent_context(task: dict[str, Any], data_dir: Path) -> str:
    parent_id = task.get("parent_task_id")
    parent = find_task(parent_id, data_dir) if parent_id else None
    return _build_parent_context(task, parent)


def create_task(
    tier: str | None = None,
    title: str | None = None,
    prompt: str | None = None,
    data_dir: Path = DATA_DIR,
    *,
    queue: str | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write a pending task. Caller must already hold the data lock."""
    chosen_tier = _resolve_tier(tier, queue)
    task = {
        "id": new_task_id(),
        "tier": chosen_tier,
        "title": title,
        "prompt": prompt,
        "status": "pending",
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "worker": None,
        "started_at": None,
        "finished_at": None,
        "result": None,
        "error": None,
        "attempt_id": None,
    }
    for key, value in (meta or {}).items():
        if key in {"queue", "tier"} or str(key).startswith("_"):
            continue
        if key not in task:
            task[key] = value
    task.setdefault("workspace", str(Path.cwd()))
    parent_context = _compact_parent_context(task, data_dir)
    if parent_context:
        task["parent_context"] = parent_context
    _record_context_metrics(task)
    write_task_file(task_path(task["id"], "pending", data_dir), task)
    emit_task_event(data_dir, "created", task)
    return task


def _record_context_metrics(task: dict[str, Any]) -> None:
    """Attach the text-free metric block; task writes must not fail on it."""
    try:
        from tb.context_metrics import attach_context_metrics

        attach_context_metrics(task)
    except Exception:
        task.pop("context_metrics", None)


def _move_task(task: dict[str, Any], new_status: str, data_dir: Path) -> dict[str, Any]:
    old_status = str(task.get("status") or "") or None
    old_path = Path(task["_path"]) if task.get("_path") else None
    task["status"] = new_status
    task["updated_at"] = now_iso()
    if "tier" not in task and task.get("queue") in TIERS:
        task["tier"] = task["queue"]
    task.pop("queue", None)
    if task.get("tier") not in TIERS:
        raise ValueError(f"task {task.get('id')} has no valid tier")
    # Metrics are a derived, text-free block: recompute on every state move so
    # legacy records gain the full schema and new verdicts replace stale ones.
    _record_context_metrics(task)
    new_path = task_path(task["id"], new_status, data_dir)
    write_task_file(new_path, task)
    if old_path is not None and old_path.exists() and old_path.resolve() != new_path.resolve():
        old_path.unlink()
    task["_path"] = str(new_path)
    emit_task_event(data_dir, "status_changed", task, from_status=old_status)
    return task


def is_manual_task(task: dict[str, Any]) -> bool:
    """Return whether a task is reserved for an external executor."""
    return bool(task.get("manual") or task.get("external"))


def claim_next(
    tier: str | None = None,
    worker_name: str | None = None,
    data_dir: Path = DATA_DIR,
    *,
    queue: str | None = None,
    external: bool = False,
) -> dict[str, Any] | None:
    """Atomically claim one pending task from the single queue.

    Workers use the default and skip manual tasks. External executors may claim
    either manual or ordinary tasks, across all tiers when ``tier`` is None.
    ``queue=`` remains an alias for ``tier=``. Both paths deliberately share
    this locked pending -> running transition.
    """
    chosen_tier = _optional_tier(tier, queue)
    if not isinstance(worker_name, str) or not worker_name.strip():
        raise ValueError("worker_name is required")
    ensure_layout(data_dir)
    from tb.step_input import coordinate

    coordinate(data_dir)
    with FileLock(data_dir):
        ensure_layout(data_dir)
        pending = list(iter_tasks(data_dir, tier=chosen_tier, status="pending"))
        if not external:
            pending = [task for task in pending if not is_manual_task(task)]
        if pending:
            from tb.pipeline import shared_worktree_claim_blocked

            pending = [task for task in pending if not shared_worktree_claim_blocked(task, data_dir)]
        if not pending:
            return None
        # One queue: arrival order, not the model tier. The tier only
        # chooses which model runs the task after it is claimed.
        pending.sort(key=_arrival_key)
        task = pending[0]
        # Read unconsumed supplement notes/answers before the prompt is built.
        # This runs while the queue lock is held and before pending -> running,
        # so the task snapshot and the consumption watermark cannot race a
        # second worker claiming the same step.
        from tb.supplement_context import attach

        attach(task, data_dir)
        task["worker"] = worker_name
        task["attempt_id"] = uuid.uuid4().hex
        task["started_at"] = now_iso()
        return _move_task(task, "running", data_dir)


def _arrival_key(task: dict[str, Any]) -> tuple[Any, ...]:
    """Sort by a parsed creation timestamp, then by task id."""
    raw = str(task.get("created_at") or "")
    task_id = str(task.get("id") or "")
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return (1, raw, task_id)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (0, stamp.timestamp(), task_id)


def _assert_current_attempt(task: dict[str, Any], attempt_id: str | None) -> None:
    if task["status"] != "running":
        raise TaskStateConflict(f"task {task['id']} is already {task['status']}; late result ignored")
    if attempt_id is not None and task.get("attempt_id") != attempt_id:
        raise TaskStateConflict(f"task {task['id']} attempt is stale; late result ignored")


def record_submission(
    task_id: str,
    artifact: str,
    result: str,
    data_dir: Path = DATA_DIR,
    *,
    attempt_id: str,
) -> dict[str, Any]:
    """Persist an external submission before running its acceptance command."""
    with FileLock(data_dir):
        task = find_task(task_id, data_dir)
        if not task:
            raise FileNotFoundError(task_id)
        _assert_current_attempt(task, attempt_id)
        task["artifact"] = artifact
        task["result"] = result
        task["error"] = None
        task["updated_at"] = now_iso()
        write_task_file(Path(task["_path"]), task)
        return task


def settle_submission(
    task_id: str,
    artifact: str | None,
    result: str,
    acceptance_error: str | None,
    data_dir: Path = DATA_DIR,
    *,
    attempt_id: str,
    execution: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Settle a submission only if its attempt is still current and running."""
    with FileLock(data_dir):
        task = find_task(task_id, data_dir)
        if not task:
            raise FileNotFoundError(task_id)
        # Acceptance may take time. Re-fence after it so cancel/fail/stale work
        # cannot be overwritten by a late external result.
        _assert_current_attempt(task, attempt_id)
        task["artifact"] = artifact
        task["result"] = result
        task["acceptance"] = {
            "attempt_id": attempt_id,
            "status": "rejected" if acceptance_error else "done",
            "error": acceptance_error,
            "checked_at": now_iso(),
        }
        task["execution"] = execution or {"executor": "external", "agent": task.get("worker")}
        task["finished_at"] = now_iso()
        if acceptance_error:
            task["error"] = acceptance_error
            task["status"] = "failed"
            task["result_path"] = str(persist_task_artifact(task, data_dir))
            task["status"] = "running"
            return _move_task(task, "failed", data_dir)
        task["error"] = None
        task["status"] = "done"
        task["result_path"] = str(persist_task_artifact(task, data_dir))
        task["status"] = "running"
        return _move_task(task, "done", data_dir)


def finish_task(
    task_id: str,
    result: str,
    data_dir: Path = DATA_DIR,
    *,
    attempt_id: str | None = None,
    execution: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with FileLock(data_dir):
        task = find_task(task_id, data_dir)
        if not task:
            raise FileNotFoundError(task_id)
        _assert_current_attempt(task, attempt_id)
        task["result"] = result
        task["error"] = None
        task["execution"] = execution or {"executor": "legacy"}
        task["finished_at"] = now_iso()
        task["status"] = "done"
        task["result_path"] = str(persist_task_artifact(task, data_dir))
        task["status"] = "running"
        return _move_task(task, "done", data_dir)


def requeue_task_locked(
    task: dict[str, Any],
    data_dir: Path,
    *,
    tier: str | None = None,
    queue: str | None = None,
    input_resume: bool = False,
    feedback: str | None = None,
) -> dict[str, Any]:
    """Return a finished task to pending. Caller must already hold the data lock."""
    if (task["status"] in {"pending", "running", "input_blocked"}
            or (task["status"] == "needs_input" and not input_resume)):
        raise ValueError(f"task {task['id']} is {task['status']}; 不能重新执行")
    chosen_tier = _optional_tier(tier, queue)
    if chosen_tier is not None:
        task["tier"] = chosen_tier
    if not input_resume:
        plan_error = (task.get("plan") or {}).get("error") if isinstance(task.get("plan"), dict) else None
        prior_error = (
            feedback
            or (task.get("acceptance") or {}).get("error")
            or task.get("error")
            or plan_error
        )
        reason = str(prior_error or "").strip()
        if reason:
            prev = task.get("retry_feedback")
            attempt = int(prev.get("attempt") or 0) + 1 if isinstance(prev, dict) else 1
            task["retry_feedback"] = {
                "attempt": attempt,
                "previous_status": task.get("status"),
                "reason": reason[-1200:],
                "recorded_at": now_iso(),
            }
        else:
            task.pop("retry_feedback", None)
    plan = task.get("plan")
    if isinstance(plan, dict):
        if plan.get("status") == "dispatched" and plan.get("pipeline_id"):
            raise ValueError(f"规划任务 {task['id']} 已生成流水线 {plan['pipeline_id']}，不能重复执行")
        plan["status"] = "planning"
        plan["error"] = None
        plan.pop("fallback", None)
    task.pop("input_wait", None)
    for key in (
        "error",
        "result",
        "result_path",
        "artifact",
        "attempt_id",
        "worker",
        "started_at",
        "finished_at",
        "acceptance",
        "execution",
    ):
        task[key] = None
    task.pop("queue", None)
    return _move_task(task, "pending", data_dir)


def requeue_task(
    task_id: str,
    data_dir: Path = DATA_DIR,
    *,
    tier: str | None = None,
    queue: str | None = None,
    feedback: str | None = None,
) -> dict[str, Any]:
    """Run a finished task again, optionally on another model tier."""
    chosen_tier = _optional_tier(tier, queue)
    with FileLock(data_dir):
        task = find_task(task_id, data_dir)
        if not task:
            raise FileNotFoundError(task_id)
        resolved_feedback = feedback
        pipeline_id = task.get("pipeline_id")
        step_id = task.get("step_id")
        if not resolved_feedback and pipeline_id and step_id:
            try:
                from tb.pipeline import find_step, load_pipeline

                step = find_step(load_pipeline(str(pipeline_id), data_dir), str(step_id))
                if step and step.get("error"):
                    resolved_feedback = str(step["error"])
            except FileNotFoundError:
                pass
        task = requeue_task_locked(task, data_dir, tier=chosen_tier, feedback=resolved_feedback)
        chosen = str(task["tier"])
        has_review = isinstance(task.get("review_of"), dict)
    if pipeline_id and step_id:
        from tb.pipeline import mark_step_requeued

        mark_step_requeued(str(pipeline_id), str(step_id), chosen, data_dir)
    if has_review:
        from tb.review import mark_review_requeued

        mark_review_requeued(task_id, chosen, data_dir)
    from tb.worker import maybe_autostart

    maybe_autostart(chosen, data_dir)
    return task


def fail_task(
    task_id: str,
    error: str,
    data_dir: Path = DATA_DIR,
    *,
    attempt_id: str | None = None,
) -> dict[str, Any]:
    with FileLock(data_dir):
        task = find_task(task_id, data_dir)
        if not task:
            raise FileNotFoundError(task_id)
        _assert_current_attempt(task, attempt_id)
        task["error"] = error
        task["finished_at"] = now_iso()
        task["status"] = "failed"
        task["result_path"] = str(persist_task_artifact(task, data_dir))
        task["status"] = "running"
        return _move_task(task, "failed", data_dir)


def cancel_task_locked(task: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    """Mark a finished attempt canceled. Caller must already hold the data lock."""
    if task["status"] in {"done", "failed", "canceled"}:
        raise ValueError(f"task {task['id']} is already {task['status']}")
    if task["status"] == "needs_input":
        from tb.step_input import close_locked

        close_locked(task, data_dir)
    task["finished_at"] = now_iso()
    return _move_task(task, "canceled", data_dir)


def cancel_task(task_id: str, data_dir: Path = DATA_DIR) -> dict[str, Any]:
    with FileLock(data_dir):
        task = find_task(task_id, data_dir)
        if not task:
            raise FileNotFoundError(task_id)
        canceled = cancel_task_locked(task, data_dir)
        pipeline_id = task.get("pipeline_id")
        needs_settle = bool(
            pipeline_id
            or isinstance(task.get("plan"), dict)
            or isinstance(task.get("review_of"), dict)
            or isinstance(task.get("workspace_decision_of"), dict)
        )
    # State fencing happens before signaling, so a late response cannot win the race.
    from tb.dsh import cancel_execution

    cancel_execution(task_id, data_dir)
    if needs_settle:
        # A waiting task has no worker to settle its step/plan/review, so cancel must do it.
        from tb.pipeline import on_task_settled

        on_task_settled(task_id, data_dir)
    return canceled


def counts(data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """Count tasks once by status, then bucket the same set by model tier."""
    ensure_layout(data_dir)
    task_status = {status: 0 for status in STATUSES}
    by_tier = {tier: {status: 0 for status in STATUSES} for tier in TIERS}
    for status in STATUSES:
        folder = data_dir / "tasks" / status
        if not folder.exists():
            continue
        for path in sorted(folder.glob("*.json")):
            try:
                task = read_task_file(path)
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            task_status[status] += 1
            tier = task.get("tier")
            if tier in by_tier:
                by_tier[tier][status] += 1
    return _TaskCounts({"task_status": task_status, "by_tier": by_tier})


def pending_count(
    queue: str | None = None,
    data_dir: Path = DATA_DIR,
    *,
    include_manual: bool = True,
    tier: str | None = None,
) -> int:
    chosen_tier = _resolve_tier(tier, queue)
    if include_manual:
        return counts(data_dir)[chosen_tier]["pending"]
    return sum(
        not is_manual_task(task)
        for task in iter_tasks(data_dir, tier=chosen_tier, status="pending")
    )
