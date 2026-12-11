"""Read-only drift analysis for a compiled Pipeline.

The report is derived purely from the pipeline document and optional task
records.  Nothing here reads ``~/.tb`` or writes to a data directory.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
import posixpath
import re
from typing import Any

MAX_SIGNALS = 50
MAX_MESSAGE_CHARS = 200

INFORMATION = "information"
WARNING = "warning"
CRITICAL = "critical"

_LEVEL_PRIORITY = {
    CRITICAL: 0,
    WARNING: 1,
    INFORMATION: 2,
}

_ARTIFACT_PATH = re.compile(r"^(?:/|~(?:/|$)|[A-Za-z]:[\\/]|\.{1,2}(?:/|$))")
_WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:/")


def drift_report(pipeline: dict, tasks_by_id: dict | None = None) -> dict:
    """Return goal/title/status plus drift signals and completion checkpoints.

    ``tasks_by_id`` maps task id to a task record; it is only used in memory to
    resolve plan goal metadata, step mode fallbacks, and completion timestamps.
    Unknown or malformed entries are ignored so the analysis stays read-only
    and tolerant of partial data.
    """
    if not isinstance(pipeline, dict):
        raise ValueError("pipeline 必须是对象")
    steps = [step for step in pipeline.get("steps") or [] if isinstance(step, dict)]
    tasks = tasks_by_id if isinstance(tasks_by_id, dict) else {}

    signals: list[dict[str, Any]] = []
    for step in steps:
        _step_signals(step, pipeline, tasks, signals)
    _stall_signal(steps, signals)
    signals = _cap_signals(signals)

    checkpoints = _checkpoints(steps, tasks)
    counts = {INFORMATION: 0, WARNING: 0, CRITICAL: 0}
    for signal in signals:
        counts[signal["level"]] += 1
    total = len(steps)
    done = sum(1 for step in steps if str(step.get("status") or "") == "done")
    raw_status = pipeline.get("status")
    status = raw_status.strip() if isinstance(raw_status, str) and raw_status.strip() else "unknown"
    summary = (
        f"{done}/{total} 步已完成；"
        f"{counts[CRITICAL]} critical、{counts[WARNING]} warning、"
        f"{counts[INFORMATION]} information 信号。"
    )

    return {
        "goal": _goal(pipeline, tasks),
        "title": str(pipeline.get("title") or ""),
        "status": status,
        "signals": signals,
        "checkpoints": checkpoints,
        "summary": summary,
    }


def _cap_signals(signals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(signals) <= MAX_SIGNALS:
        return signals
    ranked = sorted(
        enumerate(signals),
        key=lambda pair: (_LEVEL_PRIORITY.get(pair[1]["level"], 3), pair[0]),
    )[:MAX_SIGNALS]
    ranked.sort(key=lambda pair: pair[0])
    return [signal for _, signal in ranked]


def _step_signals(
    step: dict[str, Any],
    pipeline: dict[str, Any],
    tasks: dict[str, Any],
    out: list[dict[str, Any]],
) -> None:
    step_id = _step_id(step)
    status = str(step.get("status") or "")
    mode = _mode_of(step, tasks)

    if status == "rejected":
        out.append(_signal("step_rejected", CRITICAL, step_id, _with_error("步骤被拒绝", step)))
    elif status == "failed":
        out.append(_signal("step_failed", CRITICAL, step_id, _with_error("步骤执行失败", step)))

    if status == "done" and mode == "write":
        if not _has_entries(step.get("files")) and not _has_entries(step.get("deliverables")):
            out.append(_signal(
                "write_step_empty_output",
                WARNING,
                step_id,
                "write 步骤已完成，但 files 与 deliverables 都为空",
            ))

    if status == "done" and _zero_changes(step.get("changes")):
        level = INFORMATION if mode == "read" else WARNING
        out.append(_signal(
            "done_step_no_changes",
            level,
            step_id,
            "done 步骤 changes 的 added/modified/deleted 计数均为 0",
        ))

    if mode == "write" and not _has_entries(step.get("scope")):
        out.append(_signal(
            "write_step_missing_scope",
            WARNING,
            step_id,
            "write 步骤未声明 scope，无法校验改动范围",
        ))

    outside = _artifact_outside_workspace(step, pipeline)
    if outside is not None:
        out.append(_signal(
            "artifact_outside_workspace",
            WARNING,
            step_id,
            f"artifact 指向工作目录之外的路径: {outside}",
        ))


def _stall_signal(steps: list[dict[str, Any]], out: list[dict[str, Any]]) -> None:
    waiting = [step for step in steps if str(step.get("status") or "") == "waiting"]
    if not waiting:
        return
    if any(str(step.get("status") or "") in {"queued", "running"} for step in steps):
        return
    names = ", ".join(_step_id(step) for step in waiting)
    first_waiting = _step_id(waiting[0]) or None
    out.append(_signal(
        "waiting_stalled",
        WARNING,
        first_waiting,
        f"{len(waiting)} 个 waiting 步骤没有 queued/running 任务推动: {names}",
    ))


def _checkpoints(steps: list[dict[str, Any]], tasks: dict[str, Any]) -> list[dict[str, Any]]:
    total = len(steps)
    done = 0
    latest: str | None = None
    result: list[dict[str, Any]] = []
    for step in steps:
        if str(step.get("status") or "") != "done":
            continue
        done += 1
        finished = _finished_at(step, tasks)
        if finished and (latest is None or _is_later(finished, latest)):
            latest = finished
        result.append({
            "step_id": _step_id(step),
            "done": done,
            "total": total,
            "completed_at": latest,
        })
    return result


def _parse_iso(value: str) -> datetime | None:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _is_later(candidate: str, current: str) -> bool:
    cand_dt = _parse_iso(candidate)
    curr_dt = _parse_iso(current)
    if cand_dt is not None and curr_dt is not None:
        return cand_dt > curr_dt
    return candidate > current


def _finished_at(step: dict[str, Any], tasks: dict[str, Any]) -> str | None:
    task_id = step.get("task_id")
    if task_id is not None:
        task = tasks.get(str(task_id))
        if isinstance(task, dict):
            for key in ("finished_at", "completed_at", "updated_at"):
                value = task.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    for key in ("finished_at", "completed_at", "settled_at", "updated_at"):
        value = step.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _goal(pipeline: dict[str, Any], tasks: dict[str, Any]) -> str:
    value = pipeline.get("goal")
    if isinstance(value, str) and value.strip():
        return value.strip()
    plan = pipeline.get("plan")
    if isinstance(plan, dict):
        value = plan.get("goal")
        if isinstance(value, str) and value.strip():
            return value.strip()
    pipeline_id = pipeline.get("id")
    if isinstance(pipeline_id, str) and pipeline_id.strip():
        pid = pipeline_id.strip()
        for task in tasks.values():
            if not isinstance(task, dict):
                continue
            task_plan = task.get("plan")
            if isinstance(task_plan, dict) and task_plan.get("pipeline_id") == pid:
                goal = task_plan.get("goal")
                if isinstance(goal, str) and goal.strip():
                    return goal.strip()
    return ""


def _mode_of(step: dict[str, Any], tasks: dict[str, Any]) -> str | None:
    mode = step.get("mode")
    if mode in {"read", "write"}:
        return str(mode)
    task_id = step.get("task_id")
    if task_id is not None:
        task = tasks.get(str(task_id))
        if isinstance(task, dict) and task.get("mode") in {"read", "write"}:
            return str(task["mode"])
    # Older pipeline files only kept the deterministic prompt prefix.
    prompt = str(step.get("prompt") or "")
    if prompt.startswith("只读任务"):
        return "read"
    if prompt.startswith("仅在获准"):
        return "write"
    return None


def _zero_changes(changes: Any) -> bool:
    if not isinstance(changes, dict):
        return False
    counts = changes.get("counts")
    if isinstance(counts, dict):
        values = [counts.get(key) for key in ("added", "modified", "deleted")]
    else:
        values = [changes.get(key) for key in ("added", "modified", "deleted")]
        values = [len(value) if isinstance(value, list) else value for value in values]
    return all(isinstance(value, int) and not isinstance(value, bool) and value == 0 for value in values)


def _extract_artifact_candidate(artifact: Any) -> str | None:
    if isinstance(artifact, dict):
        artifact = artifact.get("path")
    if not isinstance(artifact, str) or not artifact.strip():
        return None
    first_line = next((line.strip() for line in artifact.splitlines() if line.strip()), "")
    if not first_line:
        return None
    # The host appends a parenthesised note after a spilled artifact path.
    candidate = first_line.split("（", 1)[0].strip()
    if candidate.startswith("file://"):
        candidate = candidate[7:].strip()
    if not candidate:
        return None
    if _ARTIFACT_PATH.match(candidate):
        return candidate
    if not any(ch.isspace() for ch in candidate) and ("/" in candidate or "\\" in candidate):
        norm = posixpath.normpath(candidate.replace("\\", "/"))
        if norm == ".." or norm.startswith("../"):
            return candidate
    return None


def _artifact_outside_workspace(step: dict[str, Any], pipeline: dict[str, Any]) -> str | None:
    candidate = _extract_artifact_candidate(step.get("artifact"))
    if candidate is None:
        return None
    workspace = step.get("workspace") or pipeline.get("workspace")
    if not isinstance(workspace, str) or not workspace.strip():
        return None
    return candidate if _outside_workspace(candidate, workspace) else None


def _expand_tilde(path: str) -> str:
    if path == "~" or path.startswith("~/"):
        return os.path.expanduser(path).replace("\\", "/")
    return path


def _outside_workspace(candidate: str, workspace: str) -> bool:
    artifact = _expand_tilde(candidate.replace("\\", "/"))
    ws = _expand_tilde(workspace.strip().replace("\\", "/"))

    absolute = posixpath.isabs(artifact) or bool(_WINDOWS_ABSOLUTE.match(artifact))
    if not absolute:
        normalized = posixpath.normpath(artifact)
        return normalized == ".." or normalized.startswith("../")

    if not posixpath.isabs(ws) and not _WINDOWS_ABSOLUTE.match(ws):
        return False
    ws_norm = posixpath.normpath(ws)
    if ws_norm != "/":
        ws_norm = ws_norm.rstrip("/")
    art_norm = posixpath.normpath(artifact)
    if ws_norm == "/":
        return False
    return not (art_norm == ws_norm or art_norm.startswith(ws_norm + "/"))


def _has_entries(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set)):
        return any(
            (bool(item.strip()) if isinstance(item, str) else bool(item))
            for item in value
        )
    return bool(value)


def _step_id(step: dict[str, Any]) -> str:
    return str(step.get("id") or "")


def _with_error(prefix: str, step: dict[str, Any]) -> str:
    error = step.get("error")
    if isinstance(error, str) and error.strip():
        return f"{prefix}: {error.strip()}"
    return prefix


def _signal(code: str, level: str, step_id: str | None, message: str) -> dict[str, Any]:
    text = str(message)
    if len(text) > MAX_MESSAGE_CHARS:
        text = text[: MAX_MESSAGE_CHARS - 1] + "…"
    return {"code": code, "level": level, "step_id": step_id, "message": text}
