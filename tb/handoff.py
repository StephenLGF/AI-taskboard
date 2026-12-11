"""Executor-independent listing, claiming, and submission of TB tasks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tb.paths import DATA_DIR, QUEUES, ensure_layout
from tb.pipeline import check_accept, on_task_settled
from tb.store import (
    FileLock,
    claim_next,
    fail_task as store_fail_task,
    iter_tasks,
    record_submission,
    settle_submission,
)


def _default_accept() -> dict[str, Any]:
    return {"type": "text"}


def _public_task(task: dict[str, Any]) -> dict[str, Any]:
    public = {key: value for key, value in task.items() if not key.startswith("_")}
    public.setdefault("accept", _default_accept())
    return public


def available_tasks(queue: str | None = None, data_dir: Path = DATA_DIR) -> list[dict[str, Any]]:
    """Take a consistent snapshot of pending tasks without claiming them."""
    if queue is not None and queue not in QUEUES:
        raise ValueError(f"unknown queue: {queue}")
    ensure_layout(data_dir)
    with FileLock(data_dir):
        return [
            _public_task(task)
            for task in iter_tasks(data_dir, queue=queue, status="pending")
        ]


def claim_task(
    queue: str | None,
    agent: str,
    data_dir: Path = DATA_DIR,
) -> dict[str, Any] | None:
    """Atomically claim a manual or ordinary pending task for an external agent."""
    agent = agent.strip()
    if not agent:
        raise ValueError("--agent 不能为空")
    task = claim_next(queue, agent, data_dir, external=True)
    return _public_task(task) if task is not None else None


def submit_task(
    task_id: str,
    attempt_id: str,
    artifact: str,
    result: str | None = None,
    data_dir: Path = DATA_DIR,
) -> dict[str, Any]:
    """Save an artifact location, independently accept it, then settle Pipeline state."""
    if not attempt_id:
        raise ValueError("--attempt 不能为空")
    if not artifact.strip():
        raise ValueError("--artifact 不能为空")
    # An artifact location is also a useful minimal result for the default text
    # acceptance. Callers that need contains/fields/command input can override it.
    result = artifact if result is None else result
    task = record_submission(
        task_id,
        artifact,
        result,
        data_dir,
        attempt_id=attempt_id,
    )
    accept = task.get("accept") or _default_accept()
    if not isinstance(accept, dict):
        raise ValueError("task accept 必须是对象")
    acceptance_error = check_accept(
        accept,
        result,
        default_cwd=task.get("workspace"),
    )
    settled = settle_submission(
        task_id,
        artifact,
        result,
        acceptance_error,
        data_dir,
        attempt_id=attempt_id,
    )
    on_task_settled(task_id, data_dir)
    return _public_task(settled)


def fail_submission(
    task_id: str,
    attempt_id: str,
    error: str,
    data_dir: Path = DATA_DIR,
) -> dict[str, Any]:
    """Explicitly fail the current external attempt and settle its Pipeline step."""
    if not attempt_id:
        raise ValueError("--attempt 不能为空")
    if not error.strip():
        raise ValueError("--error 不能为空")
    task = store_fail_task(task_id, error, data_dir, attempt_id=attempt_id)
    on_task_settled(task_id, data_dir)
    return _public_task(task)
