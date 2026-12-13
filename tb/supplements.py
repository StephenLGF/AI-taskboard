"""Append-only storage for supplement-channel records.

A supplement belongs to one plan and is stored in the plan directory as
``supplement.jsonl``.  Every line is one complete, immutable snapshot with
exactly these fields::

    id, plan_id, step_id, kind, content, status, created_at, consumed_at

Status changes are appended as a new snapshot with the same id.  ``list()`` and
``dedupe()`` collapse snapshots by ``(plan_id, id)``, keeping the last one.
Writers take an exclusive advisory lock on ``supplement.jsonl.lock``.  Readers
ignore malformed or incomplete lines, so a crash can never make the channel
unreadable.
"""

from __future__ import annotations

import builtins
import json
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from tb import guardrails

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - exercised on Windows
    fcntl = None  # type: ignore[assignment]

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover - exercised on POSIX
    msvcrt = None  # type: ignore[assignment]


SUPPLEMENT_FILENAME = "supplement.jsonl"
LOCK_FILENAME = SUPPLEMENT_FILENAME + ".lock"
FIELDS = ("id", "plan_id", "step_id", "kind", "content", "status", "created_at", "consumed_at")
__all__ = ["append", "dedupe", "list", "mark_consumed", "supplement_path"]
KINDS = frozenset({"note", "question", "answer"})
STATUSES = frozenset({"open", "answered", "consumed", "expired"})
TERMINAL_STATUSES = frozenset({"consumed", "expired"})
_TRANSITIONS = {
    "open": frozenset({"answered", "consumed", "expired"}),
    "answered": frozenset({"consumed", "expired"}),
    "consumed": frozenset(),
    "expired": frozenset(),
}
_UNSET = object()

_LOCAL_LOCKS: dict[str, threading.Lock] = {}
_LOCAL_LOCKS_GUARD = threading.Lock()


def supplement_path(plan_dir: str | Path) -> Path:
    """Return the channel file for a plan directory (without creating it)."""
    return Path(plan_dir).expanduser() / SUPPLEMENT_FILENAME


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _timestamp(value: str | datetime | None, field: str) -> str:
    if value is None:
        return _now_iso()
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).isoformat(timespec="seconds")
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须是非空 ISO 8601 时间字符串")
    text = value.strip()
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} 必须是 ISO 8601 时间字符串") from exc
    return text


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须是非空字符串")
    return value


def _validate_record(value: Any) -> dict[str, Any] | None:
    """Return a canonical eight-field record, or None for a useless line."""
    if not isinstance(value, dict) or not set(FIELDS) <= set(value):
        return None
    if not isinstance(value["id"], str) or not value["id"].strip():
        return None
    if not isinstance(value["plan_id"], str) or not value["plan_id"].strip():
        return None
    step_id = value["step_id"]
    if step_id is not None and (not isinstance(step_id, str) or not step_id.strip()):
        return None
    kind = value["kind"]
    if not isinstance(kind, str) or kind not in KINDS:
        return None
    if not isinstance(value["content"], str):
        return None
    status = value["status"]
    if not isinstance(status, str) or status not in STATUSES:
        return None
    if not isinstance(value["created_at"], str) or not value["created_at"].strip():
        return None
    consumed_at = value["consumed_at"]
    if consumed_at is not None and (not isinstance(consumed_at, str) or not consumed_at.strip()):
        return None
    if status == "consumed" and consumed_at is None:
        return None
    if status != "consumed" and consumed_at is not None:
        return None
    return {field: value[field] for field in FIELDS}


def _read_records(path: Path) -> Iterator[dict[str, Any]]:
    """Yield valid records; skip blank, truncated, non-object, or incomplete lines."""
    if not path.exists():
        return
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace") as handle:
            for raw in handle:
                line = raw.strip()
                if not line:
                    continue
                try:
                    value = json.loads(line)
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
                record = _validate_record(value)
                if record is not None:
                    yield record
    except FileNotFoundError:
        return


def _local_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _LOCAL_LOCKS_GUARD:
        lock = _LOCAL_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCAL_LOCKS[key] = lock
        return lock


