from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

APP_NAME = "tb"
DATA_DIR = Path(os.environ.get("TB_DATA_DIR", Path.home() / ".tb"))
CONFIG_PATH = DATA_DIR / "config.yaml"
# high/mid/low are model tiers, not physical queues and not priorities.  QUEUES
# stays as an alias because existing callers import it while the codebase
# finishes the tier rename.
TIERS = ("high", "mid", "low")
QUEUES = TIERS
STATUSES = ("pending", "running", "done", "failed", "canceled", "needs_input", "input_blocked")


def _task_file(task_id: str, status: str, data_dir: Path | str) -> Path:
    return Path(data_dir) / "tasks" / status / f"{task_id}.json"


def task_path(task_id: str, status: str, data_dir: Path | str = DATA_DIR, *legacy: Any) -> Path:
    """Return the single task file path: ``tasks/<status>/<task_id>.json``.

    The legacy ``task_path(task_id, queue, status, data_dir)`` form is still
    accepted because it appears in older callers and tests.  The queue segment
    is ignored: a task is stored by status only.
    """
    if legacy:
        if len(legacy) != 1:
            raise TypeError("task_path() takes at most 4 arguments")
        # task_path(task_id, queue, status, data_dir)
        queue, status, data_dir = status, str(data_dir), legacy[0]
        if queue not in TIERS:
            raise ValueError(f"unknown queue: {queue}")
    elif isinstance(data_dir, str) and data_dir in STATUSES:
        # task_path(task_id, queue, status) with the default data_dir.
        queue, status, data_dir = status, data_dir, DATA_DIR
        if queue not in TIERS:
            raise ValueError(f"unknown queue: {queue}")
    if status not in STATUSES:
        raise ValueError(f"unknown status: {status}")
    return _task_file(task_id, status, data_dir)


def _write_migrated_task(path: Path, task: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(task, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def migrate_legacy_queues(data_dir: Path | str = DATA_DIR) -> int:
    """Move ``queues/<queue>/<status>`` tasks into ``tasks/<status>``.

    The old queue directory (or the task's own ``queue`` value) becomes the
    task's model ``tier``; the legacy ``queue`` field is removed.  Existing
    target files are never overwritten.  Empty legacy directories are pruned,
    so a successful migration removes ``queues/`` entirely.  Returns the
    number of task files moved.
    """
    data_dir = Path(data_dir)
    legacy = data_dir / "queues"
    if not legacy.is_dir():
        return 0

    moved = 0
    for queue in TIERS:
        queue_dir = legacy / queue
        if not queue_dir.is_dir():
            continue
        for status in STATUSES:
            status_dir = queue_dir / status
            if not status_dir.is_dir():
                continue
            for old_path in sorted(status_dir.glob("*.json")):
                task_id = old_path.stem
                try:
                    task = json.loads(old_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    # Leave unreadable legacy data where it is; a later
                    # `tb migrate` can report the conflict.
                    continue
                if not isinstance(task, dict):
                    continue
                task_id = str(task.get("id") or task_id)
                if not task.get("id"):
                    task["id"] = task_id
                target = _task_file(task_id, status, data_dir)
                if target.exists():
                    # Do not merge over a newer task.  Keep the legacy file
                    # (and its directory) so no data is silently lost.
                    continue
                old_queue = task.get("queue")
                if old_queue in TIERS:
                    tier = old_queue
                elif task.get("tier") in TIERS:
                    tier = task["tier"]
                else:
                    tier = queue
                task.pop("queue", None)
                task["tier"] = tier
                task["status"] = status
                _write_migrated_task(target, task)
                try:
                    old_path.unlink()
                except FileNotFoundError:
                    pass
                moved += 1
            if not any(status_dir.iterdir()):
                status_dir.rmdir()
        if not any(queue_dir.iterdir()):
            queue_dir.rmdir()
    if not any(legacy.iterdir()):
        legacy.rmdir()
    return moved


def ensure_layout(data_dir: Path = DATA_DIR) -> Path:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    # Migrate before creating the new tree so legacy tasks are visible to the
    # very first store call in this process.
    migrate_legacy_queues(data_dir)
    for status in STATUSES:
        (data_dir / "tasks" / status).mkdir(parents=True, exist_ok=True)
    (data_dir / "workers").mkdir(parents=True, exist_ok=True)
    (data_dir / "logs").mkdir(parents=True, exist_ok=True)
    (data_dir / "pipelines").mkdir(parents=True, exist_ok=True)
    return data_dir


def _worker_path_dir(tier_or_data_dir: str | Path | None, data_dir: Path) -> Path:
    """Resolve a data directory while tolerating a legacy tier argument."""
    if isinstance(tier_or_data_dir, Path):
        return tier_or_data_dir
    if isinstance(tier_or_data_dir, str) and tier_or_data_dir not in TIERS:
        return Path(tier_or_data_dir)
    return Path(data_dir)


def worker_state_path(
    tier_or_data_dir: str | Path | None = None,
    data_dir: Path = DATA_DIR,
) -> Path:
    """One process, one state file; tiers never get their own worker."""
    directory = _worker_path_dir(tier_or_data_dir, data_dir)
    return directory / "workers" / "worker.state.json"


def worker_pid_path(
    tier_or_data_dir: str | Path | None = None,
    data_dir: Path = DATA_DIR,
) -> Path:
    """One process, one pid file; tiers never get their own worker."""
    directory = _worker_path_dir(tier_or_data_dir, data_dir)
    return directory / "workers" / "worker.pid"


def worker_log_path(
    tier_or_data_dir: str | Path | None = None,
    data_dir: Path = DATA_DIR,
) -> Path:
    directory = _worker_path_dir(tier_or_data_dir, data_dir)
    return directory / "logs" / "worker.log"


def pipelines_dir(data_dir: Path = DATA_DIR) -> Path:
    return data_dir / "pipelines"
