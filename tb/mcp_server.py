"""Thin, zero-dependency stdio MCP server exposing TB parent-child delegation.

Speaks newline-delimited JSON-RPC 2.0 on stdin/stdout (MCP stdio transport).
All diagnostics go to stderr so stdout remains strictly protocol frames.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import time
from pathlib import Path
from typing import Any, TextIO

from tb import __version__
from tb.cli import (
    DEFAULT_MAX_RESULT_CHARS,
    _best_effort_cancel,
    _ensure_result_path,
    _parent_lineage,
    _parked,
    _task_payload,
    _terminal,
    _truncate_inline,
)
from tb.config import TASK_EXECUTORS
from tb.paths import DATA_DIR, TIERS, ensure_layout
from tb.pipeline import load_pipeline, submit_pipeline
from tb.store import (
    TaskStateConflict,
    enqueue_task,
    find_task,
    task_artifact_index_path,
    task_artifact_path,
)
from tb.worker import maybe_autostart

DEFAULT_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_EXPLORE_TOOL_CALLS = 40
DEFAULT_EXPLORE_TIMEOUT = 600

_TEXT_OR_LIST = {
    "anyOf": [
        {"type": "string"},
        {"type": "array", "items": {"type": "string"}},
    ]
}
PARENT_CONTEXT_SCHEMA = {
    "description": (
        "A short legacy string or a structured parent brief. Structured fields are goal, boundaries, "
        "decisions, open_questions, and artifacts (relative accepted-artifact references). The injected "
        "brief is redacted and bounded to 400 characters."
    ),
    "anyOf": [
        {"type": "string"},
        {
            "type": "object",
            "properties": {
                "goal": {"type": "string"},
                "boundaries": _TEXT_OR_LIST,
                "scope": _TEXT_OR_LIST,
                "decisions": _TEXT_OR_LIST,
                "open_questions": _TEXT_OR_LIST,
                "open": _TEXT_OR_LIST,
                "artifacts": _TEXT_OR_LIST,
                "accepted_artifacts": _TEXT_OR_LIST,
                "artifact_refs": _TEXT_OR_LIST,
            },
            "additionalProperties": False,
        },
    ],
}

SERVER_INSTRUCTIONS = (
    "TB delegates heavy sub-tasks to cheaper models while keeping the parent context clean. "
    "For tb_explore and tb_delegate, pass a short parent_context string or a structured brief with "
    "goal, boundaries, decisions, open_questions, and relative accepted-artifact references. "
    "Keep the child prompt self-contained; TB redacts and bounds the injected brief to 400 characters. "
    "Call tb_search_artifacts first to reuse recent task findings before delegating. "
    "Keep single-file reads and quick greps local; use tb_explore (read-only, low tier) for "
    "multi-file investigations, tb_delegate for test runs or scoped edits with accept_command, "
    "tb_wait for parallel async fan-in, and tb_pipeline for multi-step changes with a gate. "
    "Every settled task is automatically persisted to result_path."
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "tb_explore",
        "description": (
            "Delegate a read-only multi-file codebase investigation or log/config audit to a cheap TB worker "
            f"(defaults: tier=low, readonly=true, max_tool_calls={DEFAULT_EXPLORE_TOOL_CALLS}, "
            f"timeout={DEFAULT_EXPLORE_TIMEOUT}s). Always persists full output to result_path "
            "and returns a bounded summary + usage. Set async=true to enqueue for parallel fan-out."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["title", "prompt", "workspace"],
            "properties": {
                "title": {"type": "string", "description": "Short task title."},
                "prompt": {
                    "type": "string",
                    "description": "Self-contained investigation question (<= 4000 chars); ask for concise bullets + file:line.",
                },
                "workspace": {"type": "string", "description": "Existing repository/directory path."},
                "parent_context": PARENT_CONTEXT_SCHEMA,
                "tier": {"type": "string", "enum": list(TIERS), "default": "low"},
                "max_tool_calls": {"type": "integer", "minimum": 0, "default": DEFAULT_EXPLORE_TOOL_CALLS},
                "timeout": {"type": "number", "exclusiveMinimum": 0, "default": DEFAULT_EXPLORE_TIMEOUT},
                "max_result_chars": {"type": "integer", "minimum": 0, "default": DEFAULT_MAX_RESULT_CHARS},
                "async": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, enqueue and return task_id immediately instead of waiting.",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "tb_delegate",
        "description": (
            "Delegate a single verifiable task (test run, build check, or scoped small edit) to TB. "
            "Supports independent accept_command verification, readonly enforcement, tool budgets, "
            "and sync or async execution. Full output is always persisted to result_path."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["title", "prompt", "workspace"],
            "properties": {
                "title": {"type": "string", "description": "Short task title."},
                "prompt": {"type": "string", "description": "Self-contained task specification (<= 4000 chars)."},
                "workspace": {"type": "string", "description": "Existing working directory path."},
                "parent_context": PARENT_CONTEXT_SCHEMA,
                "tier": {"type": "string", "enum": list(TIERS), "default": "mid"},
                "accept_command": {
                    "type": "string",
                    "description": "Independent acceptance command (parsed with shlex, run without a shell).",
                },
                "readonly": {"type": "boolean", "default": False},
                "max_tool_calls": {"type": "integer", "minimum": 0},
                "executor": {"type": "string", "enum": list(TASK_EXECUTORS)},
                "timeout": {"type": "number", "exclusiveMinimum": 0, "default": 600},
                "max_result_chars": {"type": "integer", "minimum": 0, "default": DEFAULT_MAX_RESULT_CHARS},
                "async": {"type": "boolean", "default": False},
                "cancel_on_timeout": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "tb_wait",
        "description": (
            "Wait for one or more async TB task IDs to finish (or any one with any=true). "
            "Returns bounded results, result_path, model, tool_calls, and token usage."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["task_ids"],
            "properties": {
                "task_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": "One or more TB task IDs to wait for.",
                },
                "any": {"type": "boolean", "default": False, "description": "Return as soon as any task settles."},
                "timeout": {"type": "number", "exclusiveMinimum": 0, "default": 600},
                "max_result_chars": {"type": "integer", "minimum": 0, "default": DEFAULT_MAX_RESULT_CHARS},
                "cancel_on_timeout": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "tb_pipeline",
        "description": (
            "Submit a multi-step TB pipeline (inline spec object or spec_file path) and optionally wait "
            "for completion, or wait on an existing pipeline_id. Returns status, gate verdict, and step summaries."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "pipeline_id": {"type": "string", "description": "Existing pipeline ID to wait on or inspect."},
                "spec": {"type": "object", "description": "Inline pipeline JSON specification to submit."},
                "spec_file": {"type": "string", "description": "Path to a pipeline JSON specification file."},
                "wait": {"type": "boolean", "default": True, "description": "Block until pipeline finishes or parks."},
                "timeout": {"type": "number", "exclusiveMinimum": 0, "default": 1800},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "tb_search_artifacts",
        "description": (
            "Search TB's persisted task knowledge index (INDEX.md in knowledge_dir) by keyword/workspace, "
            "or read a specific task_id's full persisted Markdown note. Check here before re-running research."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Case-insensitive keywords to match (space-separated AND)."},
                "task_id": {"type": "string", "description": "Read a specific task's persisted note directly."},
                "workspace": {"type": "string", "description": "Optional workspace path substring filter."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 15},
                "max_chars": {"type": "integer", "minimum": 0, "default": DEFAULT_MAX_RESULT_CHARS},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    },
]


def _check_nested_sync_guard() -> None:
    parent_id = os.environ.get("TB_TASK_ID", "").strip()
    if parent_id and os.environ.get("TB_ALLOW_NESTED_RUN") != "1":
        raise ValueError(
            f"检测到当前处于子任务上下文（TB_TASK_ID={parent_id}），默认禁止同步阻塞委派以防递归死锁；"
            "请改用 async=true 或设置 TB_ALLOW_NESTED_RUN=1"
        )


def _validate_positive_number(value: Any, name: str, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数字")
    parsed = float(value)
    if parsed <= 0:
        raise ValueError(f"{name} 必须大于 0")
    return parsed


def _validate_non_negative_int(value: Any, name: str, default: int | None) -> int | None:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 必须是整数")
    if value < 0:
        raise ValueError(f"{name} 不能小于 0")
    return value


def _wait_tasks_sync(
    task_ids: list[str],
    data_dir: Path,
    *,
    timeout: float,
    wait_any: bool = False,
    max_result_chars: int = DEFAULT_MAX_RESULT_CHARS,
    cancel_on_timeout: bool = False,
) -> tuple[dict[str, Any], bool]:
    single = len(task_ids) == 1
    deadline = time.monotonic() + timeout
    while True:
        found: dict[str, dict[str, Any]] = {}
        missing: list[str] = []
        for tid in task_ids:
            rec = find_task(tid, data_dir)
            if rec is None:
                missing.append(tid)
            else:
                found[tid] = rec
        if missing:
            if single:
                return {
                    "id": missing[0],
                    "status": "not_found",
                    "error": f"任务不存在: {missing[0]}",
                }, True
            return {
                "status": "not_found",
                "missing": missing,
                "error": f"任务不存在: {', '.join(missing)}",
            }, True

        settled_ids = [tid for tid in task_ids if _terminal(found[tid]) or _parked(found[tid])]
        pending_ids = [tid for tid in task_ids if tid not in settled_ids]

        if (wait_any and settled_ids) or not pending_ids:
            if single:
                payload = _task_payload(found[task_ids[0]], data_dir, max_result_chars=max_result_chars)
                return payload, payload.get("status") != "done"
            payloads = [
                _task_payload(found[tid], data_dir, max_result_chars=max_result_chars)
                for tid in (settled_ids if wait_any else task_ids)
            ]
            all_done = bool(payloads) and all(item.get("status") == "done" for item in payloads)
            overall = "done" if all_done else ("partial" if wait_any else "failed")
            return {"status": overall, "tasks": payloads, "pending": pending_ids}, not all_done

        if time.monotonic() > deadline:
            canceled_ids: list[str] = []
            if cancel_on_timeout:
                for tid in pending_ids:
                    if _best_effort_cancel(tid, data_dir):
                        canceled_ids.append(tid)
            if single:
                tid = task_ids[0]
                return {
                    "id": tid,
                    "status": "timeout",
                    "task_status": found[tid].get("status"),
                    "canceled": tid in canceled_ids,
                    "error": f"等待超时（{timeout:g} 秒），任务仍在 {found[tid].get('status')}",
                }, True
            done_payloads = [
                _task_payload(found[tid], data_dir, max_result_chars=max_result_chars)
                for tid in settled_ids
            ]
            return {
                "status": "timeout",
                "tasks": done_payloads,
                "pending": pending_ids,
                "canceled": canceled_ids,
                "error": f"等待超时（{timeout:g} 秒），仍有 {len(pending_ids)} 个任务未完成",
            }, True
        time.sleep(0.5)


def _enqueue_and_maybe_wait(
    arguments: dict[str, Any],
    data_dir: Path,
    *,
    default_tier: str,
    force_readonly: bool = False,
    default_max_tool_calls: int | None = None,
    default_timeout: float = 600.0,
) -> tuple[dict[str, Any], bool]:
    title = str(arguments.get("title") or "").strip()
    prompt = str(arguments.get("prompt") or "").strip()
    if not title:
        raise ValueError("title 不能为空")
    if not prompt:
        raise ValueError("prompt 不能为空")
    tier = str(arguments.get("tier") or default_tier)
    if tier not in TIERS:
        raise ValueError(f"tier 必须是 {', '.join(TIERS)}")
    raw_ws = arguments.get("workspace")
    if not isinstance(raw_ws, str) or not raw_ws.strip():
        raise ValueError("workspace 不能为空")
    workspace = Path(raw_ws).expanduser().resolve()
    if not workspace.is_dir():
        raise ValueError(f"workspace 不存在: {workspace}")

    is_async = bool(arguments.get("async", False))
    if not is_async:
        _check_nested_sync_guard()

    timeout = _validate_positive_number(arguments.get("timeout"), "timeout", default_timeout)
    max_tool_calls = _validate_non_negative_int(
        arguments.get("max_tool_calls"), "max_tool_calls", default_max_tool_calls
    )
    max_result_chars = _validate_non_negative_int(
        arguments.get("max_result_chars"), "max_result_chars", DEFAULT_MAX_RESULT_CHARS
    )
    assert max_result_chars is not None
    cancel_on_timeout = bool(arguments.get("cancel_on_timeout", True))
    readonly = True if force_readonly else bool(arguments.get("readonly", False))

    meta: dict[str, Any] = {"workspace": str(workspace), "timeout_seconds": timeout}
    if readonly:
        meta["readonly"] = True
    if max_tool_calls is not None:
        meta["max_tool_calls"] = max_tool_calls
    executor = arguments.get("executor")
    if executor is not None:
        if str(executor) not in TASK_EXECUTORS:
            raise ValueError(f"executor 必须是 {', '.join(TASK_EXECUTORS)}")
        meta["executor"] = str(executor)
    accept_command = arguments.get("accept_command")
    if accept_command is not None and str(accept_command).strip():
        accept_argv = shlex.split(str(accept_command))
        if not accept_argv:
            raise ValueError("accept_command 不能为空")
        meta["accept"] = {"type": "command", "argv": accept_argv}
    meta.update(_parent_lineage(data_dir))
    parent_context = arguments.get("parent_context")
    if parent_context is not None:
        if not isinstance(parent_context, (str, dict)):
            raise ValueError("parent_context 必须是字符串或结构化摘要对象")
        meta["parent_context"] = parent_context

    task = enqueue_task(tier, title, prompt, data_dir, meta=meta)
    started = maybe_autostart(data_dir=data_dir)
    if is_async:
        payload: dict[str, Any] = {
            "id": task["id"],
            "status": task["status"],
            "tier": task["tier"],
            "title": task["title"],
            "workspace": task.get("workspace"),
            "readonly": bool(task.get("readonly")),
        }
        if task.get("max_tool_calls") is not None:
            payload["max_tool_calls"] = task.get("max_tool_calls")
        if task.get("parent_task_id"):
            payload["parent_task_id"] = task.get("parent_task_id")
            payload["depth"] = task.get("depth")
        if started is not None:
            payload["worker"] = {
                "pid": started.get("pid"),
                "running": bool(started.get("running")),
                "starting": bool(started.get("starting")),
            }
        return payload, False

    return _wait_tasks_sync(
        [str(task["id"])],
        data_dir,
        timeout=timeout + 60.0,
        max_result_chars=max_result_chars,
        cancel_on_timeout=cancel_on_timeout,
    )


def _pipeline_summary(pipeline: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    steps = []
    for step in pipeline.get("steps") or []:
        tid = step.get("task_id")
        result_path = None
        if tid:
            task_rec = find_task(str(tid), data_dir)
            if task_rec is not None:
                result_path = _ensure_result_path(task_rec, data_dir)
        steps.append({
            "id": step.get("id"),
            "title": step.get("title"),
            "status": step.get("status"),
            "task_id": tid,
            "summary": step.get("summary"),
            "result_path": result_path,
            "error": step.get("error"),
        })
    return {
        "id": pipeline.get("id"),
        "title": pipeline.get("title"),
        "status": pipeline.get("status"),
        "gate": pipeline.get("gate"),
        "steps": steps,
    }


def _handle_pipeline(arguments: dict[str, Any], data_dir: Path) -> tuple[dict[str, Any], bool]:
    pipeline_id = str(arguments.get("pipeline_id") or "").strip()
    spec = arguments.get("spec")
    spec_file = str(arguments.get("spec_file") or "").strip()
    sources = sum(bool(x) for x in (pipeline_id, spec is not None, spec_file))
    if sources != 1:
        raise ValueError("pipeline_id、spec、spec_file 必须且只能提供其中一个")

    wait = bool(arguments.get("wait", True))
    timeout = _validate_positive_number(arguments.get("timeout"), "timeout", 1800.0)
    if wait:
        _check_nested_sync_guard()

    if spec_file:
        doc = json.loads(Path(spec_file).expanduser().read_text(encoding="utf-8"))
        pipeline = submit_pipeline(doc, data_dir)
        pipeline_id = str(pipeline["id"])
    elif spec is not None:
        if not isinstance(spec, dict):
            raise ValueError("spec 必须是 JSON 对象")
        pipeline = submit_pipeline(spec, data_dir)
        pipeline_id = str(pipeline["id"])
    else:
        pipeline = load_pipeline(pipeline_id, data_dir)

    if not wait:
        return _pipeline_summary(pipeline, data_dir), False

    from tb.step_input import coordinate

    deadline = time.monotonic() + timeout
    while True:
        try:
            coordinate(data_dir, pipeline_id, autostart=True)
            pipeline = load_pipeline(pipeline_id, data_dir)
        except FileNotFoundError:
            return {
                "id": pipeline_id,
                "status": "not_found",
                "error": f"流水线不存在: {pipeline_id}",
            }, True
        status = str(pipeline.get("status") or "running")
        if status in {"done", "blocked", "waiting_input"}:
            return _pipeline_summary(pipeline, data_dir), status != "done"
        if time.monotonic() > deadline:
            return {
                "id": pipeline_id,
                "status": "timeout",
                "pipeline_status": status,
                "error": f"等待流水线超时（{timeout:g} 秒），当前状态为 {status}",
            }, True
        time.sleep(0.5)


def _handle_search_artifacts(arguments: dict[str, Any], data_dir: Path) -> tuple[dict[str, Any], bool]:
    task_id = str(arguments.get("task_id") or "").strip()
    max_chars = _validate_non_negative_int(
        arguments.get("max_chars"), "max_chars", DEFAULT_MAX_RESULT_CHARS
    )
    assert max_chars is not None

    if task_id:
        if "/" in task_id or "\\" in task_id or task_id in {".", ".."}:
            raise ValueError("无效的 task_id")
        path = task_artifact_path(task_id, data_dir)
        if not path.is_file():
            task = find_task(task_id, data_dir)
            if task is not None:
                ensured = _ensure_result_path(task, data_dir)
                if ensured:
                    path = Path(ensured)
        if not path.is_file():
            return {"task_id": task_id, "found": False, "error": f"未找到任务产物: {task_id}"}, True
        full_text = path.read_text(encoding="utf-8", errors="replace")
        content, truncated = _truncate_inline(full_text, max_chars, str(path))
        return {
            "task_id": task_id,
            "found": True,
            "path": str(path),
            "chars": len(full_text),
            "truncated": truncated,
            "content": content,
        }, False

    query = str(arguments.get("query") or "").strip()
    workspace = str(arguments.get("workspace") or "").strip().lower()
    raw_limit = arguments.get("limit", 15)
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or raw_limit < 1:
        raise ValueError("limit 必须是正整数")
    limit = min(raw_limit, 50)
    terms = [part.lower() for part in query.split() if part]

    index_path = task_artifact_index_path(data_dir)
    entries: list[dict[str, Any]] = []
    if index_path.is_file():
        lines = [
            line.strip()
            for line in index_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if line.strip().startswith("- [[")
        ]
        for line in reversed(lines):
            lower = line.lower()
            if workspace and workspace not in lower:
                continue
            end = line.find("]]")
            tid = line[4:end] if end > 4 else ""
            note_path = task_artifact_path(tid, data_dir) if tid else None
            if terms and not all(term in lower for term in terms):
                if not (note_path and note_path.is_file()):
                    continue
                body = note_path.read_text(encoding="utf-8", errors="replace").lower()
                if not all(term in body for term in terms):
                    continue
            entries.append({
                "task_id": tid,
                "entry": line,
                "path": str(note_path) if note_path and note_path.is_file() else None,
            })
            if len(entries) >= limit:
                break

    return {"index_path": str(index_path), "count": len(entries), "entries": entries}, False


def call_tool(name: str, arguments: dict[str, Any] | None, data_dir: Path = DATA_DIR) -> tuple[dict[str, Any], bool]:
    """Execute one MCP tool call and return ``(payload, is_error)``."""
    args = arguments if isinstance(arguments, dict) else {}
    ensure_layout(data_dir)
    if name == "tb_explore":
        return _enqueue_and_maybe_wait(
            args,
            data_dir,
            default_tier="low",
            force_readonly=True,
            default_max_tool_calls=DEFAULT_EXPLORE_TOOL_CALLS,
            default_timeout=DEFAULT_EXPLORE_TIMEOUT,
        )
    if name == "tb_delegate":
        return _enqueue_and_maybe_wait(
            args,
            data_dir,
            default_tier="mid",
            force_readonly=False,
            default_max_tool_calls=None,
            default_timeout=600.0,
        )
    if name == "tb_wait":
        raw_ids = args.get("task_ids")
        if not isinstance(raw_ids, list) or not raw_ids or not all(isinstance(x, str) and x.strip() for x in raw_ids):
            raise ValueError("task_ids 必须是非空字符串数组")
        timeout = _validate_positive_number(args.get("timeout"), "timeout", 600.0)
        max_result_chars = _validate_non_negative_int(
            args.get("max_result_chars"), "max_result_chars", DEFAULT_MAX_RESULT_CHARS
        )
        assert max_result_chars is not None
        return _wait_tasks_sync(
            [x.strip() for x in raw_ids],
            data_dir,
            timeout=timeout,
            wait_any=bool(args.get("any", False)),
            max_result_chars=max_result_chars,
            cancel_on_timeout=bool(args.get("cancel_on_timeout", False)),
        )
    if name == "tb_pipeline":
        return _handle_pipeline(args, data_dir)
    if name == "tb_search_artifacts":
        return _handle_search_artifacts(args, data_dir)
    raise KeyError(f"unknown tool: {name}")


def handle_message(message: dict[str, Any], data_dir: Path = DATA_DIR) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 message; return a response dict or None for notifications."""
    msg_id = message.get("id")
    is_notification = "id" not in message
    method = message.get("method")
    params = message.get("params") if isinstance(message.get("params"), dict) else {}

    if not isinstance(method, str):
        if is_notification:
            return None
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32600, "message": "Invalid Request: missing method"},
        }

    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        requested = params.get("protocolVersion")
        protocol = requested if isinstance(requested, str) and requested.strip() else DEFAULT_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": protocol,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "tb", "version": __version__},
                "instructions": SERVER_INSTRUCTIONS,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = params.get("name")
        tool_args = params.get("arguments")
        if not isinstance(tool_name, str) or not tool_name:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "Invalid params: missing tool name"},
            }
        try:
            payload, is_error = call_tool(tool_name, tool_args, data_dir)
        except KeyError as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except (ValueError, FileNotFoundError, OSError, TaskStateConflict, json.JSONDecodeError) as exc:
            payload = {"error": str(exc)}
            is_error = True
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                "isError": is_error,
            },
        }

    if is_notification:
        return None
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(
    data_dir: Path = DATA_DIR,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            response: dict[str, Any] | None = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
        else:
            if not isinstance(message, dict):
                response = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request: expected JSON object"},
                }
            else:
                response = handle_message(message, data_dir)
        if response is not None:
            out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
            out_stream.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tb mcp", description="Run the TB stdio MCP server")
    parser.add_argument(
        "--data-dir",
        help="TB data directory (default: TB_DATA_DIR or ~/.tb)",
    )
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir).expanduser().resolve() if args.data_dir else Path(
        os.environ.get("TB_DATA_DIR", DATA_DIR)
    )
    try:
        return serve_stdio(data_dir)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