@contextmanager
def _exclusive_lock(plan_dir: Path) -> Iterator[None]:
    plan_dir.mkdir(parents=True, exist_ok=True)
    lock_path = plan_dir / LOCK_FILENAME
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    local: threading.Lock | None = None
    acquired_os_lock = False
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
            acquired_os_lock = True
        elif msvcrt is not None:  # pragma: no cover - Windows
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            acquired_os_lock = True
        else:  # pragma: no cover - unusual platform
            local = _local_lock(lock_path)
            local.acquire()
        yield
    finally:
        if acquired_os_lock:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif msvcrt is not None:  # pragma: no cover - Windows
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        elif local is not None:  # pragma: no cover - unusual platform
            local.release()
        os.close(fd)


def _append_line(path: Path, record: Mapping[str, Any]) -> None:
    """Append one JSON line and flush it to disk.  Caller must hold the lock."""
    line = json.dumps({field: record[field] for field in FIELDS}, ensure_ascii=False, separators=(",", ":"))
    with path.open("a+b") as handle:
        # If a previous crash left a partial line, isolate it so this record
        # remains readable instead of being concatenated onto the bad line.
        handle.seek(0, os.SEEK_END)
        end = handle.tell()
        if end:
            handle.seek(end - 1)
            if handle.read(1) != b"\n":
                handle.write(b"\n")
        handle.write(line.encode("utf-8") + b"\n")
        handle.flush()
        os.fsync(handle.fileno())


def _build_record(
    *,
    plan_id: str,
    step_id: str | None,
    kind: str,
    content: str,
    record_id: str,
    status: str,
    created_at: str | datetime | None,
    consumed_at: str | datetime | None,
    now: str,
) -> dict[str, Any]:
    plan = _identifier(plan_id, "plan_id")
    step = None if step_id is None else _identifier(step_id, "step_id")
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError("kind 必须是 note、question 或 answer")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("content 必须是非空字符串")
    # Every write path (planner, CLI, executor) funnels through here, so a
    # credential cannot reach supplement.jsonl before being scrubbed.
    content = guardrails.redact_payload(content)
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError("status 必须是 open、answered、consumed 或 expired")
    created = _timestamp(created_at, "created_at")
    if status == "consumed":
        consumed = _timestamp(consumed_at, "consumed_at") if consumed_at is not None else now
    else:
        if consumed_at is not None:
            raise ValueError("只有 consumed 状态可以设置 consumed_at")
        consumed = None
    return {
        "id": _identifier(record_id, "id"),
        "plan_id": plan,
        "step_id": step,
        "kind": kind,
        "content": content,
        "status": status,
        "created_at": created,
        "consumed_at": consumed,
    }


def append(
    plan_dir: str | Path,
    plan_id: str,
    step_id: str | None = None,
    kind: str | None = None,
    content: str | None = None,
    *,
    id: str | None = None,
    status: str = "open",
    created_at: str | datetime | None = None,
    consumed_at: str | datetime | None = None,
) -> dict[str, Any]:
    """Append a note, question, or answer.

    ``id`` is generated when omitted.  Repeating the same id with the same
    immutable payload is idempotent; the same id with a different payload is
    rejected.  A status transition for an existing id is written as a new
    snapshot.  Returns the canonical record that is now current.
    """
    now = _now_iso()
    record = _build_record(
        plan_id=plan_id,
        step_id=step_id,
        kind=kind if kind is not None else "",
        content=content if content is not None else "",
        record_id=id if id is not None else f"sup-{uuid.uuid4().hex}",
        status=status,
        created_at=created_at,
        consumed_at=consumed_at,
        now=now,
    )
    path = supplement_path(plan_dir)
    with _exclusive_lock(path.parent):
        existing = next(
            (
                item
                for item in dedupe(_read_records(path))
                if item["plan_id"] == record["plan_id"] and item["id"] == record["id"]
            ),
            None,
        )
        if existing is None:
            _append_line(path, record)
            return record
        if any(existing[field] != record[field] for field in ("step_id", "kind", "content")):
            raise ValueError(f"记录 {record['id']} 已存在且载荷不同")
        if existing["status"] == record["status"]:
            return existing
        if record["status"] not in _TRANSITIONS[existing["status"]]:
            raise ValueError(f"记录 {record['id']} 不能从 {existing['status']} 变为 {record['status']}")
        record["created_at"] = existing["created_at"]
        _append_line(path, record)
        return record


