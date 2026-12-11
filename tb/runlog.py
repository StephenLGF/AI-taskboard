"""Read-only access to an attempt's execution log with a redacted summary.

Executors append the provider's raw JSON lines to
``<data_dir>/runs/<task_id>/<attempt_id>.events.jsonl`` and stderr to the
matching ``.stderr.log``.  This module only reads those files: it never
creates, truncates or rewrites a log.  Callers get a small, safe view for a
UI, while the full ``event`` objects remain available for inspection.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from tb.guardrails import redact_obj, redact_text

MAX_SUMMARY_CHARS = 200
EVENTS_SUFFIX = ".events.jsonl"
STDERR_SUFFIX = ".stderr.log"

_TOOL_EVENT_TYPES = frozenset({"tool_call", "tool_use", "function_call"})
_NON_TOOL_STEP_TYPES = frozenset(
    {"", "user_input", "agent_response", "thinking", "planner_response", "error_message"}
)
_DETAIL_FIELDS = (
    "message",
    "text",
    "error",
    "name",
    "tool",
    "tool_name",
    "command",
    "input",
    "arguments",
    "parameters",
    "output",
    "result",
    "response",
    "status",
    "subtype",
    "content",
)


def read_execution(
    task: dict,
    data_dir: Path,
    *,
    max_events: int = 20,
    max_chars: int = 4000,
) -> dict:
    """Return a read-only, redacted summary of the task's current attempt.

    The current ``attempt_id`` file is preferred.  When it no longer exists
    (for example because a retry replaced the attempt) the newest
    ``*.events.jsonl`` in the task's run directory is used instead.  Unparsable
    or non-object lines are ignored.  Missing directories and files never
    raise: the result simply reports ``found=False``.
    """
    event_limit = _limit(max_events, 20)
    char_limit = _limit(max_chars, 4000)
    record = task if isinstance(task, dict) else {}
    task_id = _text(record.get("id")) or _text(record.get("task_id"))
    requested_attempt = _text(record.get("attempt_id"))

    result: dict[str, Any] = {
        "attempt_id": requested_attempt,
        "found": False,
        "event_count": 0,
        "tool_calls": 0,
        "event_types": {},
        "events": [],
        "stderr_tail": "",
        "truncated": False,
    }
    if not task_id or not _safe_component(task_id):
        return result
    try:
        run_dir = Path(data_dir) / "runs" / task_id
    except (TypeError, ValueError):
        return result
    if not run_dir.is_dir():
        return result

    selected = _select_events_file(run_dir, requested_attempt)
    if selected is None:
        return result
    try:
        raw = selected.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return result

    attempt_id = selected.name[: -len(EVENTS_SUFFIX)]
    result["attempt_id"] = attempt_id
    result["found"] = True

    parsed = _parse_lines(raw)
    result["event_count"] = len(parsed)
    result["event_types"] = _event_types(parsed)
    result["tool_calls"] = _tool_calls(parsed)
    truncated = len(parsed) > event_limit

    start = max(0, len(parsed) - event_limit)
    rendered: list[dict[str, Any]] = []
    for index in range(start, len(parsed)):
        summary, clipped = _summarize(parsed[index])
        truncated = truncated or clipped
        rendered.append(
            {"index": index, "event": parsed[index], "summary": summary}
        )
    result["events"] = rendered

    stderr_path = run_dir / f"{attempt_id}{STDERR_SUFFIX}"
    stderr_text = _read_text(stderr_path)
    if stderr_text is not None:
        if len(stderr_text) > char_limit:
            truncated = True
        tail = stderr_text[-char_limit:] if char_limit else ""
        result["stderr_tail"] = redact_text(tail)

    result["truncated"] = truncated
    return result


def _limit(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, parsed)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _safe_component(value: str) -> bool:
    """Reject separators so a task id cannot escape the runs directory."""
    if not value or value in {".", ".."}:
        return False
    if "/" in value or "\\" in value or "\x00" in value:
        return False
    return Path(value).name == value


def _select_events_file(run_dir: Path, requested_attempt: str) -> Path | None:
    if requested_attempt and _safe_component(requested_attempt):
        candidate = run_dir / f"{requested_attempt}{EVENTS_SUFFIX}"
        if candidate.is_file():
            return candidate

    candidates: list[Path] = []
    try:
        names = os.listdir(run_dir)
    except OSError:
        return None
    for name in names:
        if not name.endswith(EVENTS_SUFFIX):
            continue
        path = run_dir / name
        try:
            if path.is_file():
                candidates.append(path)
        except OSError:
            continue
    if not candidates:
        return None

    def freshness(path: Path) -> tuple[int, str]:
        try:
            return (path.stat().st_mtime_ns, path.name)
        except OSError:
            return (-1, path.name)

    return max(candidates, key=freshness)


def _parse_lines(raw: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _event_kind(event: dict[str, Any]) -> str:
    for key in ("type", "event"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "unknown"


def _event_types(events: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for event in events:
        kind = _event_kind(event)
        counts[kind] = counts.get(kind, 0) + 1
    return counts


class ToolCallCounter:
    """Count tool calls once per call, whichever event shape reports them.

    One attempt log can carry two shapes: the DSH CLI normalizes its own turns
    into ``tool_call`` / ``assistant.tool_use`` events and passes upstream
    ``step_update`` records through unchanged.  The live budget stop and the
    number shown in the console must agree, so both use this counter: normalized
    calls dedupe by ``callId``, step updates dedupe by
    ``(conversation_id, step_index)`` (ACTIVE and DONE describe one step), and
    the two shapes are summed because they describe different sessions.
    """

    def __init__(self) -> None:
        self.calls = 0
        self._call_ids: set[str] = set()
        self._steps: set[tuple[str, int]] = set()

    def feed(self, event: Any) -> int:
        """Account for one event and return the running total."""
        if not isinstance(event, dict):
            return self.calls
        kind = _event_kind(event)
        if kind in _TOOL_EVENT_TYPES:
            call_id = _text(event.get("callId")) or _text(event.get("call_id"))
            if call_id:
                if call_id in self._call_ids:
                    return self.calls
                self._call_ids.add(call_id)
            self.calls += 1
            return self.calls
        if kind == "assistant":
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                self.calls += sum(
                    isinstance(block, dict) and block.get("type") == "tool_use"
                    for block in content
                )
            return self.calls
        if kind == "step_update":
            step = event.get("step_update")
            step = step if isinstance(step, dict) else event
            step_type = _text(step.get("step_type")).lower()
            if step_type in _NON_TOOL_STEP_TYPES:
                return self.calls
            step_index = step.get("step_index")
            conversation = _text(step.get("conversation_id")) or _text(event.get("conversation_id"))
            if isinstance(step_index, int):
                key = (conversation, step_index)
                if key in self._steps:
                    return self.calls
                self._steps.add(key)
            self.calls += 1
            return self.calls
        return self.calls


def count_tool_calls(events: list[dict[str, Any]]) -> int:
    """Total tool calls in a parsed event log; the display uses this view."""
    counter = ToolCallCounter()
    for event in events:
        counter.feed(event)
    return counter.calls


def _tool_calls(events: list[dict[str, Any]]) -> int:
    return count_tool_calls(events)


def _summarize(event: dict[str, Any]) -> tuple[str, bool]:
    """Return ``(summary, clipped)`` for one parsed event.

    Sensitive mapping keys are masked before the fields are rendered, then
    ``redact_text`` scrubs credentials embedded in free text.
    """
    kind = _event_kind(event)
    detail = _detail(redact_obj(event), kind)
    text = f"{kind}: {detail}" if detail else kind
    text = redact_text(text)
    clipped = len(text) > MAX_SUMMARY_CHARS
    return text[:MAX_SUMMARY_CHARS], clipped


def _detail(event: dict[str, Any], kind: str) -> str:
    if kind == "assistant":
        detail = _assistant_detail(event)
        if detail:
            return detail
    elif kind in _TOOL_EVENT_TYPES:
        detail = _tool_detail(event)
        if detail:
            return detail
    elif kind == "result":
        detail = _result_detail(event)
        if detail:
            return detail
    elif kind == "step_update":
        detail = _step_detail(event)
        if detail:
            return detail
    return _generic_detail(event)


def _assistant_detail(event: dict[str, Any]) -> str:
    message = event.get("message")
    message = message if isinstance(message, dict) else event
    parts: list[str] = []
    text = _text(message.get("text"))
    if text:
        parts.append(text)
    content = message.get("content")
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                parts.append(_preview(block))
                continue
            block_type = _text(block.get("type"))
            if block_type == "text":
                text = _text(block.get("text"))
                if text:
                    parts.append(text)
            elif block_type in {"thinking", "reasoning"}:
                text = _text(block.get("thinking") or block.get("text"))
                if text:
                    parts.append(f"thinking: {text}")
            elif block_type == "tool_use":
                name = _text(block.get("name")) or "tool"
                parts.append(f"tool {name}: {_preview(block.get('input'))}")
            elif block_type == "tool_result":
                parts.append(f"tool_result: {_preview(block.get('content'))}")
    return "; ".join(part for part in parts if part)


def _tool_detail(event: dict[str, Any]) -> str:
    function = event.get("function")
    function = function if isinstance(function, dict) else {}
    name = (
        _text(event.get("name"))
        or _text(event.get("tool_name"))
        or _text(event.get("tool"))
        or _text(function.get("name"))
    )
    payload = (
        event.get("input")
        or event.get("arguments")
        or event.get("parameters")
        or function.get("arguments")
    )
    if name and payload is not None:
        return f"{name}: {_preview(payload)}"
    return name or (_preview(payload) if payload is not None else "")


def _result_detail(event: dict[str, Any]) -> str:
    payload = event.get("result")
    payload = payload if isinstance(payload, dict) else event
    parts: list[str] = []
    status = _text(payload.get("status")) or _text(payload.get("subtype"))
    if status:
        parts.append(f"status={status}")
    error = payload.get("error")
    if error not in (None, "", [], {}):
        parts.append(f"error={_preview(error)}")
    for key in ("result", "text", "response", "output"):
        value = payload.get(key)
        if value not in (None, "", [], {}) and not isinstance(value, dict):
            parts.append(_preview(value))
        elif isinstance(value, dict):
            parts.append(f"{key}={_preview(value)}")
    return "; ".join(part for part in parts if part)


def _step_detail(event: dict[str, Any]) -> str:
    step = event.get("step_update")
    step = step if isinstance(step, dict) else event
    parts: list[str] = []
    step_type = _text(step.get("step_type"))
    if step_type:
        parts.append(f"step_type={step_type}")
    for key in ("title", "tool_name", "action", "text", "content", "output", "error"):
        value = step.get(key)
        if value in (None, "", [], {}):
            continue
        parts.append(f"{key}={_preview(value)}")
    return "; ".join(parts)


def _generic_detail(event: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in _DETAIL_FIELDS:
        value = event.get(key)
        if value in (None, "", [], {}):
            continue
        parts.append(_preview(value))
    if parts:
        return "; ".join(parts)
    return _preview({key: value for key, value in event.items() if key not in {"type", "event"}})


def _preview(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return str(value)


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
