"""Step graphs handed to workers. Dependencies decide what runs next."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

from tb.attachments import attachment_context
from tb.changes import diff, snapshot
from tb.config import persisted_task_executor, task_executor
from tb.drift import drift_report
from tb.paths import DATA_DIR, TIERS, ensure_layout, pipelines_dir
from tb.store import (
    FileLock,
    TaskStateConflict,
    atomic_write_text,
    cancel_task_locked,
    create_task,
    find_task,
    iter_tasks,
    new_task_id,
    now_iso,
    read_task_file,
    write_task_file,
)
from tb.task_policy import MAX_INLINE_ARTIFACT_CHARS, validate_task_prompt
from tb.work_scope import (
    items_block,
    normalize_items,
    scaled_pipeline_title,
    scaled_title,
    validate_bounded_prompt,
)

ACCEPT_TYPES = ("text", "contains", "fields", "command")
GATE_TYPES = ("command", "files")
MAX_GATE_FILES = 12
MAX_STEP_SCOPE = 12
MAX_GATE_TIMEOUT = 1800
MAX_GOAL_CHECK_NOTE = 200
MAX_DELIVERY_ARGV = 16
MAX_DELIVERY_ARG_CHARS = 4096
DELIVERY_PHASES = ("pre_merge", "merge", "post_merge", "publish")
GATE_OUTPUT_CHARS = 2000
ACCEPT_ERROR_CHARS = 1500
FENCED_BLOCK = re.compile(r"```(?:json|JSON)?\s*\n(.*?)```", re.DOTALL)
STEP_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
MAX_OPEN_QUESTIONS = 3
MAX_SUPPLEMENT_REF_CHARS = 4096
MAX_QUESTION_ID_CHARS = 128
MAX_ASSUMPTIONS = 8
MAX_ASSUMPTION_CHARS = 200
MAX_SUMMARY_CHARS = 300
SUPPLEMENT_BODY_KEYS = frozenset({
    "payload", "text", "body", "content", "note", "answer", "question", "diagnostic", "diagnostics",
})


class _WorktreeError(RuntimeError):
    """A git operation needed by worktree isolation failed."""


def _normalize_tier(tier: str | None, queue: str | None) -> str | None:
    """Normalize the legacy ``queue`` input alias to a model ``tier``."""
    if tier is not None and queue is not None and tier != queue:
        raise ValueError(f"tier={tier!r} 与 queue={queue!r} 别名不一致")
    chosen = tier if tier is not None else queue
    if chosen is None:
        return None
    if chosen not in TIERS:
        raise ValueError("tier 必须是 high、mid 或 low")
    return str(chosen)


def _step_tier(step: dict[str, Any]) -> str:
    value = step.get("tier") if "tier" in step else step.get("queue")
    return str(value) if value in TIERS else "mid"


def normalize_open_questions(value: Any, *, label: str = "open_questions") -> list[Any]:
    """Validate references to questions that are still open, without payloads.

    The plan/pipeline schema stores only ``question_id`` references (optionally
    wrapped in a small object such as ``{"question_id": "q-1", "step_id": "a"}``);
    question text, answers and diagnostics belong to the supplement event log.
    A missing value means no open questions (``[]``). Unknown fields elsewhere in
    the document are ignored so old and future plans keep validating.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{label} 必须是问题引用数组")
    result: list[Any] = []
    seen: set[str] = set()
    for item in value:
        if isinstance(item, str):
            question_id = item.strip()
            ref: Any = question_id
        elif isinstance(item, dict):
            if any(key in item for key in SUPPLEMENT_BODY_KEYS):
                raise ValueError(f"{label} 只保存问题引用，不能包含正文或诊断")
            if item.get("state") not in (None, "open"):
                raise ValueError(f"{label} 只能列出 state=open 的问题")
            question_id = str(item.get("question_id") or item.get("id") or "").strip()
            ref = dict(item)
        else:
            raise ValueError(f"{label} 的每一项必须是问题 ID 或引用对象")
        if not question_id:
            raise ValueError(f"{label} 的问题 ID 不能为空")
        if len(question_id) > MAX_QUESTION_ID_CHARS:
            raise ValueError(f"{label} 的问题 ID 不能超过 {MAX_QUESTION_ID_CHARS} 字符")
        if question_id in seen:
            continue
        seen.add(question_id)
        result.append(ref)
    if len(result) > MAX_OPEN_QUESTIONS:
        raise ValueError(f"{label} 同时最多 {MAX_OPEN_QUESTIONS} 个 open 问题")
    return result


def normalize_supplements_ref(value: Any, *, label: str = "supplements_ref") -> Any:
    """Validate an opaque reference to the per-plan supplement event log.

    The reference is a non-empty string or a small JSON object; it must not carry
    note/answer 正文. Missing or empty means the plan has no supplement channel
    (``None``), which is how old plans remain valid. If ``schema_version`` or
    ``base_revision`` is present it must match the initial log version (1) and a
    non-negative revision (0 is the migration baseline).
    """
    ref: Any
    if value is None:
        return None
    if isinstance(value, str):
        ref = value.strip()
        if not ref:
            return None
        if len(ref) > MAX_SUPPLEMENT_REF_CHARS:
            raise ValueError(f"{label} 不能超过 {MAX_SUPPLEMENT_REF_CHARS} 字符")
        return ref
    if isinstance(value, dict):
        ref = dict(value)
        if not ref:
            return None
        if any(key in ref for key in SUPPLEMENT_BODY_KEYS):
            raise ValueError(f"{label} 只保存事件日志引用，不能包含正文或诊断")
        version = ref.get("schema_version")
        if version is not None and (isinstance(version, bool) or version != 1):
            raise ValueError(f"{label}.schema_version 目前只支持 1")
        base_revision = ref.get("base_revision")
        if (
            base_revision is not None
            and (isinstance(base_revision, bool) or not isinstance(base_revision, int) or base_revision < 0)
        ):
            raise ValueError(f"{label}.base_revision 必须是非负整数")
        return ref
    raise ValueError(f"{label} 必须是字符串或对象")


