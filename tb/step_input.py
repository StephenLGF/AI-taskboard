"""Exit-and-requeue question handling for explicitly enabled pipeline steps."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from tb import guardrails as guard
from tb import supplements as channel
from tb.paths import task_path
from tb.store import (
    FileLock, _assert_current_attempt, _move_task, find_task, iter_tasks,
    now_iso, requeue_task_locked, write_task_file,
)
from tb.task_policy import build_execution_prompt

WAIT_TIME = guard.WAIT_TIMEOUT
QUESTION_PREFIX = "step-question-"
FIELD = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}\Z")
MAX_ANSWER = 1000


def _now() -> datetime:
    return datetime.now(timezone.utc)


def parse_request(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != {"field", "question", "reason", "expected_answer"}:
        raise ValueError("invalid input_request fields")
    request = {}
    for key, limit in (("field", 64), ("question", 300), ("reason", 200), ("expected_answer", 100)):
        text = value[key]
        if not isinstance(text, str) or not 0 < len(text.strip()) <= limit:
            raise ValueError(f"invalid input_request {key}")
        request[key] = text.strip()
    if not FIELD.fullmatch(request["field"]):
        raise ValueError("invalid input_request field name")
    return request


def from_final(text: str) -> Any:
    """Adapt providers whose only custom output is a single final text string."""
    if not text.lstrip().startswith("{"):
        return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(value, dict) or "input_request" not in value:
        return None
    if set(value) != {"input_request"}:
        raise ValueError("input_request must be the only terminal result")
    return parse_request(value["input_request"])


def _path(data_dir: Path, plan_id: str) -> Path:
    from tb.supplement_cli import plan_channel_dir

    return channel.supplement_path(plan_channel_dir(data_dir, plan_id))


def _record(path: Path, task: dict[str, Any], *, kind: str, content: str, id_: str, status: str) -> dict[str, Any]:
    now = _now().isoformat()
    item = channel._build_record(
        plan_id=task["pipeline_id"], step_id=task["step_id"], kind=kind, content=content,
        record_id=id_, status=status, created_at=now, consumed_at=None, now=now,
    )
    channel._append_line(path, item)
    return item


def _status(path: Path, record: dict[str, Any], status: str) -> dict[str, Any]:
    if record["status"] == status:
        return record
    item = {**record, "status": status, "consumed_at": _now().isoformat() if status == "consumed" else None}
    channel._append_line(path, item)
    return item


def _records(path: Path, plan_id: str) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for row in channel.list(path.parent, plan_id=plan_id)}


def _question(path: Path, task: dict[str, Any], records: dict[str, dict[str, Any]]) -> dict[str, Any]:
    wait = task["input_wait"]
    return records.get(wait["id"]) or _record(
        path, task, kind="question", content=json.dumps(wait, ensure_ascii=False), id_=wait["id"], status="open",
    )


def _block(task: dict[str, Any], data_dir: Path, reason: str) -> str:
    task["error"] = reason
    task["worker"] = None
    task["finished_at"] = now_iso()
    return _move_task(task, "input_blocked", data_dir)["status"]


def _wait_from_record(record: Mapping[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    """Rebuild the task-side wait for an existing question record."""
    try:
        payload = json.loads(record["content"])
    except (json.JSONDecodeError, TypeError, KeyError):
        payload = {}
    wait = {**payload, "id": record["id"], "task_id": task["id"], "attempt_id": task["attempt_id"]}
    wait.setdefault("expires_at", (_now() + WAIT_TIME).isoformat())
    wait.setdefault("content_hash", guard.payload_hash(record["content"]))
    return wait


def park(task: dict[str, Any], raw: Any, execution: dict[str, Any], data_dir: Path) -> str:
    request = guard.redact_mapping(parse_request(raw))
    with FileLock(data_dir):
        current = find_task(task["id"], data_dir)
        if current is None:
            raise FileNotFoundError(task["id"])
        _assert_current_attempt(current, task["attempt_id"])
        if not current.get("input_enabled") or not current.get("pipeline_id") or not current.get("step_id"):
            raise ValueError("input_request is not enabled for this step")
        current.setdefault("input_diagnostics", []).append({"attempt_id": task["attempt_id"], **execution})
        if execution.get("tool_calls"):
            return _block(current, data_dir, "input_request after tool calls: replay safety requires manual review")
        path = _path(data_dir, current["pipeline_id"])
        with channel._exclusive_lock(path.parent):
            records = _records(path, current["pipeline_id"])
            # Content-hash dedupe runs before budgeting: an identical gap is
            # the same round, not a new one, and is never written twice.
            duplicate = guard.find_duplicate(records.values(), current["step_id"], request)
            if duplicate is not None:
                if duplicate["status"] in {"open", "answered"}:
                    current["input_wait"] = _wait_from_record(duplicate, current)
                    current["worker"] = None
                    current["finished_at"] = now_iso()
                    _move_task(current, "needs_input", data_dir)
                    return "needs_input"
                return _block(current, data_dir, "repeated input gap: same content hash, manual review required")
            state = guard.budget_state(records.values(), current["step_id"])
            reason = guard.budget_reason(state)
            if reason is not None:
                return _block(current, data_dir, reason)
            wait = {
                **request, "id": QUESTION_PREFIX + task["attempt_id"], "task_id": task["id"],
                "attempt_id": task["attempt_id"], "content_hash": guard.content_hash(request),
                "expires_at": (_now() + WAIT_TIME).isoformat(),
            }
            current["input_wait"] = wait
            current["worker"] = None
            current["finished_at"] = now_iso()
            # The waiting task is the outbox: reconciliation can publish the
            # question if the process stops between these two writes.
            _move_task(current, "needs_input", data_dir)
            _question(path, current, records)
    return "needs_input"


def _answer_item(path: Path, task: dict[str, Any], question: dict[str, Any],
                 content: str, *, default: bool = False,
                 prefix: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    prefix = prefix or ("default-" if default else "answer-")
    answer = _record(path, task, kind="answer", content=content, id_=prefix + question["id"], status="answered")
    return answer, _status(path, question, "answered")


def _snapshot(task: dict[str, Any], wait: dict[str, Any], content: str, source: str,
              *, assumption: str | None = None) -> list[dict[str, Any]]:
    items = task.get("input_context", [])
    if any(item["id"] == wait["id"] for item in items):
        return items
    item = {**wait, "answer": content, "source": source}
    if assumption is not None:
        item["assumption"] = assumption
    items = [*items, item]
    build_execution_prompt({**task, "input_context": items})  # validate the complete prompt before accepting
    return items


def task_options(step: dict[str, Any]) -> dict[str, Any]:
    if not step.get("input_enabled"):
        return {}
    keys = ("id", "title", "prompt", "needs", "accept", "workspace", "executor", "timeout_seconds", "input_defaults")
    snapshot = json.dumps({key: step.get(key) for key in keys}, sort_keys=True, ensure_ascii=False)
    return {"input_enabled": True, "input_defaults": step.get("input_defaults", {}),
            "input_contract": hashlib.sha256(snapshot.encode()).hexdigest()}


def _same_contract(task: dict[str, Any], data_dir: Path) -> bool:
    from tb.pipeline import load_pipeline

    try:
        plan = load_pipeline(task["pipeline_id"], data_dir)
    except FileNotFoundError:
        return False
    step = next((item for item in plan["steps"] if item["id"] == task["step_id"]), None)
    return bool(step and step.get("task_id") == task["id"] and task.get("input_contract")
                and task_options(step).get("input_contract") == task["input_contract"])


def _advance(task: dict[str, Any], path: Path, question: dict[str, Any], answer: dict[str, Any] | None,
             data_dir: Path) -> bool:
    wait = task["input_wait"]
    assumption = None
    if answer is None and question["status"] == "open":
        if _now() < datetime.fromisoformat(wait["expires_at"]):
            return False
        default = task.get("input_defaults", {}).get(wait["field"])
        content = guard.assumption_text(wait, default)
        source = "system_default" if default is not None else "assumption"
        assumption = content
        try:
            _snapshot(task, wait, content, source, assumption=assumption)
        except ValueError:
            _status(path, question, "expired")
            _block(task, data_dir, "assumption snapshot exceeds prompt budget: manual review required")
            return True
        if default is not None:
            answer, question = _answer_item(path, task, question, content, default=True)
        else:
            answer, question = _answer_item(path, task, question, content, prefix="assumption-")
    if answer is None or question["status"] == "expired":
        if question["status"] not in channel.TERMINAL_STATUSES:
            _status(path, question, "expired")
        _block(task, data_dir, "input expired or unavailable: no usable assumption; manual review required")
        return True

    if answer["id"].startswith("default-"):
        source = "system_default"
        assumption = answer["content"]
    elif answer["id"].startswith("assumption-"):
        source = "assumption"
        assumption = answer["content"]
    else:
        source = "user"
    try:
        task["input_context"] = _snapshot(task, wait, answer["content"], source, assumption=assumption)
    except ValueError:
        _status(path, question, "expired")
        _status(path, answer, "expired")
        _block(task, data_dir, "input snapshot exceeds prompt budget: manual review required")
        return True
    # Persist the exact retry context before consuming the records. If interrupted,
    # the waiting task and deterministic answer ID are enough to finish requeueing.
    write_task_file(Path(task["_path"]), {k: v for k, v in task.items() if not k.startswith("_")})
    if question["status"] == "open":
        question = _status(path, question, "answered")
    _status(path, question, "consumed")
    _status(path, answer, "consumed")
    task.pop("input_wait")
    requeue_task_locked(task, data_dir, input_resume=True)
    return True


def coordinate(data_dir: Path, plan_id: str | None = None, *, answer_id: str | None = None,
               content: str = "", autostart: bool = False) -> tuple[bool, dict[str, Any] | None]:
    """Reconcile waiting tasks under the queue lock, optionally accepting one answer."""
    from tb.pipeline import load_pipeline, on_task_settled

    if answer_id is not None and not 0 < len(content) <= MAX_ANSWER:
        raise ValueError(f"回答必须包含 1–{MAX_ANSWER} 个字符")
    remaining = False
    accepted = None
    error = None
    changed = []
    found = False
    with FileLock(data_dir):
        for task in iter_tasks(data_dir, status="needs_input"):
            # Workspace negotiation has its own parent-decision coordinator and
            # no supplement question record.
            if task.get("workspace_wait"):
                continue
            pipeline_id = str(task.get("pipeline_id") or "")
            if not pipeline_id or (plan_id is not None and pipeline_id != plan_id):
                continue
            wait = task.get("input_wait")
            if not isinstance(wait, dict):
                continue
            # _move_task publishes the destination before removing the old
            # file. Heal a crash between those operations before any claim.
            paths = {state: task_path(task["id"], state, data_dir)
                     for state in ("pending", "running", "input_blocked", "canceled")}
            paths["running"].unlink(missing_ok=True)
            if any(paths[state].exists() for state in ("pending", "input_blocked", "canceled")):
                Path(task["_path"]).unlink(missing_ok=True)
                changed.append(task["id"])
                continue
            path = _path(data_dir, pipeline_id)
            with channel._exclusive_lock(path.parent):
                records = _records(path, pipeline_id)
                question = _question(path, task, records)
                answer = (records.get("answer-" + question["id"])
                          or records.get("default-" + question["id"])
                          or records.get("assumption-" + question["id"]))
                if answer and (answer["kind"] != "answer" or answer["step_id"] != task["step_id"]
                               or answer["status"] not in {"answered", "consumed"}):
                    answer = None
                if not _same_contract(task, data_dir):
                    for row in (question, answer):
                        if row and row["status"] not in channel.TERMINAL_STATUSES:
                            _status(path, row, "expired")
                    _block(task, data_dir, "step contract changed: manual review required")
                    changed.append(task["id"])
                    if answer_id == question["id"]:
                        found = True
                        error = "步骤契约已变更，不能继续；请人工处理"
                    continue
                if answer_id == question["id"]:
                    found = True
                    if _now() >= datetime.fromisoformat(wait["expires_at"]):
                        error = "问题已到期，不能回答"
                    elif question["status"] in channel.TERMINAL_STATUSES:
                        error = f"问题已处于终态 {question['status']}，不能回答"
                    elif answer is not None and answer["content"] != content:
                        error = "问题已有不同的回答，不能覆盖"
                    else:
                        try:
                            _snapshot(task, wait, content, "user")
                        except ValueError as exc:
                            error = str(exc)  # invalid input leaves the question open
                        else:
                            if answer is None:
                                answer, question = _answer_item(path, task, question, content)
                            accepted = answer
                if _advance(task, path, question, answer, data_dir):
                    changed.append(task["id"])
                else:
                    remaining = True
                    try:
                        plan = load_pipeline(pipeline_id, data_dir)
                    except FileNotFoundError:
                        continue
                    if any(step.get("task_id") == task["id"] and step["status"] != "needs_input"
                           for step in plan["steps"]):
                        changed.append(task["id"])
        if answer_id is not None and not found:
            if plan_id is None:
                raise ValueError("回答必须指定计划 ID")
            row = _records(_path(data_dir, plan_id), plan_id).get(answer_id)
            error = f"问题不再等待回答（{row['status']}）" if row else f"问题不存在: {answer_id}"
    for task_id in changed:
        on_task_settled(task_id, data_dir, autostart=autostart)
    if error is not None:
        raise ValueError(error)
    return remaining, accepted


def close_locked(task: dict[str, Any], data_dir: Path) -> None:
    """Close an unconsumed question on task cancellation/deletion (queue lock held)."""
    if task["status"] != "needs_input":
        return
    if task.get("workspace_wait"):
        from tb.workspace_requests import close_locked as close_workspace_locked

        close_workspace_locked(task, data_dir)
        return
    task_path(task["id"], "running", data_dir).unlink(missing_ok=True)
    path = _path(data_dir, task["pipeline_id"])
    with channel._exclusive_lock(path.parent):
        rows = _records(path, task["pipeline_id"])
        question = _question(path, task, rows)
        for row in (question, rows.get("answer-" + question["id"]),
                    rows.get("default-" + question["id"]),
                    rows.get("assumption-" + question["id"])):
            if row and row["status"] not in channel.TERMINAL_STATUSES:
                _status(path, row, "expired")
    task.pop("input_wait", None)