def dedupe(records: Iterable[Mapping[str, Any]] | str | os.PathLike[str]) -> builtins.list[dict[str, Any]]:
    """Collapse snapshots by ``(plan_id, id)``; later snapshots win.

    Accepts an iterable of records, or a plan directory (in which case
    ``supplement.jsonl`` is read first).  A terminal (``consumed``/``expired``)
    record is never regressed or switched by a later snapshot.  The first-seen
    order is preserved.  Invalid mappings are ignored so this can also be
    applied to raw output from ``list(deduplicated=False)``.
    """
    if isinstance(records, (str, os.PathLike)):
        records = _read_records(supplement_path(Path(records)))
    collapsed: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in records:
        if not isinstance(raw, Mapping):
            continue
        record = _validate_record(dict(raw))
        if record is None:
            continue
        key = (record["plan_id"], record["id"])
        if key not in collapsed:
            collapsed[key] = record
            continue
        prior = collapsed[key]
        merged = dict(record)
        if prior["status"] in TERMINAL_STATUSES and record["status"] != prior["status"]:
            # A terminal record is final: no late snapshot may resurrect or
            # switch it to the other terminal state.
            merged["status"] = prior["status"]
            merged["consumed_at"] = prior["consumed_at"]
        elif merged.get("consumed_at") is None and prior.get("consumed_at"):
            merged["consumed_at"] = prior["consumed_at"]
        collapsed[key] = merged
    return builtins.list(collapsed.values())


def list(
    plan_dir: str | Path,
    *,
    plan_id: str | None = None,
    step_id: Any = _UNSET,
    kind: str | None = None,
    status: str | None = None,
    deduplicated: bool = True,
) -> builtins.list[dict[str, Any]]:
    """Read records, tolerating malformed lines.

    By default status snapshots are collapsed and filters apply to the current
    record.  With ``deduplicated=False`` the raw valid snapshots are returned;
    useful for auditing or feeding :func:`dedupe`.
    """
    if kind is not None and (not isinstance(kind, str) or kind not in KINDS):
        raise ValueError("kind 必须是 note、question 或 answer")
    if status is not None and (not isinstance(status, str) or status not in STATUSES):
        raise ValueError("status 必须是 open、answered、consumed 或 expired")
    path = supplement_path(plan_dir)
    records = dedupe(_read_records(path)) if deduplicated else builtins.list(_read_records(path))
    result: builtins.list[dict[str, Any]] = []
    for record in records:
        if plan_id is not None and record["plan_id"] != plan_id:
            continue
        if step_id is not _UNSET and record["step_id"] != step_id:
            continue
        if kind is not None and record["kind"] != kind:
            continue
        if status is not None and record["status"] != status:
            continue
        result.append(dict(record))
    return result


def mark_consumed(
    plan_dir: str | Path,
    record_id: str,
    *,
    plan_id: str | None = None,
    consumed_at: str | datetime | None = None,
) -> dict[str, Any]:
    """Mark a record consumed by appending a new snapshot.

    Idempotent when the record is already consumed.  Missing records raise
    ``KeyError``; expired records are terminal and raise ``ValueError``.
    """
    record_id = _identifier(record_id, "record_id")
    path = supplement_path(plan_dir)
    with _exclusive_lock(path.parent):
        current = dedupe(_read_records(path))
        match = next(
            (
                item
                for item in current
                if item["id"] == record_id and (plan_id is None or item["plan_id"] == plan_id)
            ),
            None,
        )
        if match is None:
            raise KeyError(f"补充记录不存在: {record_id}")
        if match["status"] == "consumed":
            return match
        if match["status"] == "expired":
            raise ValueError(f"记录 {record_id} 已过期，不能消费")
        updated = dict(match)
        updated["status"] = "consumed"
        updated["consumed_at"] = _timestamp(consumed_at, "consumed_at")
        _append_line(path, updated)
        return updated