def normalize_assumptions(value: Any, *, label: str = "assumptions") -> list[str]:
    """Validate the planner's explicit assumptions.

    Assumptions are optional at the document level and default to ``[]`` so old
    proposals and pipeline files keep validating.  They are plan metadata only:
    step fields and their semantics are unchanged.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{label} 必须是文本数组")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{label} 的每一项必须是文本")
        text = item.strip()
        if not text or len(text) > MAX_ASSUMPTION_CHARS:
            raise ValueError(f"{label} 的每一项必须为 1–{MAX_ASSUMPTION_CHARS} 字符")
        if text in result:
            continue
        result.append(text)
    if len(result) > MAX_ASSUMPTIONS:
        raise ValueError(f"{label} 同时最多 {MAX_ASSUMPTIONS} 条")
    return result


def normalize_supplement_summary(
    value: Any,
    assumptions: list[str],
    open_questions: list[Any],
    *,
    label: str = "supplement_summary",
) -> dict[str, Any]:
    """Validate the plan-header summary and derive its counts from the arrays.

    The planner writes a short textual summary, but counts are always recomputed
    here.  A missing summary (old plans, or an omitted optional field) gets a
    deterministic description, so the header never lies about the arrays.
    """
    assumptions_count = len(assumptions)
    questions_count = len(open_questions)
    if value is None:
        if assumptions_count or questions_count:
            parts = []
            if assumptions_count:
                parts.append(f"{assumptions_count} 条假设")
            if questions_count:
                parts.append(f"{questions_count} 个待确认问题")
            text = "，".join(parts) + "。"
        else:
            text = "无假设，无待确认问题。"
    elif isinstance(value, dict):
        raw_text = value.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise ValueError(f"{label}.text 必须是非空文本")
        text = raw_text.strip()
        if len(text) > MAX_SUMMARY_CHARS:
            raise ValueError(f"{label}.text 不能超过 {MAX_SUMMARY_CHARS} 字符")
    else:
        raise ValueError(f"{label} 必须是对象")
    return {
        "text": text,
        "assumptions": assumptions_count,
        "open_questions": questions_count,
    }


def validate_pipeline(doc: dict[str, Any], *, trusted: bool = True) -> None:
    """Check the same pipeline rules as submit, without creating tasks or files."""
    _compile(doc, trusted=trusted)


def submit_pipeline(
    doc: dict[str, Any],
    data_dir: Path = DATA_DIR,
    *,
    input_dir: str | None = None,
    pipeline_id: str | None = None,
    trusted: bool = True,
) -> dict[str, Any]:
    """Compile a direct submission; generated plans must pass trusted=False."""
    pipeline = _compile(doc, pipeline_id=pipeline_id, trusted=trusted)
    if input_dir:
        pipeline["input_dir"] = input_dir
    ensure_layout(data_dir)
    with FileLock(data_dir):
        _enqueue_ready(pipeline, data_dir)
        _refresh_status(pipeline)
        _run_gate(pipeline, data_dir)
        _save(pipeline, data_dir)
    _autostart(pipeline, data_dir)
    return pipeline


def list_pipelines(data_dir: Path = DATA_DIR) -> list[dict[str, Any]]:
    ensure_layout(data_dir)
    items = []
    for path in sorted(pipelines_dir(data_dir).glob("*.json")):
        try:
            items.append(read_task_file(path))
        except (OSError, json.JSONDecodeError):
            continue
    items.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return items


def load_pipeline(pipeline_id: str, data_dir: Path = DATA_DIR) -> dict[str, Any]:
    path = pipelines_dir(data_dir) / f"{pipeline_id}.json"
    if not path.exists():
        raise FileNotFoundError(f"pipeline not found: {pipeline_id}")
    return read_task_file(path)


def delete_pipeline(pipeline_id: str, data_dir: Path = DATA_DIR) -> dict[str, Any]:
    """Delete a pipeline, its planning record, and every task it created."""
    if not STEP_ID.fullmatch(str(pipeline_id)):
        raise ValueError(f"非法流水线 id: {pipeline_id}")
    pipeline_id = str(pipeline_id)
    running_task_ids: list[str] = []
    with FileLock(data_dir):
        pipeline = _load_locked(pipeline_id, data_dir)
        step_task_ids = {
            str(step["task_id"])
            for step in pipeline.get("steps", [])
            if step.get("task_id")
        }
        tasks = []
        for task in iter_tasks(data_dir):
            plan = task.get("plan")
            belongs_to_plan = isinstance(plan, dict) and plan.get("pipeline_id") == pipeline_id
            review = task.get("review_of")
            belongs_to_review = isinstance(review, dict) and review.get("pipeline_id") == pipeline_id
            workspace_decision = task.get("workspace_decision_of")
            belongs_to_workspace_decision = (
                isinstance(workspace_decision, dict)
                and workspace_decision.get("pipeline_id") == pipeline_id
            )
            if (
                task.get("pipeline_id") != pipeline_id
                and str(task.get("id")) not in step_task_ids
                and not belongs_to_plan
                and not belongs_to_review
                and not belongs_to_workspace_decision
            ):
                continue
            tasks.append(task)
            if task.get("status") == "running":
                running_task_ids.append(str(task["id"]))
        # Removing the records while holding the queue lock fences off late
        # settlements. Workers treat a missing task as an acknowledged deletion.
        from tb.step_input import close_locked

        for task in tasks:
            close_locked(task, data_dir)
            Path(task["_path"]).unlink(missing_ok=True)
        (pipelines_dir(data_dir) / f"{pipeline_id}.json").unlink()

    # Never wait on process shutdown while holding the global queue lock.
    from tb.dsh import cancel_execution

    for task_id in running_task_ids:
        cancel_execution(task_id, data_dir)
    return {"id": pipeline_id, "deleted_tasks": len(tasks)}


def record_goal_check(
    pipeline_id: str,
    note: str,
    data_dir: Path = DATA_DIR,
) -> dict[str, Any]:
    """Store one explicit goal-check acknowledgement on a Pipeline.

    This is intentionally a side record: it only replaces ``goal_check`` and
    never changes step status, enqueues ready steps, or releases downstream work.
    A repeated acknowledgement overwrites the previous record.
    """
    if not isinstance(pipeline_id, str) or not STEP_ID.fullmatch(pipeline_id):
        raise ValueError(f"非法流水线 id: {pipeline_id!r}")
    if not isinstance(note, str):
        raise ValueError("note 必须是字符串")
    note = note.strip()
    if len(note) > MAX_GOAL_CHECK_NOTE:
        raise ValueError(f"note 不能超过 {MAX_GOAL_CHECK_NOTE} 字")
    with FileLock(data_dir):
        pipeline = _load_locked(pipeline_id, data_dir)
        report = drift_report(pipeline)
        pipeline["goal_check"] = {
            "at": now_iso(),
            "note": note,
            "signals": report["signals"],
            "status": report["status"],
        }
        _save(pipeline, data_dir)
    return pipeline


def mark_step_requeued(
    pipeline_id: str,
    step_id: str,
    tier: str | None = None,
    data_dir: Path = DATA_DIR,
    *,
    queue: str | None = None,
) -> None:
    """Point a finished step back at its pending task without touching done steps."""
    chosen_tier = _normalize_tier(tier, queue)
    if chosen_tier is None:
        raise ValueError("tier 必须是 high、mid 或 low")
    with FileLock(data_dir):
        try:
            pipeline = _load_locked(pipeline_id, data_dir)
        except FileNotFoundError:
            return
        step = _step(pipeline, step_id)
        if step is None or step.get("status") == "done":
            return
        step["tier"] = chosen_tier
        step.pop("queue", None)
        step["status"] = "queued"
        step["error"] = None
        step["artifact"] = None
        pipeline["gate"] = None
        pipeline["error"] = None
        _refresh_status(pipeline)
        pipeline["updated_at"] = now_iso()
        _save(pipeline, data_dir)
    _autostart(load_pipeline(pipeline_id, data_dir), data_dir)


def retry_pipeline(
    pipeline_id: str,
    data_dir: Path = DATA_DIR,
    *,
    tier: str | None = None,
    queue: str | None = None,
    timeout_seconds: int | float | None = None,
) -> dict[str, Any]:
    """Run the pipeline again, leaving steps that already succeeded.

    ``queue=`` remains accepted as the migration-period alias for ``tier=``;
    only ``tier`` is written back to the step and the task. An explicit
    ``timeout_seconds`` applies only to failed steps that get a new execution;
    omitting it preserves each step's existing execution budget.
    """
    chosen_tier = _normalize_tier(tier, queue)
    if timeout_seconds is not None and (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds 必须是大于 0 的有限数值")
    from tb.store import requeue_task_locked

    settle_again = []
    with FileLock(data_dir):
        pipeline = _load_locked(pipeline_id, data_dir)
        # A retry must re-run final acceptance rather than inherit a stale verdict.
        pipeline["gate"] = None
        pipeline["error"] = None
        for step in pipeline["steps"]:
            if step.get("status") == "done":
                continue
            if step.get("status") not in {"failed", "rejected", "canceled"}:
                continue
            if chosen_tier is not None:
                step["tier"] = chosen_tier
                step.pop("queue", None)
            task_id = step.get("task_id")
            task = find_task(str(task_id), data_dir) if task_id else None
            if task and task["status"] == "done" and (
                step.get("merge_pending") or _legacy_scope_rejection(step)
            ):
                step["status"] = "queued"
                settle_again.append(task["id"])
                continue
            if task is not None and task["status"] not in {"pending", "running"}:
                # Direct requeues bypass _enqueue_ready; retain the Pipeline's
                # current policy on the task consumed by the Worker.
                task["max_tool_calls"] = _tool_budget(pipeline) or None
                task["tool_budget_mode"] = _tool_budget_mode(pipeline)
                if timeout_seconds is not None:
                    # requeue_task_locked writes this same task record before
                    # releasing the queue lock, preserving both id and budget.
                    task["timeout_seconds"] = timeout_seconds
                    step["timeout_seconds"] = timeout_seconds
                updated = requeue_task_locked(
                    task,
                    data_dir,
                    tier=chosen_tier,
                    feedback=step.get("error"),
                )
                step["tier"] = updated["tier"]
                step.pop("queue", None)
                step["task_id"] = updated["id"]
                step["status"] = "queued"
            else:
                if timeout_seconds is not None:
                    # _enqueue_ready copies this to a genuinely new child task.
                    step["timeout_seconds"] = timeout_seconds
                if step.get("error"):
                    step["retry_feedback"] = {
                        "attempt": int((step.get("retry_feedback") or {}).get("attempt") or 0) + 1,
                        "previous_status": step.get("status"),
                        "reason": str(step["error"]).strip()[-1200:],
                        "recorded_at": now_iso(),
                    }
                step["status"] = "waiting"
                step["task_id"] = None
            step["error"] = None
            step["artifact"] = None
        for step in pipeline["steps"]:
            # A requeued task never goes through _enqueue_ready, so take the
            # baseline here; otherwise a retried step reports changes=None.
            if step.get("status") == "queued" and step.get("task_id") not in settle_again:
                workspace = _execution_workspace(pipeline, step)
                step["baseline"] = snapshot(workspace)
        _refresh_status(pipeline)
        if not settle_again:
            if pipeline["status"] != "done":
                _enqueue_ready(pipeline, data_dir)
                _refresh_status(pipeline)
            # Shared all-done pipelines have no next task to trigger the gate.
            _run_gate(pipeline, data_dir)
        pipeline["updated_at"] = now_iso()
        _save(pipeline, data_dir)
    for task_id in settle_again:
        on_task_settled(task_id, data_dir, autostart=False)
    _autostart(load_pipeline(pipeline_id, data_dir), data_dir)
    return load_pipeline(pipeline_id, data_dir)


def apply_step_review(
    pipeline_id: str, step_id: str, review_task_id: str, data_dir: Path = DATA_DIR
) -> dict[str, Any]:
    """Adopt a passing review for the current execution and advance the graph."""
    with FileLock(data_dir):
        pipeline = _load_locked(pipeline_id, data_dir)
        step = _step(pipeline, step_id)
        if step is None:
            raise FileNotFoundError(f"step not found: {step_id}")
        changed = _apply_step_review_locked(pipeline, step, review_task_id, data_dir)
        if changed:
            _save(pipeline, data_dir)
    _autostart(pipeline, data_dir)
    return pipeline


def _apply_step_review_locked(
    pipeline: dict[str, Any], step: dict[str, Any], review_task_id: str, data_dir: Path
) -> bool:
    pipeline_id, step_id = pipeline["id"], step["id"]
    task = find_task(str(step["task_id"]), data_dir) if step.get("task_id") else None
    attempt = task.get("attempt_id") if task else None
    adoption = step.get("review_adoption") or {}
    if (
        step["status"] == "done" and attempt
        and adoption.get("review_task_id") == review_task_id
        and adoption.get("attempt_id") == attempt
    ):
        return False
    if step["status"] != "rejected" or not attempt or task["status"] != "done":
        raise TaskStateConflict("只有本次执行已完成且验收未通过的步骤可以采纳复核")

    reviews = [
        review for review in step.get("reviews") or []
        if review.get("reviewed_task_id") == task["id"]
        and review.get("reviewed_attempt_id") == attempt
    ]
    latest = reviews[-1] if reviews else {}
    if (
        latest.get("task_id") != review_task_id
        or latest.get("status") != "done"
        or latest.get("conclusion") != "pass"
        or any(review.get("status") in {"pending", "running"} for review in reviews)
    ):
        raise TaskStateConflict("只能采纳本次执行最新且已通过的复核结论")
    review_task = find_task(review_task_id, data_dir)
    if not review_task or review_task["status"] != "done" or review_task.get("review_of") != {
        "pipeline_id": pipeline_id, "step_id": step_id, "task_id": task["id"], "attempt_id": attempt,
    }:
        raise TaskStateConflict("复核任务与当前步骤的执行记录不匹配")

    files, missing = _deliverable_files(
        task.get("workspace") or step.get("workspace"), list(step.get("deliverables") or [])
    )
    if missing:
        raise TaskStateConflict("缺少交付物: " + ", ".join(missing))
    worktree_view = _execution_worktree(pipeline, step)
    if worktree_view:
        error = _integrate_step(step, task, files, worktree_view, pipeline)
        if error:
            _save(pipeline, data_dir)
            raise TaskStateConflict(error)
    step["review_adoption"] = {
        "review_task_id": review_task_id,
        "task_id": task["id"],
        "attempt_id": attempt,
        "original_error": step.get("error"),
        "adopted_at": now_iso(),
    }
    step["status"] = "done"
    step["error"] = None
    if step.get("allow_failure"):
        pipeline["gate"] = None
        pipeline["error"] = None
    step["artifact"] = _artifact_reference(step.get("artifact"), data_dir, pipeline_id, step_id)
    step["files"] = files or None
    if not any(_is_blocking_failure(item) for item in pipeline["steps"]):
        _enqueue_ready(pipeline, data_dir)
    _refresh_status(pipeline)
    _run_gate(pipeline, data_dir)
    pipeline["updated_at"] = now_iso()
    return True


def reconcile_state(data_dir: Path = DATA_DIR, *, autostart: bool = True) -> list[str]:
    """Idempotently settle any finished tasks whose plan, step, or review lagged behind."""
    from tb.brain import settle_plan
    from tb.review import settle_review
    from tb.store import iter_tasks
    from tb.workspace_requests import coordinate as coordinate_workspace_requests
    from tb.workspace_requests import settle_workspace_decision

    coordinate_workspace_requests(data_dir, autostart=autostart)
    settled: list[str] = []
    terminal = {"done", "failed", "canceled"}
    by_id: dict[str, dict[str, Any]] = {}
    for status in terminal:
        for task in iter_tasks(data_dir, status=status):
            task_id = str(task.get("id") or "")
            if task_id:
                by_id[task_id] = task

    for task_id, task in list(by_id.items()):
        if isinstance(task.get("workspace_decision_of"), dict):
            if settle_workspace_decision(task, data_dir, autostart=autostart):
                settled.append(task_id)
            continue
        plan = task.get("plan")
        if isinstance(plan, dict) and plan.get("status") == "planning":
            settle_plan(task_id, data_dir)
            settled.append(task_id)

    for pipeline in list_pipelines(data_dir):
        for step in pipeline.get("steps") or []:
            step_task_id = str(step.get("task_id") or "")
            if (
                step_task_id
                and step.get("status") in {"queued", "running", "needs_input"}
                and step_task_id in by_id
            ):
                on_task_settled(step_task_id, data_dir, autostart=autostart)
                settled.append(step_task_id)
            for review in step.get("reviews") or []:
                rev_id = str(review.get("task_id") or "")
                if rev_id and review.get("status") in {"pending", "running"} and rev_id in by_id:
                    if settle_review(rev_id, data_dir, autostart=autostart):
                        settled.append(rev_id)
            reviews = step.get("reviews") or []
            latest = reviews[-1] if reviews else {}
            if (
                step.get("status") == "rejected" and latest.get("status") == "done"
                and latest.get("conclusion") == "pass" and not latest.get("adoption_error")
                and latest.get("task_id") in by_id
            ):
                if settle_review(latest["task_id"], data_dir, autostart=autostart):
                    settled.append(latest["task_id"])
        if pipeline["status"] == "blocked" and any(is_allowed_step_failure(step) for step in pipeline["steps"]):
            reconcile_allowed_failures(pipeline["id"], data_dir, autostart=autostart)
    return settled


def reconcile_allowed_failures(pipeline_id: str, data_dir: Path = DATA_DIR, *, autostart: bool = True) -> None:
    """Recover a pipeline marked blocked by a Worker still using the old step policy."""
    with FileLock(data_dir):
        pipeline = load_pipeline(pipeline_id, data_dir)
        steps = pipeline["steps"]
        gate = pipeline.get("gate") or {}
        if (
            pipeline["status"] != "blocked"
            or gate.get("status") == "failed"
            or not any(is_allowed_step_failure(step) for step in steps)
            or any(_is_blocking_failure(step) or step["status"] == "input_blocked" for step in steps)
        ):
            return
        _enqueue_ready(pipeline, data_dir)
        _refresh_status(pipeline)
        _run_gate(pipeline, data_dir)
        pipeline["updated_at"] = now_iso()
        _save(pipeline, data_dir)
    if autostart:
        _autostart(pipeline, data_dir)


def _step_is_active(step: dict[str, Any]) -> bool:
    if step.get("status") in {"queued", "running", "needs_input", "input_blocked"}:
        return True
    for review in step.get("reviews") or []:
        if review.get("status") in {"pending", "running"}:
            return True
    for item in step.get("supervision") or []:
        if item.get("status") in {"pending", "running"}:
            return True
    return False


def _pause_is_requested(pipeline: dict[str, Any]) -> bool:
    return isinstance(pipeline.get("pause"), dict)


def pause_pipeline(
    pipeline_id: str,
    data_dir: Path = DATA_DIR,
    *,
    note: str = "",
    autostart: bool = False,
) -> dict[str, Any]:
    """Stop scheduling new work and cancel not-yet-claimed step tasks.

    Running attempts are allowed to settle.  The pipeline reports ``pausing``
    until they finish, then ``paused``.  While paused, revisions can replace
    waiting work without racing a live attempt.
    """
    if len(str(note or "")) > MAX_GOAL_CHECK_NOTE:
        raise ValueError(f"暂停说明不能超过 {MAX_GOAL_CHECK_NOTE} 字")
    with FileLock(data_dir):
        pipeline = _load_locked(pipeline_id, data_dir)
        if pipeline.get("status") == "done":
            raise ValueError("流水线已完成，不能暂停")
        if _pause_is_requested(pipeline):
            return pipeline
        pipeline["pause"] = {
            "requested_at": now_iso(),
            "note": str(note or "").strip(),
        }
        cancelled = 0
        for step in pipeline["steps"]:
            if step.get("status") != "queued":
                continue
            task_id = step.get("task_id")
            task = find_task(str(task_id), data_dir) if task_id else None
            if task is not None and task.get("status") != "pending":
                # A running attempt is never rewritten; pause waits for it.
                continue
            if task is not None:
                cancel_task_locked(task, data_dir)
                cancelled += 1
            # No unclaimed attempt remains; resume will create a fresh one.
            step["status"] = "waiting"
            step["task_id"] = None
            step["error"] = None
        pipeline["pause"]["cancelled_tasks"] = cancelled
        _refresh_status(pipeline)
        pipeline["updated_at"] = now_iso()
        _save(pipeline, data_dir)
    if autostart:
        _autostart(pipeline, data_dir)
    return pipeline


def resume_pipeline(pipeline_id: str, data_dir: Path = DATA_DIR) -> dict[str, Any]:
    from tb.review import settle_review
    from tb.step_input import coordinate
    from tb.workspace_requests import coordinate as coordinate_workspace_requests

    coordinate(data_dir, pipeline_id, autostart=True)
    coordinate_workspace_requests(data_dir, autostart=False)
    with FileLock(data_dir):
        pipeline = _load_locked(pipeline_id, data_dir)
        if _pause_is_requested(pipeline):
            pause = dict(pipeline["pause"])
            pause["resumed_at"] = now_iso()
            history = list(pipeline.get("pause_history") or [])
            history.append(pause)
            pipeline["pause_history"] = history[-20:]
            pipeline.pop("pause", None)
            _enqueue_ready(pipeline, data_dir)
            _refresh_status(pipeline)
            pipeline["updated_at"] = now_iso()
            _save(pipeline, data_dir)
        recovered = False
        for step in pipeline["steps"]:
            if step.get("status") != "rejected" or not _legacy_scope_rejection(step):
                continue
            task = find_task(step["task_id"], data_dir) if step.get("task_id") else None
            if task and task["status"] == "done":
                step["status"] = "queued"
                recovered = True
        if recovered:
            _refresh_status(pipeline)
            _save(pipeline, data_dir)
    for step in pipeline["steps"]:
        if step.get("task_id") and step.get("status") in {"queued", "running", "needs_input"}:
            on_task_settled(step["task_id"], data_dir)
        for review in step.get("reviews") or []:
            if review.get("task_id") and review.get("status") in {"pending", "running"}:
                task = find_task(str(review["task_id"]), data_dir)
                if task and task.get("status") in {"done", "failed", "canceled"}:
                    settle_review(str(review["task_id"]), data_dir)
    current = load_pipeline(pipeline_id, data_dir)
    _autostart(current, data_dir)
    return current


def on_task_settled(task_id: str, data_dir: Path = DATA_DIR, *, autostart: bool = True) -> None:
    # Review settlement records the verdict and advances an accepted step itself.
    from tb.review import settle_review
    from tb.workspace_requests import settle_workspace_decision

    supervisor_task = find_task(task_id, data_dir)
    if supervisor_task and settle_workspace_decision(supervisor_task, data_dir, autostart=autostart):
        return
    if supervisor_task and _settle_supervision(supervisor_task, data_dir):
        return
    if settle_review(task_id, data_dir, autostart=autostart):
        return
    start_pipeline: str | None = None
    supervisor_tier: str | None = None
    with FileLock(data_dir):
        task = find_task(task_id, data_dir)
        if task and task.get("pipeline_id"):
            pipeline = _load_locked(str(task["pipeline_id"]), data_dir)
            step = _step(pipeline, str(task.get("step_id") or ""))
            if (step is not None and step.get("task_id") == task_id
                    and step.get("status") not in {"done", "rejected", "failed", "canceled"}):
                old_status = step["status"]
                if task.get("input_enabled"):
                    # A workspace request parks in needs_input without an
                    # input_wait; only an actual step question belongs in the
                    # open-question list.
                    input_wait = task.get("input_wait")
                    step["open_questions"] = (
                        [str(input_wait["id"])]
                        if (task["status"] == "needs_input"
                            and isinstance(input_wait, dict)
                            and input_wait.get("id")
                            and not task.get("workspace_wait"))
                        else []
                    )
                    pipeline["open_questions"] = [qid for item in pipeline["steps"]
                                                  for qid in item.get("open_questions", [])]
                if task["status"] in {"pending", "running", "needs_input", "input_blocked"}:
                    if task["status"] != "pending" or task.get("input_context"):
                        step["status"] = "queued" if task["status"] == "pending" else task["status"]
                        step["error"] = task.get("error")
                        _refresh_status(pipeline)
                        pipeline["updated_at"] = now_iso()
                        _save(pipeline, data_dir)
                    if step["status"] == "queued" and (old_status == "needs_input" or task.get("input_context")):
                        start_pipeline = str(task["pipeline_id"])
                else:
                    acceptance = task.get("acceptance")
                    if not isinstance(acceptance, dict) or acceptance.get("attempt_id") != task.get("attempt_id"):
                        acceptance = None
                    artifact = task.get("artifact") or task.get("result")
                    final_acceptance = None
                    if task["status"] == "done":
                        if acceptance is None or step.get("merge_pending") or _legacy_scope_rejection(step):
                            error = check_accept(
                                task.get("accept") or step.get("accept") or {"type": "text"},
                                str(task.get("result") or ""),
                                default_cwd=task.get("workspace"),
                            )
                        else:
                            # External submit has already run the command exactly once.
                            error = acceptance.get("error")
                        files: list[dict[str, Any]] = []
                        if not error and step.get("deliverables"):
                            files, missing = _deliverable_files(
                                task.get("workspace") or step.get("workspace"),
                                list(step["deliverables"]),
                            )
                            if missing:
                                error = "缺少交付物: " + ", ".join(missing)
                        final_acceptance = "rejected" if error else "passed"
                        if error:
                            step["status"] = "rejected"
                            step["error"] = error
                            step["artifact"] = artifact
                            step["files"] = None
                        else:
                            step["status"] = "done"
                            step["error"] = None
                            step["summary"] = _step_summary(artifact)
                            step["artifact"] = _artifact_reference(
                                artifact,
                                data_dir,
                                str(pipeline["id"]),
                                str(step["id"]),
                            )
                            step["files"] = files or None
                    elif task["status"] == "canceled":
                        step["status"] = "canceled"
                        step["error"] = "任务已取消"
                    elif acceptance is not None and acceptance.get("status") == "rejected":
                        # A standalone rejection is a failed Task; a Pipeline keeps its
                        # established rejected-step semantics and never unblocks dependents.
                        final_acceptance = "rejected"
                        step["status"] = "rejected"
                        step["error"] = acceptance.get("error") or task.get("error") or "验收未通过"
                        step["artifact"] = artifact
                    else:
                        step["status"] = "failed"
                        step["error"] = task.get("error") or "任务失败"
                    used, budget_error = _budget_error(pipeline, task)
                    if used is not None:
                        step["tool_calls"] = used
                    if budget_error:
                        step["tool_budget_diagnostic"] = budget_error
                    else:
                        step.pop("tool_budget_diagnostic", None)
                    # The tool budget is a live guard, not a second acceptance
                    # rule: only an explicitly hard step that failed to execute
                    # is explained by the overrun. A result that passed 验收 keeps
                    # its verdict, and a rejected result keeps the acceptance
                    # feedback the retry needs. Warn mode records the diagnostic
                    # without replacing either outcome.
                    if (
                        budget_error
                        and step["status"] == "failed"
                        and _tool_budget_mode(pipeline) == "hard"
                    ):
                        step["error"] = budget_error
                    pipeline["digest"] = _digest(pipeline)
                    if step["status"] in {"done", "rejected"} and isinstance(step.get("baseline"), dict):
                        _record_changes(
                            step,
                            task.get("workspace") or step.get("workspace"),
                        )
                    worktree_view = _execution_worktree(pipeline, step)
                    if step["status"] in {"done", "rejected"} and worktree_view:
                        _record_worktree_paths(step, worktree_view)
                    if step["status"] in {"done", "rejected"}:
                        _record_scope(step)
                    if step["status"] == "done" and worktree_view:
                        error = _integrate_step(step, task, files, worktree_view, pipeline)
                        if error:
                            step["status"] = "rejected"
                            step["error"] = error
                    if task.get("_path"):
                        # Persist the acceptance verdict next to the task record
                        # as soon as the pipeline makes it authoritative. The
                        # metric block never contains context or result text.
                        try:
                            from tb.context_metrics import attach_context_metrics
                            from tb.store import write_task_file

                            attach_context_metrics(task, final_acceptance=final_acceptance)
                            write_task_file(Path(task["_path"]), task)
                        except (OSError, TypeError, ValueError):
                            pass
                    _refresh_status(pipeline)
                    if not any(_is_blocking_failure(item) for item in pipeline["steps"]):
                        _enqueue_ready(pipeline, data_dir)
                        _refresh_status(pipeline)
                    _run_gate(pipeline, data_dir)
                    spawned = None
                    if step["status"] == "done" and not _pause_is_requested(pipeline):
                        spawned = _spawn_supervisor(pipeline, step, task, data_dir)
                    pipeline["updated_at"] = now_iso()
                    _save(pipeline, data_dir)
                    start_pipeline = str(task["pipeline_id"])
                    if spawned is not None:
                        supervisor_tier = _step_tier(spawned)
    if autostart and supervisor_tier:
        from tb.worker import maybe_autostart

        try:
            maybe_autostart(supervisor_tier, data_dir)
        except (OSError, ValueError):
            pass
    elif start_pipeline and autostart:
        _autostart(load_pipeline(start_pipeline, data_dir), data_dir)
    # Planning tasks have no pipeline id. Settle them after the lock is released
    # so a valid plan can enter the existing pipeline scheduler.
    from tb.brain import settle_plan

    settle_plan(task_id, data_dir)


def _command_env() -> dict[str, str]:
    """Avoid leaving __pycache__ bytecode inside a workspace during acceptance."""
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _tail_detail(stdout: str | None, stderr: str | None, limit: int = ACCEPT_ERROR_CHARS) -> str:
    parts = [text.strip() for text in (stdout, stderr) if text and text.strip()]
    detail = "\n".join(parts)
    if len(detail) > limit:
        return "…\n" + detail[-limit:]
    return detail


def preview_step_acceptance(task: dict[str, Any], result: str, data_dir: Path = DATA_DIR) -> str | None:
    """Check a pipeline step's accept, deliverables, and scope without mutating state.

    Used by the Worker before final settlement so it can attempt a targeted
    fix-on-reject retry with the exact error instead of immediately blocking.
    """
    pipeline_id = task.get("pipeline_id")
    step_id = task.get("step_id")
    if not pipeline_id or not step_id:
        return None
    try:
        pipeline = load_pipeline(str(pipeline_id), data_dir)
    except FileNotFoundError:
        return None
    step = _step(pipeline, str(step_id))
    if step is None:
        return None
    workspace = task.get("workspace") or step.get("workspace")
    error = check_accept(
        task.get("accept") or step.get("accept") or {"type": "text"},
        result,
        default_cwd=workspace,
    )
    if error:
        return error
    if step.get("deliverables"):
        _files, missing = _deliverable_files(workspace, list(step["deliverables"]))
        if missing:
            return "缺少交付物: " + ", ".join(missing)
    worktree_view = _execution_worktree(pipeline, step)
    if worktree_view:
        try:
            return _worktree_scope_error(step, worktree_view)
        except _WorktreeError as exc:
            return f"无法检查 worktree: {exc}"
    return None


def check_accept(
    accept: dict[str, Any],
    result: str,
    *,
    default_cwd: str | Path | None = None,
) -> str | None:
    kind = str(accept.get("type") or "text")
    if kind == "text":
        return None if result.strip() else "结果为空"
    if kind == "contains":
        missing = [str(item) for item in accept.get("values") or [] if str(item) not in result]
        return None if not missing else "结果缺少: " + ", ".join(missing)
    if kind == "fields":
        expected = [str(field) for field in accept.get("fields") or []]
        data = _extract_json(result, fields=expected)
        if not isinstance(data, dict):
            return "结果不是 JSON 对象"
        missing = [
            field
            for field in expected
            if field not in data or data[field] in ("", None, [], {})
        ]
        return None if not missing else "缺少字段: " + ", ".join(missing)
    if kind == "command":
        argv = accept.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(item, str) for item in argv):
            return "command 验收需要 argv 字符串数组"
        cwd = accept.get("cwd") or default_cwd
        try:
            timeout = float(accept.get("timeout_seconds") or 120)
        except (TypeError, ValueError):
            return "command 验收 timeout_seconds 必须是数字"
        if timeout <= 0:
            return "command 验收 timeout_seconds 必须大于 0"
        try:
            proc = subprocess.run(
                argv,
                cwd=str(cwd) if cwd else None,
                env=_command_env(),
                input=result,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return f"验收命令超过 {timeout:g} 秒"
        except OSError as exc:
            return f"验收命令无法启动: {exc}"
        if proc.returncode == 0:
            return None
        detail = _tail_detail(proc.stdout, proc.stderr)
        return f"验收命令退出码 {proc.returncode}" + (f": {detail}" if detail else "")
    return f"未知验收类型: {kind}"


def _gate_record(status: str, output: Any) -> dict[str, Any]:
    text = str(output or "")
    if len(text) > GATE_OUTPUT_CHARS:
        text = text[-GATE_OUTPUT_CHARS:]
    return {"status": status, "at": now_iso(), "output": text}


def _exception_output(exc: BaseException) -> str:
    parts = []
    for stream in (getattr(exc, "stdout", None), getattr(exc, "stderr", None)):
        if not stream:
            continue
        if isinstance(stream, bytes):
            stream = stream.decode("utf-8", errors="replace")
        parts.append(str(stream))
    return "".join(parts)


def _last_output_line(output: str) -> str:
    lines = [line.strip() for line in str(output or "").splitlines() if line.strip()]
    return lines[-1] if lines else "未知错误"


def _run_gate(pipeline: dict[str, Any], data_dir: Path) -> None:
    """Merge finished worktrees, verify them, then run the pipeline acceptance."""
    if pipeline.get("gate") is not None:
        return
    steps = pipeline.get("steps") or []
    if not steps or not all(_step_satisfies_dependency(step) for step in steps):
        return
    delivery = pipeline.get("delivery")
    if isinstance(delivery, dict):
        _run_delivery_gate(pipeline, data_dir, delivery)
        return
    # Legacy pipelines keep their original merge -> accept -> single gate shape.
    error = _finalize_worktrees(pipeline, data_dir)
    if error:
        pipeline["gate"] = _gate_record("failed", error + "\n请人工处理后再重试。")
        pipeline["status"] = "blocked"
        pipeline["error"] = error
        return
    accept = pipeline.get("accept")
    if not isinstance(accept, dict):
        return
    gate = _execute_gate(accept, pipeline)
    pipeline["gate"] = gate
    if gate["status"] == "failed":
        pipeline["status"] = "blocked"
        pipeline["error"] = "收尾验收失败: " + _last_output_line(gate["output"])


def _execute_accept(
    accept: dict[str, Any],
    pipeline: dict[str, Any],
    *,
    workspace: str | Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Execute the existing gate contract and retain process metadata for delivery."""
    cwd = workspace if workspace is not None else pipeline.get("workspace")
    if accept.get("type") == "command":
        argv = accept.get("argv")
        timeout = accept.get("timeout_seconds", 300)
        env = _command_env()
        if extra_env:
            env.update(extra_env)
        try:
            proc = subprocess.run(
                argv,
                cwd=str(cwd) if cwd else None,
                env=env,
                timeout=timeout,
                capture_output=True,
                text=True,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            output = _exception_output(exc)
            detail = f"验收命令超过 {timeout:g} 秒"
            if output and not output.endswith("\n"):
                output += "\n"
            return {
                "status": "failed", "output": output + detail,
                "exit_code": None, "error_kind": "timeout",
            }
        except OSError as exc:
            return {
                "status": "failed", "output": f"验收命令无法启动: {exc}",
                "exit_code": None, "error_kind": "start",
            }
        output = proc.stdout or ""
        if proc.stderr:
            if output and not output.endswith("\n"):
                output += "\n"
            output += proc.stderr
        if proc.returncode != 0 and not output.strip():
            output = f"退出码 {proc.returncode}"
        return {
            "status": "passed" if proc.returncode == 0 else "failed",
            "output": output,
            "exit_code": proc.returncode,
            "error_kind": None if proc.returncode == 0 else "exit",
        }

    base = Path(str(cwd or "")).expanduser()
    paths = [str(path) for path in accept.get("paths") or []]
    missing = [path for path in paths if not (base / path).exists()]
    if missing:
        return {
            "status": "failed", "output": "缺少文件: " + ", ".join(missing),
            "exit_code": None, "error_kind": "files",
        }
    return {
        "status": "passed", "output": "验收文件齐全: " + ", ".join(paths),
        "exit_code": None, "error_kind": None,
    }


def _execute_gate(accept: dict[str, Any], pipeline: dict[str, Any]) -> dict[str, Any]:
    result = _execute_accept(accept, pipeline)
    return _gate_record(result["status"], result["output"])


def _delivery_summary(output: Any, fallback: str = "") -> str:
    lines = [line.strip() for line in str(output or "").splitlines() if line.strip()]
    return " | ".join(lines[-3:])[-SUMMARY_CHARS:] if lines else fallback


def _delivery_head(pipeline: dict[str, Any]) -> str:
    result = _git(pipeline["workspace"], "rev-parse", "HEAD")
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return "workspace:" + str(Path(pipeline["workspace"]).resolve())


def _delivery_candidate(pipeline: dict[str, Any]) -> str:
    steps = [
        {
            "step": str(step["id"]),
            "commit": str(step.get("commit") or ""),
            "task": str(step.get("task_id") or ""),
        }
        for step in _topological_steps(list(pipeline.get("steps") or []))
        if step.get("status") == "done"
    ]
    payload: dict[str, Any] = {
        "isolation": str(pipeline.get("isolation") or "shared"),
        "steps": steps,
    }
    if not any(item["commit"] for item in steps):
        payload["head"] = _delivery_head(pipeline)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "candidate:" + hashlib.sha256(encoded).hexdigest()


def _delivery_post_target(pipeline: dict[str, Any], candidate: str) -> str:
    head = _delivery_head(pipeline)
    if pipeline.get("isolation") == "shared":
        # Shared writes need not move HEAD; include the attempt fingerprint so a
        # revised candidate cannot reuse an older regression or publish receipt.
        return head + "+" + candidate
    return head


def _delivery_key(pipeline: dict[str, Any], target: str) -> str:
    digest = hashlib.sha256(
        (str(pipeline["id"]) + "\0" + target).encode("utf-8")
    ).hexdigest()[:16]
    return f"tb-delivery-{pipeline['id']}-{digest}"


def _delivery_state(pipeline: dict[str, Any]) -> dict[str, Any]:
    receipt = pipeline.get("delivery_receipt")
    if not isinstance(receipt, dict) or not isinstance(receipt.get("phases"), dict):
        receipt = {
            "status": "pending",
            "idempotency_key": None,
            "phases": {
                phase: {
                    "status": "pending", "exit_code": None, "summary": "",
                    "attempts": 0, "skips": 0,
                }
                for phase in DELIVERY_PHASES
            },
        }
        pipeline["delivery_receipt"] = receipt
    return receipt


def _save_delivery(pipeline: dict[str, Any], data_dir: Path, status: str) -> None:
    receipt = _delivery_state(pipeline)
    receipt["status"] = status
    receipt["updated_at"] = now_iso()
    pipeline["updated_at"] = receipt["updated_at"]
    _save(pipeline, data_dir)


def _delivery_skip(
    pipeline: dict[str, Any], data_dir: Path, phase: str, target: str,
    *, candidate: str | None = None, idempotency_key: str | None = None,
) -> bool:
    previous = _delivery_state(pipeline)["phases"].get(phase) or {}
    if (
        previous.get("status") != "passed"
        or previous.get("target") != target
        or (candidate is not None and previous.get("candidate") != candidate)
        or (idempotency_key is not None and previous.get("idempotency_key") != idempotency_key)
    ):
        return False
    record = dict(previous)
    record["skips"] = int(previous.get("skips") or 0) + 1
    record["skipped"] = True
    record["skip_summary"] = "同目标已通过，本次重试跳过"
    record["last_skipped_at"] = now_iso()
    _delivery_state(pipeline)["phases"][phase] = record
    _save_delivery(pipeline, data_dir, "running")
    return True


def _delivery_begin(
    pipeline: dict[str, Any], data_dir: Path, phase: str, target: str,
    *, candidate: str | None = None, idempotency_key: str | None = None,
) -> dict[str, Any]:
    previous = _delivery_state(pipeline)["phases"].get(phase) or {}
    record: dict[str, Any] = {
        "status": "running",
        "exit_code": None,
        "summary": "",
        "target": target,
        "attempts": int(previous.get("attempts") or 0) + 1,
        "skips": int(previous.get("skips") or 0),
        "started_at": now_iso(),
    }
    if candidate is not None:
        record["candidate"] = candidate
    if idempotency_key is not None:
        record["idempotency_key"] = idempotency_key
    if previous.get("status") in {"running", "needs_check"}:
        record["previous_status"] = previous.get("status")
    _delivery_state(pipeline)["phases"][phase] = record
    _save_delivery(pipeline, data_dir, "running")
    return record


def _delivery_finish(
    pipeline: dict[str, Any], data_dir: Path, phase: str, record: dict[str, Any],
    status: str, result: dict[str, Any], *, target: str | None = None,
    summary: str | None = None,
) -> dict[str, Any]:
    output = str(result.get("output") or "")
    if len(output) > GATE_OUTPUT_CHARS:
        output = output[-GATE_OUTPUT_CHARS:]
    record.update({
        "status": status,
        "exit_code": result.get("exit_code"),
        "summary": summary if summary is not None else _delivery_summary(
            output, "命令通过" if status == "passed" else "命令失败"
        ),
        "output": output,
        "finished_at": now_iso(),
    })
    if target is not None:
        record["target"] = target
    for key in ("error_kind", "accept"):
        if result.get(key) is not None:
            record[key] = result[key]
    _delivery_state(pipeline)["phases"][phase] = record
    _save_delivery(pipeline, data_dir, "running" if status == "passed" else status)
    return record


def _delivery_fail(
    pipeline: dict[str, Any], data_dir: Path, label: str, record: dict[str, Any]
) -> None:
    uncertain = record.get("status") == "needs_check"
    summary = str(record.get("summary") or "未知错误")
    error = f"Host 交付{label}{'待核对' if uncertain else '失败'}: {summary}"
    note = "请人工核对后重试；回写继续使用原幂等键。" if uncertain else "请人工处理后再重试。"
    pipeline["gate"] = _gate_record("failed", error + "\n" + note)
    pipeline["status"] = "blocked"
    pipeline["error"] = error
    _save_delivery(pipeline, data_dir, "needs_check" if uncertain else "failed")


def _delivery_pre_workspace(pipeline: dict[str, Any]) -> str:
    if pipeline.get("isolation") == "shared_worktree" and isinstance(pipeline.get("worktree"), dict):
        return str(pipeline["worktree"]["path"])
    candidates = [
        step["worktree"]["path"]
        for step in pipeline.get("steps") or []
        if step.get("status") == "done" and isinstance(step.get("worktree"), dict)
    ]
    # A single isolated branch is already a complete candidate. Multiple branches
    # have no merged checkout yet, so pre-merge checks run as target preflight.
    return str(candidates[0]) if len(candidates) == 1 else str(pipeline["workspace"])


def _delivery_env(pipeline: dict[str, Any], phase: str, target: str) -> dict[str, str]:
    return {
        "TB_PIPELINE_ID": str(pipeline["id"]),
        "TB_DELIVERY_PHASE": phase,
        "TB_DELIVERY_TARGET": target,
    }


def _delivery_accept_receipt(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": result["status"],
        "exit_code": result.get("exit_code"),
        "summary": _delivery_summary(result.get("output"), "验收完成"),
    }


def _run_delivery_gate(
    pipeline: dict[str, Any], data_dir: Path, delivery: dict[str, Any]
) -> None:
    """Run retryable Host delivery, persisting each transition before continuing."""
    _delivery_state(pipeline)
    pipeline["status"] = "running"
    pipeline["error"] = None
    candidate = _delivery_candidate(pipeline)

    if not _delivery_skip(pipeline, data_dir, "pre_merge", candidate, candidate=candidate):
        target = candidate
        record = _delivery_begin(
            pipeline, data_dir, "pre_merge", target, candidate=candidate
        )
        result = _execute_accept(
            delivery["pre_merge"], pipeline,
            workspace=_delivery_pre_workspace(pipeline),
            extra_env=_delivery_env(pipeline, "pre_merge", target),
        )
        record = _delivery_finish(pipeline, data_dir, "pre_merge", record, result["status"], result)
        if record["status"] != "passed":
            _delivery_fail(pipeline, data_dir, "合并前校验", record)
            return

    head = _delivery_head(pipeline)
    if not _delivery_skip(pipeline, data_dir, "merge", head, candidate=candidate):
        record = _delivery_begin(pipeline, data_dir, "merge", head, candidate=candidate)
        error = _finalize_worktrees(pipeline, data_dir)
        head = _delivery_head(pipeline)
        if error:
            result = {"output": error, "exit_code": 1, "error_kind": "merge"}
            record = _delivery_finish(
                pipeline, data_dir, "merge", record, "failed", result,
                target=head, summary=_delivery_summary(error, "内置 Git 合并失败"),
            )
            _delivery_fail(pipeline, data_dir, "内置 Git 合并", record)
            return
        merged_count = len((pipeline.get("merge") or {}).get("merged") or [])
        record = _delivery_finish(
            pipeline, data_dir, "merge", record, "passed",
            {"output": "", "exit_code": 0}, target=head,
            summary=f"内置 Git 合并通过（{merged_count} 项，HEAD {head[:12]}）",
        )

    head = _delivery_post_target(pipeline, candidate)
    if not _delivery_skip(pipeline, data_dir, "post_merge", head, candidate=candidate):
        record = _delivery_begin(pipeline, data_dir, "post_merge", head, candidate=candidate)
        accept_receipt = None
        accept = pipeline.get("accept")
        if isinstance(accept, dict):
            accepted = _execute_accept(accept, pipeline)
            accept_receipt = _delivery_accept_receipt(accepted)
            if accepted["status"] != "passed":
                accepted["accept"] = accept_receipt
                record = _delivery_finish(
                    pipeline, data_dir, "post_merge", record, "failed", accepted,
                    summary="现有 accept 失败: " + accept_receipt["summary"],
                )
                _delivery_fail(pipeline, data_dir, "合并后回归", record)
                return
        result = _execute_accept(
            delivery["post_merge"], pipeline,
            extra_env=_delivery_env(pipeline, "post_merge", head),
        )
        if accept_receipt is not None:
            result["accept"] = accept_receipt
        record = _delivery_finish(
            pipeline, data_dir, "post_merge", record, result["status"], result
        )
        if record["status"] != "passed":
            _delivery_fail(pipeline, data_dir, "合并后回归", record)
            return

    publish = delivery.get("publish")
    if isinstance(publish, dict):
        head = _delivery_head(pipeline)
        key = _delivery_key(pipeline, head)
        _delivery_state(pipeline)["idempotency_key"] = key
        if not _delivery_skip(
            pipeline, data_dir, "publish", head, idempotency_key=key
        ):
            record = _delivery_begin(
                pipeline, data_dir, "publish", head, idempotency_key=key
            )
            env = _delivery_env(pipeline, "publish", head)
            env["TB_DELIVERY_IDEMPOTENCY_KEY"] = key
            result = _execute_accept(publish, pipeline, extra_env=env)
            status = result["status"]
            if status != "passed" and result.get("error_kind") in {"timeout", "exit"}:
                # A publisher may have committed before a timeout or nonzero exit.
                status = "needs_check"
            if status == "needs_check":
                result["output"] = str(result.get("output") or "") + "\n回写结果待核对"
            record = _delivery_finish(
                pipeline, data_dir, "publish", record, status, result,
                summary=_delivery_summary(
                    result.get("output"), "回写成功" if status == "passed" else "回写待核对"
                ),
            )
            if record["status"] != "passed":
                _delivery_fail(pipeline, data_dir, "回写", record)
                return
    else:
        record = _delivery_state(pipeline)["phases"]["publish"]
        record.update({
            "status": "skipped", "summary": "未配置回写", "target": _delivery_head(pipeline),
            "finished_at": now_iso(),
        })
        _save_delivery(pipeline, data_dir, "running")

    phases = _delivery_state(pipeline)["phases"]
    output = "Host 交付完成: " + "; ".join(
        f"{phase}={phases[phase]['status']}" for phase in DELIVERY_PHASES
    )
    pipeline["gate"] = _gate_record("passed", output)
    pipeline["status"] = "done"
    pipeline["error"] = None
    _save_delivery(pipeline, data_dir, "passed")


def _extract_json(result: str, *, fields: list[str] | None = None) -> Any:
    """Extract a JSON object from a response, tolerating prose and code fences."""
    text = result.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    candidates: list[dict[str, Any]] = []
    for match in FENCED_BLOCK.finditer(text):
        snippet = match.group(1).strip()
        try:
            parsed = json.loads(snippet)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            candidates.append(parsed)

    if not candidates:
        decoder = json.JSONDecoder()
        index = 0
        while True:
            start = text.find("{", index)
            if start < 0:
                break
            try:
                parsed, end = decoder.raw_decode(text, start)
            except json.JSONDecodeError:
                index = start + 1
                continue
            if isinstance(parsed, dict):
                candidates.append(parsed)
                index = end
            else:
                index = start + 1

    if not candidates:
        return None
    if fields:
        # Prefer the candidate covering the most expected non-empty fields;
        # break ties by choosing the latest JSON object in the response.
        best_index = 0
        best_score = -1
        for idx, item in enumerate(candidates):
            score = sum(
                1
                for field in fields
                if field in item and item[field] not in ("", None, [], {})
            )
            if score >= best_score:
                best_score = score
                best_index = idx
        return candidates[best_index]
    return candidates[-1]


def format_pipeline(pipeline: dict[str, Any], data_dir: Path = DATA_DIR) -> str:
    lines = [f"{pipeline['id']}  {pipeline['title']}  {pipeline['status']}"]
    goal = str(pipeline.get("goal") or "").strip()
    if goal and goal != pipeline.get("title"):
        lines.append(f"  目标: {goal}")
    budget = _tool_budget(pipeline)
    if budget:
        lines.append(f"  每步工具调用预算: {budget}（0 表示不限）")
    summary = pipeline.get("supplement_summary")
    if isinstance(summary, dict) and summary.get("text"):
        lines.append(f"  补充信息: {summary['text']}")
    lines.append(f"  {'STEP':<24} {'STATUS':<10} {'TIER':<5} TASK")
    for step in pipeline["steps"]:
        status = _live_status(step, data_dir)
        tier = _step_tier(step)
        task = step.get("task_id") or "-"
        needs = ""
        if step.get("needs") and status == "waiting":
            needs = "  needs " + ", ".join(step["needs"])
        lines.append(f"  {step['id']:<24} {status:<10} {tier:<5} {task}{needs}")
        details = []
        if step.get("title") and step["title"] != step["id"]:
            details.append(f"标题: {step['title']}")
        if step.get("items"):
            details.append(f"规模: {len(step['items'])} 项")
        if details:
            lines.append("    " + " | ".join(details))
        if is_allowed_step_failure(step):
            lines.append("    失败不阻塞流水线")
        if step.get("tool_calls") is not None and budget:
            used = int(step["tool_calls"])
            over = ""
            if used > budget:
                over = (
                    "（超预算，已截停）"
                    if _tool_budget_mode(pipeline) == "hard"
                    else "（超预算，仅提示）"
                )
            lines.append(f"    工具调用: {used}/{budget}{over}")
        if step.get("tool_budget_diagnostic"):
            lines.append(f"    工具预算诊断: {step['tool_budget_diagnostic']}")
        if status == "done" and step.get("summary"):
            lines.append(f"    摘要: {str(step['summary'])[:160]}")
        judgement = (step.get("supervision") or [{}])[-1] if step.get("supervision") else {}
        if judgement.get("conclusion"):
            mark = "on_track" if judgement["conclusion"] == "on_track" else "off_track"
            note = str(judgement.get("summary") or "").strip()
            lines.append(f"    监督: {mark}" + (f" — {note[:120]}" if note else ""))
        if status == "needs_input" and task != "-":
            current = find_task(task, data_dir) or {}
            wait = current.get("input_wait")
            if wait:
                lines.append(f"    {wait['id']} until {wait['expires_at']}: {wait['question']}")
            workspace_wait = current.get("workspace_wait")
            if workspace_wait:
                request = workspace_wait.get("request") or {}
                lines.append(
                    f"    {workspace_wait['id']} 等待父级工作区决策: "
                    f"{str(request.get('reason') or '')[:160]}"
                )
        if step.get("error") and status in {"rejected", "failed", "canceled", "input_blocked"}:
            lines.append(f"    {step['error']}")
    drift = pipeline.get("drift") or []
    if drift:
        lines.append(f"  偏离提示: {len(drift)} 条（不改状态，需人工确认）")
        for item in drift[-3:]:
            lines.append(f"    {item.get('step')}: {str(item.get('note') or '')[:120]}")
    return "\n".join(lines)


def _normalize_gate_accept(value: Any) -> dict[str, Any] | None:
    """Validate the optional pipeline-level final acceptance.

    A pipeline either runs one command or checks a short list of files inside
    its workspace after every step is done.  This is deliberately separate from
    a step's ``accept`` schema: the pipeline gate is a whole-run assertion.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("accept 必须是对象")
    kind = value.get("type")
    if kind not in GATE_TYPES:
        raise ValueError(f"accept.type 必须是 {' 或 '.join(GATE_TYPES)}")
    if kind == "command":
        argv = value.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or not all(isinstance(item, str) and item for item in argv)
        ):
            raise ValueError("accept.argv 必须是非空字符串数组")
        timeout = value.get("timeout_seconds", 300)
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not 0 < timeout <= MAX_GATE_TIMEOUT
        ):
            raise ValueError(f"accept.timeout_seconds 必须在 0–{MAX_GATE_TIMEOUT} 之间")
        return {"type": "command", "argv": list(argv), "timeout_seconds": timeout}
    paths = value.get("paths")
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_GATE_FILES:
        raise ValueError(f"accept.paths 必须是 1–{MAX_GATE_FILES} 个相对路径")
    normalized: list[str] = []
    for raw in paths:
        if not isinstance(raw, str):
            raise ValueError("accept.paths 的每一项必须是字符串")
        text = raw.strip().replace("\\", "/")
        path = PurePosixPath(text)
        if (
            not text
            or path.is_absolute()
            or re.match(r"^[A-Za-z]:", text)
            or ".." in path.parts
            or str(path) in ("", ".")
        ):
            raise ValueError(f"accept.paths 必须是工作目录内的相对路径: {raw!r}")
        if len(text) > 240:
            raise ValueError("accept.paths 的路径过长")
        normalized.append(text)
    return {"type": "files", "paths": normalized}


def _normalize_delivery_command(value: Any, phase: str) -> dict[str, Any]:
    """One fixed argv command; runtime values are passed only through the environment."""
    if not isinstance(value, dict) or value.get("type") != "command":
        raise ValueError(f"delivery.{phase} 必须是 type=command 的验收命令")
    argv = value.get("argv")
    if (
        not isinstance(argv, list)
        or not 1 <= len(argv) <= MAX_DELIVERY_ARGV
        or not all(
            isinstance(item, str) and item.strip() and len(item) <= MAX_DELIVERY_ARG_CHARS
            for item in argv
        )
    ):
        raise ValueError(
            f"delivery.{phase}.argv 必须是 1–{MAX_DELIVERY_ARGV} 个非空字符串"
        )
    timeout = value.get("timeout_seconds", 300)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 0 < timeout <= MAX_GATE_TIMEOUT
    ):
        raise ValueError(
            f"delivery.{phase}.timeout_seconds 必须在 0–{MAX_GATE_TIMEOUT} 之间"
        )
    return {"type": "command", "argv": list(argv), "timeout_seconds": timeout}


def _normalize_delivery(value: Any) -> dict[str, Any] | None:
    """Validate the explicit Host-only delivery phases."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("delivery 必须是对象")
    unknown = set(value) - {"pre_merge", "post_merge", "publish"}
    if unknown:
        raise ValueError("delivery 包含未知阶段: " + ", ".join(sorted(map(str, unknown))))
    result = {
        phase: _normalize_delivery_command(value.get(phase), phase)
        for phase in ("pre_merge", "post_merge")
    }
    if value.get("publish") is not None:
        result["publish"] = _normalize_delivery_command(value["publish"], "publish")
    return result


def _compile(
    doc: dict[str, Any], *, pipeline_id: str | None = None, trusted: bool = True
) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise ValueError("流水线文件必须是 JSON 对象")
    title = str(doc.get("title") or "").strip()
    if not title:
        raise ValueError("title is required")
    raw_steps = doc.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("steps 至少要有一步")
    workspace = str(doc.get("workspace") or "").strip()
    if not workspace:
        raise ValueError("流水线需要 workspace：请指定实际要修改的目录，TB 不再猜测工作目录")
    default_workspace = workspace
    steps = [_compile_step(item, default_workspace) for item in raw_steps]
    title = scaled_pipeline_title(title, steps)
    ids = [step["id"] for step in steps]
    if len(ids) != len(set(ids)):
        raise ValueError("步骤 id 重复")
    known = set(ids)
    for step in steps:
        missing = [need for need in step["needs"] if need not in known]
        if missing:
            raise ValueError(f"{step['id']} 依赖不存在的步骤: {', '.join(missing)}")
        if step["id"] in step["needs"]:
            raise ValueError(f"{step['id']} 不能依赖自己")
    _reject_cycles(steps)
    if pipeline_id is None:
        resolved_id = "pl-" + new_task_id().removeprefix("tb-")
    else:
        if not isinstance(pipeline_id, str):
            raise ValueError(f"非法流水线 id: {pipeline_id!r}")
        resolved_id = pipeline_id.strip()
        if not STEP_ID.fullmatch(resolved_id):
            raise ValueError(f"非法流水线 id: {pipeline_id!r}")
    assumptions = normalize_assumptions(doc.get("assumptions"))
    open_questions = normalize_open_questions(doc.get("open_questions"))
    accept = _normalize_gate_accept(doc.get("accept"))
    if doc.get("delivery") is not None and not trusted:
        raise ValueError("delivery 只能由可信的直接提交方声明")
    delivery = _normalize_delivery(doc.get("delivery"))
    isolation = str(doc.get("isolation") or "shared")
    if isolation not in {"shared", "worktree", "shared_worktree"}:
        raise ValueError("流水线 isolation 只能是 shared、worktree 或 shared_worktree")
    now = now_iso()
    resolved_primary = str(Path(workspace).expanduser().resolve())
    if isolation == "worktree":
        # Every non-read step runs in its own worktree, so the repository that
        # hosts the workspace must be able to create one.
        _require_git_workspaces(
            [resolved_primary]
            + [step["workspace"] for step in steps if step.get("mode") != "read"]
        )
    if isolation == "shared_worktree":
        _require_git_workspaces([resolved_primary])
        if any(step["workspace"] != resolved_primary for step in steps):
            raise ValueError("shared_worktree 要求所有步骤使用 Pipeline 的同一主工作目录")
        if any(step.get("allow_failure") and step.get("mode") != "read" for step in steps):
            raise ValueError("shared_worktree 的写步骤不允许 allow_failure；失败必须保留现场并阻塞")
    all_workspaces = [resolved_primary]
    for raw_ws in doc.get("workspaces") or []:
        if isinstance(raw_ws, str) and raw_ws.strip():
            item = str(Path(raw_ws).expanduser().resolve())
            if item not in all_workspaces:
                all_workspaces.append(item)
    for step in steps:
        ws = step.get("workspace")
        if isinstance(ws, str) and ws and ws not in all_workspaces:
            all_workspaces.append(ws)
    result = {
        "id": resolved_id,
        "title": title,
        "supplement_summary": normalize_supplement_summary(
            doc.get("supplement_summary"), assumptions, open_questions
        ),
        "assumptions": assumptions,
        "open_questions": open_questions,
        "supplements_ref": normalize_supplements_ref(doc.get("supplements_ref")),
        "isolation": isolation,
        "worktree": None,
        "worktree_meta": None,
        "workspace_requests": [],
        "goal": str(doc.get("goal") or title).strip(),
        "digest": [],
        "max_step_tool_calls": _tool_budget({"max_step_tool_calls": doc.get("max_step_tool_calls")}),
        "tool_budget_mode": _tool_budget_mode(doc),
        "supervise": bool(doc.get("supervise")),
        "supervise_tier": _supervise_tier(doc.get("supervise_tier")),
        "workspace": resolved_primary,
        "workspaces": all_workspaces,
        "accept": accept,
        "gate": None,
        "error": None,
        "status": "running",
        "created_at": now,
        "updated_at": now,
        "steps": steps,
    }
    if delivery is not None:
        result["delivery"] = delivery
        result["delivery_receipt"] = None
    return result


def _compile_step(item: Any, default_workspace: str | Path | None = None) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ValueError("每一步必须是对象")
    step_id = str(item.get("id") or "").strip()
    if not STEP_ID.fullmatch(step_id):
        raise ValueError(f"非法步骤 id: {step_id or item.get('id')!r}")
    title = str(item.get("title") or "").strip()
    prompt = str(item.get("prompt") or "").strip()
    if not title or not prompt:
        raise ValueError(f"{step_id} 需要 title 和 prompt")
    items = normalize_items(item.get("items"), step_id)
    validate_bounded_prompt(prompt, items, step_id)
    title = scaled_title(title, items)
    scope = items_block(items)
    if scope and scope not in prompt:
        prompt = scope + prompt
    validate_task_prompt(prompt, label=f"{step_id} prompt")
    if "tier" in item and "queue" in item and item["tier"] != item["queue"]:
        raise ValueError(f"{step_id} 的 tier 与 queue 别名不一致")
    raw_tier = item.get("tier") if "tier" in item else item.get("queue")
    tier = "mid" if raw_tier is None else str(raw_tier)
    if tier not in TIERS:
        raise ValueError(f"{step_id} 的 tier 必须是 high、mid 或 low")
    raw_executor = item.get("executor")
    executor = task_executor(raw_executor) if raw_executor is not None else None
    mode = item.get("mode")
    if mode is not None and mode not in ("read", "write"):
        raise ValueError(f"{step_id} 的 mode 必须是 read 或 write")
    allow_failure = _step_allow_failure(item, step_id)
    needs = item.get("needs") or []
    if not isinstance(needs, list) or not all(isinstance(need, str) for need in needs):
        raise ValueError(f"{step_id} 的 needs 必须是字符串数组")
    accept = item.get("accept") or {"type": "text"}
    if not isinstance(accept, dict) or str(accept.get("type") or "text") not in ACCEPT_TYPES:
        raise ValueError(f"{step_id} 的 accept.type 必须是 {', '.join(ACCEPT_TYPES)}")
    if mode == "write" and str(accept.get("type") or "text") != "command":
        raise ValueError(
            f"{step_id}：write 步骤的验收必须是 command（退出码为 0），文本验收会变成模型自证"
        )
    open_questions = normalize_open_questions(
        item.get("open_questions"), label=f"{step_id} open_questions"
    )
    supplements_ref = normalize_supplements_ref(
        item.get("supplements_ref"), label=f"{step_id} supplements_ref"
    )
    input_options = {}
    if "input_enabled" in item or "input_defaults" in item:
        from tb.step_input import FIELD, MAX_ANSWER

        enabled = item.get("input_enabled", False)
        defaults = item.get("input_defaults", {})
        if (not isinstance(enabled, bool) or not isinstance(defaults, dict)
                or (defaults and not enabled) or any(
                    not isinstance(key, str) or not FIELD.fullmatch(key)
                    or not isinstance(value, str) or not 0 < len(value.strip()) <= MAX_ANSWER
                    for key, value in defaults.items()
                )):
            raise ValueError(f"{step_id} invalid input_enabled/input_defaults")
        if enabled:
            input_options = {"input_enabled": True, "input_defaults": {k: v.strip() for k, v in defaults.items()}}
            if open_questions:
                raise ValueError(f"{step_id} enabled step questions must be created by the executor")
            from tb.task_policy import build_execution_prompt

            # Reserve room for the input protocol up front instead of failing
            # only when the worker assembles the final prompt.
            build_execution_prompt({"title": title, "prompt": prompt, "input_enabled": True})
    deliverables = _deliverables(item.get("deliverables"), step_id)
    scope = _step_scope(item.get("scope"), step_id)
    step = {
        **input_options,
        "id": step_id,
        "title": title,
        "tier": tier,
        "executor": executor,
        "prompt": prompt,
        "items": items,
        "needs": list(needs),
        "accept": accept,
        "open_questions": open_questions,
        "supplements_ref": supplements_ref,
        "deliverables": deliverables,
        "scope": scope,
        "workspace": str(Path(str(item.get("workspace") or default_workspace or Path.cwd())).expanduser().resolve()),
        "timeout_seconds": item.get("timeout_seconds"),
        "status": "waiting",
        "task_id": None,
        "artifact": None,
        "files": None,
        "changes": None,
        "error": None,
    }
    if mode is not None:
        step["mode"] = mode
    if allow_failure:
        step["allow_failure"] = True
    return step


def _reject_cycles(steps: list[dict[str, Any]]) -> None:
    by_id = {step["id"]: step for step in steps}
    visiting: set[str] = set()
    visited: set[str] = set()

    def walk(step_id: str) -> None:
        if step_id in visited:
            return
        if step_id in visiting:
            raise ValueError(f"步骤依赖有环，经过 {step_id}")
        visiting.add(step_id)
        for need in by_id[step_id]["needs"]:
            walk(need)
        visiting.remove(step_id)
        visited.add(step_id)

    for step in steps:
        walk(step["id"])


def _shared_worktree_full(pipeline: dict[str, Any]) -> dict[str, Any]:
    record = dict(pipeline.get("worktree") or {})
    record.update(pipeline.get("worktree_meta") or {})
    return record


def _execution_worktree(pipeline: dict[str, Any], step: dict[str, Any]) -> dict[str, Any] | None:
    """Return the per-step commit view, distinguishing approved isolation."""
    if isinstance(step.get("worktree"), dict):
        return _worktree_full(step)
    if pipeline.get("isolation") != "shared_worktree" or step.get("mode") == "read":
        return None
    if not pipeline.get("worktree") or not step.get("start_commit"):
        return None
    return {**_shared_worktree_full(pipeline), "base": step["start_commit"]}


def _execution_workspace(pipeline: dict[str, Any], step: dict[str, Any]) -> str:
    if isinstance(step.get("worktree"), dict) and step["worktree"].get("path"):
        return str(step["worktree"]["path"])
    if pipeline.get("isolation") == "shared_worktree" and pipeline.get("worktree"):
        return str(pipeline["worktree"]["path"])
    return str(step["workspace"])


def _ensure_shared_worktree(pipeline: dict[str, Any], data_dir: Path) -> None:
    if pipeline.get("isolation") != "shared_worktree" or pipeline.get("worktree"):
        return
    path = data_dir / "worktrees" / pipeline["id"] / "shared"
    prepared = _prepare_worktree(
        pipeline["workspace"], path, f"tb/{pipeline['id']}/shared",
    )
    pipeline["worktree"] = {key: prepared[key] for key in ("path", "branch", "base")}
    pipeline["worktree_meta"] = {
        key: prepared[key] for key in ("target", "target_branch", "common_dir")
    }


def _shared_activity_conflict(
    pipeline: dict[str, Any], candidate: dict[str, Any], *, claiming: bool = False,
) -> bool:
    """Read-read may overlap; a write is exclusive with every shared step."""
    if pipeline.get("isolation") != "shared_worktree":
        return False
    active_statuses = {"queued", "running", "needs_input"}
    candidate_write = candidate.get("mode") != "read"
    for other in pipeline.get("steps") or []:
        if other.get("id") == candidate.get("id") or other.get("status") not in active_statuses:
            continue
        # During claim, queued includes running because the step is settled only
        # after execution.  This deliberately closes the direct-requeue bypass.
        if candidate_write or other.get("mode") != "read":
            return True
    return False


def shared_worktree_claim_blocked(task: dict[str, Any], data_dir: Path) -> bool:
    """Apply the same lock to normal enqueue, retry, and external claims."""
    pipeline_id = str(task.get("pipeline_id") or "")
    if not pipeline_id:
        return False
    try:
        pipeline = _load_locked(pipeline_id, data_dir)
    except FileNotFoundError:
        return False
    if pipeline.get("isolation") != "shared_worktree":
        return False
    step = _step(pipeline, str(task.get("step_id") or ""))
    if step is None or step.get("task_id") != task.get("id"):
        return False
    return _shared_activity_conflict(pipeline, step, claiming=True)


def _enqueue_ready(pipeline: dict[str, Any], data_dir: Path) -> None:
    from tb.step_input import task_options

    if _pause_is_requested(pipeline):
        return
    _ensure_shared_worktree(pipeline, data_dir)
    ready = {step["id"] for step in pipeline["steps"] if _step_satisfies_dependency(step)}
    artifacts = {step["id"]: step.get("artifact") or "" for step in pipeline["steps"] if step["status"] == "done"}
    artifacts.update(
        (step["id"], f"上游状态：{step['status']}（允许失败，无已验收产物）")
        for step in pipeline["steps"] if is_allowed_step_failure(step)
    )
    files = {
        step["id"]: step.get("files") or []
        for step in pipeline["steps"]
        if step["status"] == "done"
    }
    changes = {
        step["id"]: step.get("changes")
        for step in pipeline["steps"]
        if step["status"] == "done"
    }
    for step in _topological_steps(pipeline["steps"]):
        if step["status"] != "waiting":
            continue
        if any(need not in ready for need in step["needs"]):
            continue
        if _shared_activity_conflict(pipeline, step):
            continue
        prompt = _parent_context(pipeline, step) + _with_artifacts(
            step["prompt"], step["needs"], artifacts, files, changes
        )
        prompt += _deliverable_block(step.get("deliverables"))
        prompt += attachment_context(pipeline.get("input_dir"))
        workspace = step["workspace"]
        if pipeline.get("isolation") == "worktree" and step.get("mode") != "read":
            if not step.get("worktree"):
                try:
                    path = Path(data_dir).expanduser() / "worktrees" / pipeline["id"] / step["id"]
                    branch = f"tb/{pipeline['id']}/{step['id']}"
                    prepared = _prepare_worktree(workspace, path, branch)
                    step["worktree"] = {
                        "path": prepared["path"],
                        "branch": prepared["branch"],
                        "base": prepared["base"],
                    }
                    step["worktree_meta"] = {
                        "target": prepared["target"],
                        "target_branch": prepared["target_branch"],
                        "common_dir": prepared["common_dir"],
                    }
                except (_WorktreeError, OSError) as exc:
                    step["status"] = "failed"
                    step["error"] = f"无法创建 worktree: {exc}"
                    if is_allowed_step_failure(step):
                        ready.add(step["id"])
                        artifacts[step["id"]] = "上游状态：failed（允许失败，无已验收产物）"
                    continue
            workspace = step["worktree"]["path"]
        elif pipeline.get("isolation") == "shared_worktree":
            workspace = _execution_workspace(pipeline, step)
            if step.get("mode") != "read":
                if isinstance(step.get("worktree"), dict):
                    step["start_commit"] = step["worktree"]["base"]
                else:
                    step["start_commit"] = _git_output(workspace, "rev-parse", "HEAD")
        step["baseline"] = snapshot(workspace)
        accept = dict(step.get("accept") or {"type": "text"})
        if accept.get("cwd") and workspace != step["workspace"]:
            cwd = Path(accept["cwd"]).expanduser().resolve()
            if cwd.is_relative_to(step["workspace"]):
                accept["cwd"] = str(Path(workspace) / cwd.relative_to(step["workspace"]))
        retry_feedback = step.pop("retry_feedback", None)
        step_meta: dict[str, Any] = {
            "pipeline_id": pipeline["id"],
            "step_id": step["id"],
            **task_options(step),
            "workspace": workspace,
            "timeout_seconds": step.get("timeout_seconds"),
            "max_tool_calls": _tool_budget(pipeline) or None,
            "tool_budget_mode": _tool_budget_mode(pipeline),
            "accept": accept,
            **({"retry_feedback": retry_feedback} if isinstance(retry_feedback, dict) else {}),
        }
        if step.get("executor") is not None:
            # _compile() already rejected unsupported values on new input.
            # Only persisted work may still name the removed AGY executor.
            step_meta["executor"] = persisted_task_executor(step.get("executor"))
        if step.get("mode") in ("read", "write"):
            step_meta["mode"] = step["mode"]
        if step.get("allow_failure"):
            step_meta["allow_failure"] = True
        if step.get("mode") == "read":
            sibling_ws = [
                ws for ws in (pipeline.get("workspaces") or [])
                if isinstance(ws, str) and ws and ws != step["workspace"]
            ]
            if sibling_ws:
                step_meta["extra_workspaces"] = sibling_ws
        task = create_task(
            _step_tier(step),
            step["title"],
            prompt,
            data_dir,
            meta=step_meta,
        )
        step["status"] = "queued"
        step["task_id"] = task["id"]
        step["error"] = None


def _git(
    workspace: Any, *args: str, timeout: float = 120.0
) -> subprocess.CompletedProcess[str]:
    """Run git without raising so callers can map failures to their own errors."""
    try:
        return subprocess.run(
            ["git", "-C", os.fspath(workspace), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired, TypeError) as exc:
        raise _WorktreeError(f"git 命令无法执行: {exc}") from exc


def _git_output(workspace: Any, *args: str) -> str:
    result = _git(workspace, *args)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise _WorktreeError(detail[-1000:] or f"git {args[0]} 退出码 {result.returncode}")
    return result.stdout.strip()


def _git_check(
    workspace: Any, *args: str, allowed: tuple[int, ...] = (0,)
) -> subprocess.CompletedProcess[str]:
    result = _git(workspace, *args)
    if result.returncode not in allowed:
        detail = (result.stderr or result.stdout).strip()
        raise _WorktreeError(detail[-1000:] or f"git {args[0]} 退出码 {result.returncode}")
    return result


def _worktree_verify_workspace(workspace: Any, common_dir: str) -> None:
    root = _git_output(workspace, "rev-parse", "--show-toplevel")
    common = _git_output(workspace, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if Path(root).resolve() != Path(workspace).resolve() or common != common_dir:
        raise _WorktreeError(f"Git 工作目录已变更: {workspace}")


def _worktree_changed_paths(worktree: dict[str, Any]) -> list[str]:
    workspace = worktree["path"]
    _worktree_verify_workspace(workspace, worktree["common_dir"])
    tracked = _git(
        workspace, "diff", "--no-renames", "--name-only", "-z", worktree["base"], "--"
    )
    if tracked.returncode != 0:
        raise _WorktreeError((tracked.stderr or tracked.stdout).strip() or "git diff 失败")
    untracked = _git(workspace, "ls-files", "--others", "--exclude-standard", "-z")
    if untracked.returncode != 0:
        raise _WorktreeError((untracked.stderr or untracked.stdout).strip() or "git ls-files 失败")
    return sorted(set((tracked.stdout + untracked.stdout).split("\0")) - {""})


def _commit_worktree(worktree: dict[str, Any], message: str) -> str:
    workspace = worktree["path"]
    _worktree_verify_workspace(workspace, worktree["common_dir"])
    _git_check(workspace, "merge-base", "--is-ancestor", worktree["base"], "HEAD")
    _git_check(workspace, "add", "--all")
    staged = _git(workspace, "diff", "--cached", "--quiet")
    if staged.returncode == 1:
        _git_check(workspace, "commit", "-m", message)
    elif staged.returncode != 0:
        raise _WorktreeError((staged.stderr or staged.stdout).strip() or "git diff --cached 失败")
    source = _git_output(workspace, "rev-parse", "HEAD")
    status = _git(workspace, "status", "--porcelain", "--untracked-files=all")
    if status.returncode != 0:
        raise _WorktreeError((status.stderr or status.stdout).strip() or "git status 失败")
    if status.stdout.strip():
        raise _WorktreeError(f"任务 worktree 仍有未提交改动: {workspace}")
    return source


def _worktree_verify_deliverables(target: str, commit: str, paths: list[str]) -> None:
    if not paths:
        return
    tracked = _git(target, "ls-tree", "-r", "--name-only", "-z", commit)
    if tracked.returncode != 0:
        raise _WorktreeError((tracked.stderr or tracked.stdout).strip() or "git ls-tree 失败")
    missing = set(paths) - set(tracked.stdout.split("\0"))
    if missing:
        raise _WorktreeError("合并结果缺少交付物: " + "、".join(sorted(missing)[:12]))


def _topological_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return steps in dependency order, keeping the declared order on ties."""
    known = {step["id"] for step in steps}
    ordered: list[dict[str, Any]] = []
    placed: set[str] = set()
    pending = list(steps)
    while pending:
        ready = next(
            (
                step
                for step in pending
                if all(need in placed or need not in known for need in step.get("needs") or [])
            ),
            None,
        )
        if ready is None:  # Cycles are rejected at compile time; stay defensive.
            ordered.extend(pending)
            break
        pending.remove(ready)
        placed.add(ready["id"])
        ordered.append(ready)
    return ordered


def _merge_worktree_steps(pipeline: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    """Merge every finished worktree branch into the main workspace, in order."""
    target = str(pipeline["workspace"])
    merged: list[dict[str, Any]] = []
    for step in _topological_steps(list(pipeline.get("steps") or [])):
        if step.get("status") != "done" or not isinstance(step.get("worktree"), dict):
            continue
        worktree = _worktree_full(step)
        try:
            _worktree_verify_workspace(target, worktree["common_dir"])
            expected = worktree.get("target_branch")
            if expected and _git_output(target, "symbolic-ref", "HEAD") != expected:
                raise _WorktreeError(f"目标工作目录需要签出 {expected}: {target}")
        except _WorktreeError as exc:
            return merged, f"无法合并步骤 {step['id']}: {exc}"
        commit = step.get("commit")
        if not commit:
            return merged, f"步骤 {step['id']} 的提交没有并入主工作区"
        branch = str(worktree["branch"])
        message = f"tb merge {pipeline['id']}/{step['id']}"
        result = _git(target, "merge", "--no-ff", branch, "-m", message)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            return merged, _merge_failure(target, detail, f"步骤 {step['id']} ")
        merged.append({"step": step["id"], "branch": branch, "commit": commit})
    return merged, None


def _merge_in_progress(target: Any) -> bool:
    return _git(target, "rev-parse", "--verify", "MERGE_HEAD").returncode == 0


def _abort_merge(target: Any) -> str | None:
    """Drop Git's in-progress merge state, returning an abort error if any."""
    result = _git(target, "merge", "--abort")
    if result.returncode == 0:
        return None
    detail = (result.stderr or result.stdout).strip()
    return detail[-1000:] or f"git merge --abort 退出码 {result.returncode}"


def _merge_failure(target: Any, detail: str, prefix: str) -> str:
    """Classify a failed merge by Git's unmerged paths, not by MERGE_HEAD alone.

    A failing commit hook leaves MERGE_HEAD behind with a cleanly merged index
    and no unmerged paths.  That is a commit-stage failure: keep the hook's own
    stderr instead of reporting it as an unidentified conflict.
    """
    detail = detail.strip()[-1000:]
    in_progress = _merge_in_progress(target)
    files = _unmerged_paths(target)
    if files:
        abort_error = _abort_merge(target) if in_progress else None
        message = "合并冲突: " + "、".join(files)
        if abort_error:
            message += f"；回滚失败: {abort_error}"
        return message
    if not in_progress:
        return f"{prefix}合并失败: {detail or 'Git 未返回错误信息'}"
    abort_error = _abort_merge(target)
    message = f"{prefix}合并失败（提交阶段）: {detail or 'Git 未返回错误信息'}"
    if abort_error:
        message += f"；回滚失败: {abort_error}"
    return message


def _unmerged_paths(target: Any) -> list[str]:
    result = _git(target, "diff", "--name-only", "--diff-filter=U")
    if result.returncode == 0:
        return sorted(path for path in result.stdout.splitlines() if path.strip())
    status = _git(target, "status", "--porcelain")
    if status.returncode != 0:
        return []
    return sorted(
        line[3:].strip()
        for line in status.stdout.splitlines()
        if len(line) > 3 and line[:2] in {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}
    )


def _merge_shared_worktree(pipeline: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    """Merge the shared branch once; isolated commits were adopted earlier."""
    target = str(pipeline["workspace"])
    worktree = _shared_worktree_full(pipeline)
    try:
        _worktree_verify_workspace(target, worktree["common_dir"])
        expected = worktree.get("target_branch")
        if expected and _git_output(target, "symbolic-ref", "HEAD") != expected:
            raise _WorktreeError(f"目标工作目录需要签出 {expected}: {target}")
        branch = str(worktree["branch"])
        # Resolve through the common repository so gate retries still work after
        # the physical checkout has been cleaned up.
        commit = _git_output(target, "rev-parse", branch)
        result = _git(target, "merge", "--no-ff", branch, "-m", f"tb merge {pipeline['id']}/shared")
    except _WorktreeError as exc:
        return [], f"无法合并共享工作区: {exc}"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        return [], _merge_failure(target, detail, "共享工作区")
    return [{"step": "shared", "branch": branch, "commit": commit}], None


def _worktree_paths(pipeline: dict[str, Any]) -> list[str]:
    paths = []
    if isinstance(pipeline.get("worktree"), dict) and pipeline["worktree"].get("path"):
        paths.append(str(Path(pipeline["worktree"]["path"])))
    paths.extend(
        str(Path(step["worktree"]["path"]))
        for step in pipeline.get("steps") or []
        if isinstance(step.get("worktree"), dict) and step["worktree"].get("path")
    )
    return list(dict.fromkeys(paths))


def _registered_worktrees(target: Any) -> set[str]:
    listing = _git_output(target, "worktree", "list", "--porcelain")
    return {
        str(Path(line.removeprefix("worktree ")).resolve())
        for line in listing.splitlines()
        if line.startswith("worktree ")
    }


def _cleanup_worktrees(target: Any, paths: list[str]) -> list[str]:
    """Remove finished checkouts, prune metadata, and report any leftovers."""
    for path in paths:
        _git(target, "worktree", "remove", "--force", path)
    _git(target, "worktree", "prune")
    registered = _registered_worktrees(target)
    leftover = []
    for path in paths:
        resolved = str(Path(path).resolve())
        if resolved in registered or Path(path).exists():
            leftover.append(path)
    return leftover


def _verify_worktree_commits(pipeline: dict[str, Any]) -> str | None:
    """Every finished write step's commit must now be reachable from main HEAD."""
    target = str(pipeline["workspace"])
    for step in pipeline.get("steps") or []:
        if step.get("status") != "done":
            continue
        commit = step.get("commit")
        if not commit:
            if isinstance(step.get("worktree"), dict) or pipeline.get("isolation") == "shared_worktree":
                if step.get("mode") != "read":
                    return f"步骤 {step['id']} 的提交没有并入主工作区"
            continue
        result = _git(target, "merge-base", "--is-ancestor", str(commit), "HEAD")
        if result.returncode != 0:
            return f"步骤 {step['id']} 的提交没有并入主工作区"
    return None


def _finalize_worktrees(pipeline: dict[str, Any], data_dir: Path) -> str | None:
    """Merge worktree results, verify ancestry, and clean up before the gate."""
    if not any(isinstance(step.get("worktree"), dict) for step in pipeline.get("steps") or []):
        if not isinstance(pipeline.get("worktree"), dict):
            return None
    retained = {
        str(Path(step["worktree"]["path"]))
        for step in pipeline["steps"]
        if is_allowed_step_failure(step) and isinstance(step.get("worktree"), dict)
    }
    paths = [path for path in _worktree_paths(pipeline) if path not in retained]
    if pipeline.get("isolation") == "shared_worktree":
        merged, error = _merge_shared_worktree(pipeline)
    else:
        merged, error = _merge_worktree_steps(pipeline)
    pipeline["merge"] = {"merged": merged, "merged_at": now_iso(), "leftover": paths}
    if error:
        return error
    error = _verify_worktree_commits(pipeline)
    if error:
        return error
    # Gate acceptance runs in the main workspace, so the checkouts can go now.
    leftover = _cleanup_worktrees(str(pipeline["workspace"]), paths)
    pipeline["merge"] = {
        "merged": merged,
        "merged_at": now_iso(),
        "leftover": leftover,
    }
    if retained:
        pipeline["merge"]["retained"] = sorted(retained)
    if leftover:
        return "残留 worktree: " + "、".join(leftover)
    return None


def _is_git_workspace(workspace: Any) -> bool:
    try:
        result = _git(workspace, "rev-parse", "--is-inside-work-tree")
    except _WorktreeError:
        return False
    return result.returncode == 0 and result.stdout.strip() == "true"


def _require_git_workspaces(workspaces: list[Any]) -> None:
    seen: set[str] = set()
    for workspace in workspaces:
        text = str(workspace)
        if text in seen:
            continue
        seen.add(text)
        if not _is_git_workspace(text):
            raise ValueError("worktree 隔离需要 workspace 是 git 仓库")


def _prepare_worktree(target: Any, path: Path, branch: str) -> dict[str, str]:
    """Create the isolated branch/checkout and keep the data needed to merge."""
    root = Path(_git_output(target, "rev-parse", "--show-toplevel")).resolve()
    common = _git_output(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    target_branch = _git_output(root, "symbolic-ref", "HEAD")
    base = _git_output(root, "rev-parse", "HEAD")
    checkout = Path(path).expanduser().resolve()
    if checkout.exists():
        raise _WorktreeError(f"worktree 路径已存在，请保留并检查: {checkout}")
    checkout.parent.mkdir(parents=True, exist_ok=True)
    result = _git(root, "worktree", "add", "-b", branch, str(checkout), "HEAD")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise _WorktreeError(
            detail[-1000:] or f"git worktree add 退出码 {result.returncode}"
        )
    return {
        "path": str(checkout),
        "branch": branch,
        "base": base,
        "target": str(root),
        "target_branch": target_branch,
        "common_dir": common,
    }


def _worktree_full(step: dict[str, Any]) -> dict[str, Any]:
    """Combine the public worktree record with internal merge metadata."""
    record = dict(step["worktree"])
    meta = step.get("worktree_meta")
    if isinstance(meta, dict):
        record.update(meta)
    return record


def _worktree_git_paths(worktree: dict[str, Any]) -> list[str]:
    """Exactly the ``git diff --name-only <base>..HEAD`` list for a step."""
    result = _git(
        worktree["path"],
        "diff",
        "--name-only",
        f"{worktree['base']}..HEAD",
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise _WorktreeError(detail[-1000:] or "git diff 失败")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def _record_worktree_paths(
    step: dict[str, Any], worktree: dict[str, Any] | None = None,
) -> None:
    """Record the paths a worktree step changed before it is committed."""
    if worktree is None:
        if not isinstance(step.get("worktree"), dict):
            return
        worktree = _worktree_full(step)
    try:
        paths = _worktree_changed_paths(worktree)
    except _WorktreeError:
        return
    if step.get("mode") == "write":
        # An explicit write step reports the same flat path list produced by
        # ``git diff --name-only``; legacy mode-less steps keep the snapshot
        # shape used by the rest of the Pipeline.
        step["changes"] = paths
    elif isinstance(step.get("changes"), dict):
        step["changes"]["files"] = paths


def _record_changes(step: dict[str, Any], workspace: Any) -> None:
    """Store the settled step's workspace delta and consume its baseline."""
    baseline = step.pop("baseline", None)
    if not isinstance(baseline, dict):
        step["changes"] = None
        return
    step["changes"] = diff(baseline, snapshot(workspace))


def _outside_scope(scope: list[str], changes: dict[str, Any]) -> list[str]:
    return sorted({
        str(path)
        for key in ("added", "modified", "deleted")
        for path in (changes.get(key) or [])
        if not any(str(path) == prefix or str(path).startswith(prefix) for prefix in scope)
    })


def _format_scope_error(outside: list[str]) -> str:
    listed = "、".join(outside[:3])
    if len(outside) > 3:
        listed += f"等 {len(outside)} 个"
    return f"改动了 scope 范围外的文件: {listed}"


def _legacy_scope_rejection(step: dict[str, Any]) -> bool:
    return not step.get("worktree") and str(step.get("error") or "").startswith(
        "改动了 scope 范围外的文件:"
    )


def _record_scope(step: dict[str, Any]) -> None:
    scope = step.get("scope") or []
    changes = step.get("changes")
    outside = _outside_scope(scope, changes) if scope and isinstance(changes, dict) else []
    if outside:
        step["scope_outside"] = outside[:20]
    else:
        step.pop("scope_outside", None)


def _worktree_scope_error(
    step: dict[str, Any], worktree: dict[str, Any] | None = None,
) -> str | None:
    scope = step.get("scope") or []
    if scope:
        if worktree is None:
            worktree = _worktree_full(step)
        outside = _outside_scope(scope, {"modified": _worktree_changed_paths(worktree)})
        if outside:
            return _format_scope_error(outside)
    return None


def _integrate_step(
    step: dict[str, Any], task: dict[str, Any], files: list[dict[str, Any]],
    worktree: dict[str, Any] | None = None,
    pipeline: dict[str, Any] | None = None,
) -> str | None:
    if worktree is None:
        worktree = _worktree_full(step)
    if task.get("workspace") != worktree["path"]:
        return "任务执行目录与 worktree 不匹配"
    message = f"TB {task['id']}: {step['title']}"
    step.pop("merge_pending", None)
    try:
        error = _worktree_scope_error(step, worktree)
        if error:
            return error
        step["merge_pending"] = True
        source = _commit_worktree(worktree, message)
        _worktree_verify_deliverables(
            worktree["path"], source, [item["path"] for item in files]
        )
        if step.get("mode") == "write":
            step["changes"] = _worktree_git_paths(worktree)
        else:
            changes = step.get("changes")
            if not isinstance(changes, dict):
                changes = {}
            changes["files"] = _worktree_git_paths(worktree)
            step["changes"] = changes
        if (
            pipeline and pipeline.get("isolation") == "shared_worktree"
            and pipeline.get("worktree")
            and Path(worktree["path"]) != Path(pipeline["worktree"]["path"])
        ):
            # An approved isolated step must become visible to downstream shared
            # steps now, not only when the whole Pipeline reaches its final gate.
            shared = pipeline["worktree"]
            result = _git(
                shared["path"], "merge", "--no-ff", source, "-m",
                f"tb adopt {pipeline['id']}/{step['id']}",
            )
            if result.returncode != 0:
                if _merge_in_progress(shared["path"]):
                    _git(shared["path"], "merge", "--abort")
                detail = (result.stderr or result.stdout).strip()
                raise _WorktreeError(f"隔离步骤合回共享工作区失败: {detail[-1000:]}")
    except _WorktreeError as exc:
        return f"worktree 提交失败 ({worktree['path']}): {exc}"
    step.pop("merge_pending", None)
    step["commit"] = source
    return None


SUMMARY_CHARS = 300
DIGEST_ITEMS = 12
CONTEXT_CHARS = 1400
DEFAULT_STEP_TOOL_BUDGET = 200


def _step_summary(result: Any) -> str:
    """One bounded digest line per step, so the parent never grows with artifacts."""
    text = str(result or "").strip()
    if not text:
        return ""
    data = _extract_json(text)
    if isinstance(data, dict):
        for key in ("summary", "摘要", "结果摘要", "result"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                text = value.strip()
                break
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    joined = " ".join(lines[:3])
    return joined[:SUMMARY_CHARS]


def _digest(pipeline: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    for step in pipeline.get("steps") or []:
        if step.get("status") == "done" or step.get("summary"):
            items.append({
                "id": step["id"],
                "title": step["title"],
                "status": step["status"],
                "summary": str(step.get("summary") or "")[:SUMMARY_CHARS],
            })
    return items[-DIGEST_ITEMS:]


def _parent_context(pipeline: dict[str, Any], step: dict[str, Any]) -> str:
    """Give each child the goal and the others' one-liners, never their artifacts."""
    goal = str(pipeline.get("goal") or pipeline.get("title") or "").strip()
    done = [
        item for item in _digest(pipeline)
        if item["id"] != step["id"] and item["status"] == "done"
    ]
    lines = [f"【流水线目标】{goal}"]
    if done:
        lines.append("【已完成】")
        for item in done[-6:]:
            summary = item["summary"] or item["title"]
            lines.append(f"- {item['id']}: {summary[:160]}")
    lines.append(
        f"【本步边界】只完成“{step['title']}”；不要重新阅读已完成步骤的产物，"
        "不要做相邻需求；结束时用 3–5 行说明改了什么、证据是什么。"
    )
    text = "\n".join(lines)
    return text[:CONTEXT_CHARS] + "\n\n"


def _tool_budget(pipeline: dict[str, Any]) -> int:
    value = pipeline.get("max_step_tool_calls")
    if value is None:
        return DEFAULT_STEP_TOOL_BUDGET
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return DEFAULT_STEP_TOOL_BUDGET


def _tool_budget_mode(pipeline: dict[str, Any]) -> str:
    value = pipeline.get("tool_budget_mode")
    if value is None:
        # Missing fields on old Pipeline records must not restore hard stops.
        return "warn"
    if value not in ("warn", "hard"):
        raise ValueError("tool_budget_mode 必须是 warn 或 hard")
    return str(value)


def _budget_error(pipeline: dict[str, Any], task: dict[str, Any]) -> tuple[int | None, str | None]:
    """Return the observed count and one overrun diagnostic for this attempt."""
    budget = _tool_budget(pipeline)
    used = (task.get("execution") or {}).get("tool_calls")
    if used is None:
        return None, None
    try:
        calls = int(used)
    except (TypeError, ValueError):
        return None, None
    if budget and calls > budget:
        # Actual Pipeline attempts carry their identity and inherit warn-by-default,
        # including records saved before tool_budget_mode existed. Keep the bare
        # helper/standalone form compatible with the historical hard diagnostic.
        if task.get("pipeline_id") or pipeline.get("id") or "tool_budget_mode" in pipeline:
            mode = _tool_budget_mode(pipeline)
        else:
            mode = "hard"
        if mode == "hard":
            return calls, f"超出工具调用预算: {calls} > {budget}，任务已截停"
        return calls, f"超出工具调用预算: {calls} > {budget}，告警模式继续执行"
    return calls, None


def _supervise_tier(value: Any) -> str:
    text = str(value or "mid").strip() or "mid"
    if text not in {"high", "mid", "low"}:
        raise ValueError("supervise_tier 必须是 high、mid 或 low")
    return text


def _supervisor_prompt(pipeline: dict[str, Any], step: dict[str, Any], task: dict[str, Any]) -> str:
    goal = str(pipeline.get("goal") or pipeline.get("title") or "").strip()
    touched = _changed_paths(step.get("changes"))
    files = [str(item.get("path")) for item in (step.get("files") or []) if isinstance(item, dict)]
    listing = "、".join((touched + files)[:12]) or "（未检测到改动）"
    summary = str(step.get("summary") or "")[:300]
    result_excerpt = str(task.get("result") or "")[:500]
    return f"""你是 TB 的流水线监督者。只读判断：不要修改文件，不要执行会改变状态的命令。

流水线目标：{goal}
刚完成的步骤：{step.get('title')}（{step.get('id')}）
这一步的摘要：{summary or '（无）'}
这一步改动的文件：{listing}
结果摘录：{result_excerpt or '（无）'}

判断这一步的产出是否仍在为上面的目标服务（看改动文件是否相关、摘要是否在说目标内的事）。
最终只输出一个 JSON 对象，不要 Markdown：
{{"结论":"on_track","摘要":"不超过 120 字的判断依据"}}
结论只能是 on_track（仍在目标上）或 off_track（已偏离，需人工确认）。"""


def _supervisor_accept() -> dict[str, Any]:
    return {"type": "fields", "fields": ["结论", "摘要"]}


def _spawn_supervisor(
    pipeline: dict[str, Any], step: dict[str, Any], task: dict[str, Any], data_dir: Path
) -> dict[str, Any] | None:
    """After a write step lands, ask one cheap judge whether it stayed on goal."""
    if not pipeline.get("supervise") or step.get("mode") == "read":
        return None
    history = step.setdefault("supervision", [])
    attempt = task.get("attempt_id")
    if any(item.get("attempt_id") == attempt for item in history):
        return None
    if any(item.get("status") in {"pending", "running"} for item in history):
        return None
    prompt = _supervisor_prompt(pipeline, step, task)
    validate_task_prompt(prompt, label="supervisor prompt")
    meta: dict[str, Any] = {
        "supervise_of": {
            "pipeline_id": pipeline["id"],
            "step_id": step["id"],
            "task_id": task["id"],
            "attempt_id": attempt,
        },
        "workspace": _execution_workspace(pipeline, step),
        "accept": _supervisor_accept(),
    }
    tier = str(pipeline.get("supervise_tier") or "mid")
    created = create_task(tier, "监督：" + str(step.get("title") or step["id"])[:40], prompt, data_dir, meta=meta)
    history.append({
        "task_id": created["id"],
        "tier": tier,
        "attempt_id": attempt,
        "status": "pending",
        "requested_at": now_iso(),
    })
    return created


def _settle_supervision(task: dict[str, Any], data_dir: Path) -> bool:
    """Record the judge's verdict; it never changes a step's own acceptance."""
    spec = task.get("supervise_of")
    if not isinstance(spec, dict):
        return False
    pipeline_id = str(spec.get("pipeline_id") or "")
    step_id = str(spec.get("step_id") or "")
    if not pipeline_id or not step_id:
        return False
    with FileLock(data_dir):
        try:
            pipeline = _load_locked(pipeline_id, data_dir)
        except FileNotFoundError:
            return True
        step = _step(pipeline, step_id)
        if step is None:
            return True
        history = step.setdefault("supervision", [])
        entry = next((item for item in history if item.get("task_id") == task["id"]), None)
        if entry is None:
            entry = {"task_id": task["id"], "attempt_id": spec.get("attempt_id")}
            history.append(entry)
        data = _extract_json(str(task.get("result") or ""))
        raw = str((data or {}).get("结论") or (data or {}).get("conclusion") or "").strip().lower()
        verdict = "on_track" if raw in {"on_track", "ontrack"} else "off_track" if raw in {"off_track", "offtrack"} else "unknown"
        entry.update({
            "status": "done" if task.get("status") == "done" else "failed",
            "conclusion": verdict,
            "summary": str((data or {}).get("摘要") or (data or {}).get("summary") or "")[:200],
            "finished_at": now_iso(),
        })
        if verdict == "off_track":
            drift = pipeline.setdefault("drift", [])
            drift.append({
                "step": step_id,
                "task_id": task["id"],
                "note": entry["summary"] or "监督者判定已偏离目标",
                "at": now_iso(),
            })
        if _pause_is_requested(pipeline):
            # The supervisor was the last active attempt; pause can settle now.
            _refresh_status(pipeline)
        pipeline["updated_at"] = now_iso()
        _save(pipeline, data_dir)
    return True


def _step_scope(value: Any, step_id: str) -> list[str]:
    """Normalise optional workspace-relative path prefixes a step may touch."""
    if value in (None, "", []):
        return []
    if not isinstance(value, list) or len(value) > MAX_STEP_SCOPE:
        raise ValueError(f"{step_id} 的 scope 必须是 1–{MAX_STEP_SCOPE} 个相对路径前缀")
    prefixes: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            raise ValueError(f"{step_id} 的 scope 的每一项必须是字符串")
        text = raw.strip().replace("\\", "/")
        path = PurePosixPath(text)
        if (
            not text
            or path.is_absolute()
            or re.match(r"^[A-Za-z]:", text)
            or ".." in path.parts
            or str(path) in ("", ".")
        ):
            raise ValueError(f"{step_id} 的 scope 必须是工作目录内的相对路径前缀: {raw!r}")
        if len(text) > 240:
            raise ValueError(f"{step_id} 的 scope 路径过长")
        if text not in prefixes:
            prefixes.append(text)
    return prefixes


def _deliverables(value: Any, step_id: str) -> list[str]:
    """Normalise the files a step promises to leave in its workspace."""
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or len(value) > 12:
        raise ValueError(f"{step_id} 的 deliverables 必须是字符串数组（最多 12 项）")
    patterns: list[str] = []
    for raw in value:
        text = str(raw).strip()
        if not text:
            continue
        path = PurePosixPath(text.replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts or str(path) in ("", "."):
            raise ValueError(f"{step_id} 的交付物必须是工作目录内的相对路径: {text}")
        if len(text) > 240:
            raise ValueError(f"{step_id} 的交付物路径过长")
        patterns.append(text.replace("\\", "/"))
    return patterns


def _deliverable_files(workspace: Any, patterns: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """Expand declared patterns inside the workspace; report what is missing."""
    found: list[dict[str, Any]] = []
    missing: list[str] = []
    if not patterns:
        return found, missing
    base = Path(str(workspace or "")).expanduser()
    if not base.is_dir():
        return found, list(patterns)
    base = base.resolve()
    for pattern in patterns:
        try:
            matches = sorted(path for path in base.glob(pattern) if path.is_file())
        except (OSError, ValueError):
            missing.append(pattern)
            continue
        if not matches:
            missing.append(pattern)
            continue
        for path in matches[:50]:
            try:
                relative = str(path.resolve().relative_to(base))
            except ValueError:
                missing.append(pattern)
                continue
            found.append({"path": relative, "size": path.stat().st_size})
    return found, missing


def _artifact_reference(artifact: Any, data_dir: Path, pipeline_id: str, step_id: str) -> str:
    """Keep large upstream output out of every downstream prompt without losing it."""
    text = str(artifact or "")
    if len(text) <= MAX_INLINE_ARTIFACT_CHARS:
        return text
    path = data_dir / "artifacts" / pipeline_id / f"{step_id}.txt"
    atomic_write_text(path, text)
    return f"{path}（完整上游产物已落盘；按需读取，不要把全文复制到下游 prompt）"


def _deliverable_block(patterns: Any) -> str:
    """The executor must know the exact files acceptance will look for."""
    items = [str(item) for item in (patterns or []) if str(item).strip()]
    if not items:
        return ""
    lines = ["", "交付物（必须真实写入工作目录，路径相对工作目录，验收会逐个检查存在性）："]
    lines.extend(f"- {item}" for item in items)
    return "\n".join(lines) + "\n"


def _changed_paths(changes: Any) -> list[str]:
    if not isinstance(changes, dict):
        return []
    paths: list[str] = []
    for key in ("added", "modified", "deleted", "files"):
        values = changes.get(key)
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            continue
        for item in values:
            if isinstance(item, dict):
                item = item.get("path")
            text = str(item or "").strip()
            if text and text not in paths:
                paths.append(text)
    return paths


def _with_artifacts(
    prompt: str,
    needs: list[str],
    artifacts: dict[str, str],
    files: dict[str, list[dict[str, Any]]] | None = None,
    changes: dict[str, Any] | None = None,
) -> str:
    if not needs:
        return prompt
    blocks = ["上游产物："]
    for need in needs:
        blocks.append(f"## {need}\n{artifacts.get(need) or ''}".rstrip())
        produced = (files or {}).get(need) or []
        if produced:
            listing = "、".join(f"{item['path']}（{item['size']} 字节）" for item in produced[:12])
            blocks.append(f"交付文件：{listing}")
        touched = _changed_paths((changes or {}).get(need))
        if touched:
            blocks.append(
                "改动文件（先读这些，不要全仓搜索）：" + "、".join(touched[:12])
            )
    return "\n\n".join(blocks) + "\n\n" + prompt


def _step_allow_failure(item: dict[str, Any], step_id: str) -> bool:
    value = item.get("allow_failure", False)
    if not isinstance(value, bool):
        raise ValueError(f"{step_id} 的 allow_failure 必须是布尔值")
    return value


def is_allowed_step_failure(step: dict[str, Any]) -> bool:
    return step.get("allow_failure") is True and step.get("status") in {"failed", "rejected", "canceled"}


def _step_satisfies_dependency(step: dict[str, Any]) -> bool:
    return step.get("status") == "done" or is_allowed_step_failure(step)


def _is_blocking_failure(step: dict[str, Any]) -> bool:
    return step.get("status") in {"failed", "rejected", "canceled"} and not is_allowed_step_failure(step)


def _refresh_status(pipeline: dict[str, Any]) -> None:
    gate = pipeline.get("gate")
    if isinstance(gate, dict) and gate.get("status") == "failed":
        pipeline["status"] = "blocked"
        return
    steps = pipeline["steps"]
    statuses = {step["status"] for step in steps}
    if all(_step_satisfies_dependency(step) for step in steps):
        pipeline["status"] = "done"
    elif "input_blocked" in statuses or any(_is_blocking_failure(step) for step in steps):
        pipeline["status"] = "blocked"
    elif "needs_input" in statuses and not statuses & {"queued", "running"}:
        pipeline["status"] = "waiting_input"
    elif _pause_is_requested(pipeline):
        pipeline["status"] = (
            "pausing" if any(_step_is_active(step) for step in steps) else "paused"
        )
    else:
        pipeline["status"] = "running"


def _live_status(step: dict[str, Any], data_dir: Path) -> str:
    if step.get("status") in {"done", "rejected", "failed", "canceled", "waiting"}:
        return str(step["status"])
    task_id = step.get("task_id")
    if not task_id:
        return str(step.get("status") or "waiting")
    task = find_task(str(task_id), data_dir)
    if task and task["status"] in {"running", "needs_input", "input_blocked"}:
        return task["status"]
    return str(step.get("status") or "queued")


def _step(pipeline: dict[str, Any], step_id: str) -> dict[str, Any] | None:
    for step in pipeline["steps"]:
        if step["id"] == step_id:
            return step
    return None


def find_step(pipeline: dict[str, Any], step_id: str) -> dict[str, Any] | None:
    """Return one step of a loaded pipeline, or None."""
    return _step(pipeline, step_id)


def _load_locked(pipeline_id: str, data_dir: Path) -> dict[str, Any]:
    return load_pipeline(pipeline_id, data_dir)


def _save(pipeline: dict[str, Any], data_dir: Path) -> None:
    path = pipelines_dir(data_dir) / f"{pipeline['id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_task_file(path, pipeline)


def _autostart(pipeline: dict[str, Any], data_dir: Path) -> None:
    from tb.worker import maybe_autostart

    if _pause_is_requested(pipeline):
        return
    tier = next(
        (_step_tier(step) for step in pipeline["steps"] if step.get("status") == "queued"),
        None,
    )
    if tier is None:
        return
    try:
        # One Worker consumes the single queue; the tier is only for model selection.
        maybe_autostart(tier, data_dir)
    except (OSError, ValueError):
        return
