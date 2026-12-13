from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import sys
import time
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from tb import __version__
from tb.config import TASK_EXECUTORS, load_config, set_config_value
from tb.setup import run_setup
from tb.secrets import secret_status
from tb.paths import DATA_DIR, STATUSES, TIERS, ensure_layout, worker_log_path
from tb.store import TaskStateConflict, cancel_task, counts, enqueue_task, find_task, iter_tasks
from tb.worker import (
    maybe_autostart,
    run_worker_loop,
    start_worker,
    stop_worker,
    worker_status,
)

USAGE = """tb — task handoff, goal planning, and pipelines

Usage:
  tb plan submit GOAL [--workspace DIR] [--add-workspace DIR ...] [--executor EXECUTOR]
                                           (high-tier planning)
  tb plan list [--json]                    (recent planning goals and their plan status)
  tb plan show TASK_ID [--json]
  tb plan revise PIPELINE_ID [--prompt | --candidate FILE] [--apply] [--json]
                                           (增量修订；无候选时只输出待修订上下文)
  tb supplement add PLAN_ID CONTENT        (随时注入一条计划级 note)
  tb supplement list PLAN_ID [--json]      (查看 note / question / answer 状态)
  tb supplement answer PLAN_ID QUESTION_ID CONTENT
                                           (回答执行中提出的问题)
  tb pipeline submit FILE [--json]         (direct step graph; skips planning)
  tb pipeline wait ID [--timeout SECONDS] [--json]
                                           (阻塞直到流水线结束或 waiting_input，输出 gate 与各步摘要)
  tb enqueue --tier high|mid|low --title TITLE --prompt PROMPT [--file FILE]
                            [--workspace DIR] [--timeout SECONDS]
                            [--executor dsh|claude_cli] [--manual]
                            [--readonly] [--max-tool-calls N]
                            [--accept-command COMMAND] [--json]  (default tier: mid)
  tb run --tier high|mid|low --title TITLE --prompt PROMPT [--file FILE]
         [--workspace DIR] [--timeout SECONDS] [--readonly] [--max-tool-calls N]
         [--accept-command COMMAND] [--max-result-chars N]
         [--no-cancel-on-timeout] [--json]
                                           (enqueue + wait; 完整结果默认落盘，给外部 Agent 拿便宜模型结果)
  tb wait TASK_ID [TASK_ID ...] [--any] [--timeout SECONDS]
          [--max-result-chars N] [--cancel-on-timeout] [--json]
                                           (阻塞直到任务结束，支持批量等待，输出 result/result_path/error)
  tb available [--tier high|mid|low] [--json]
  tb claim [--tier high|mid|low] --agent NAME [--json]
  tb submit TASK_ID --attempt ATTEMPT_ID --artifact LOCATION [--result TEXT | --result-file FILE]
  tb fail TASK_ID --attempt ATTEMPT_ID --error TEXT
  tb status
  tb watch
  tb tasks [--tier high|mid|low] [--status STATUS] [--limit N] [--since DURATION] [--all] [--once]
                                    (single-queue timeline; default last 10m)
  tb list [worker|task] [--once]     (live, Ctrl-C to exit; --once for one shot)
  tb pipeline list|show ID [--json]|pause ID [--note TEXT]|resume ID|delete ID
  tb pipeline check ID [--json] [--ack] [--note TEXT]
                                    (核对目标/状态/检查点/信号；--ack 只记录人工核对)
  tb logs [task-id]
  tb cancel TASK_ID
  tb setup                            (可选：配置 DSH Agent Worker 的 Profile / 模型)
  tb api                              (stdin/stdout JSON；供本机插件 Host 调用)
  tb mcp [--data-dir DIR]             (stdio MCP Server；供 Codex / Claude Code / Cursor / Antigravity 挂载)
  tb worker start|stop|restart        (single Worker, arrival order; no tier)
  tb worker run                       (internal; no tier)
  tb config show
  tb config set KEY VALUE
  tb help
"""


def _data_dir() -> Path:
    return Path(os.environ.get("TB_DATA_DIR", DATA_DIR))


def cmd_supplement(argv: list[str]) -> int:
    """Run a supplement subcommand; import lazily to keep the base CLI usable."""
    try:
        from tb.supplement_cli import cmd_supplement as run

        return run(argv, _data_dir())
    except ImportError:
        print(
            "tb: supplement 通道缺少 tb/supplements.py；"
            "请先应用第 7 步的 supplement-storage.patch",
            file=sys.stderr,
        )
        return 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(USAGE, end="")
        return 0
    if argv[0] in {"-V", "--version", "version"}:
        print(f"tb {__version__}")
        return 0
    if argv[0] == "api":
        # The plugin protocol owns stdout, including parse/domain errors.
        from tb.plugin_api import main as api_main

        return api_main(argv[1:])
    if argv[0] == "mcp":
        # The MCP stdio protocol owns stdout; keep all diagnostics on stderr.
        from tb.mcp_server import main as mcp_main

        return mcp_main(argv[1:])
    if argv[0] == "queue":
        print("tb: 队列只有一条；tb queue 已由 tb tasks 取代", file=sys.stderr)
        return 2
    if argv[0] == "factory":
        print("tb: Factory 已移除；请使用 tb enqueue --title TITLE --prompt PROMPT [--tier ...] 直接入队", file=sys.stderr)
        return 2
    ensure_layout(_data_dir())
    cmd, rest = argv[0], argv[1:]
    handlers = {
        "plan": cmd_plan,
        "enqueue": cmd_enqueue,
        "available": cmd_available,
        "run": cmd_run,
        "wait": cmd_wait,
        "claim": cmd_claim,
        "submit": cmd_submit,
        "fail": cmd_fail,
        "status": cmd_status,
        "watch": cmd_watch,
        "list": cmd_list,
        "tasks": cmd_tasks,
        "pipeline": cmd_pipeline,
        "logs": cmd_logs,
        "cancel": cmd_cancel,
        "worker": cmd_worker,
        "config": cmd_config,
        "setup": cmd_setup,
        "supplement": cmd_supplement,
    }
    handler = handlers.get(cmd)
    if handler is None:
        print(f"unknown command: {cmd}\n", file=sys.stderr)
        print(USAGE, end="", file=sys.stderr)
        return 2
    try:
        return handler(rest)
    except (ValueError, FileNotFoundError, OSError, TaskStateConflict) as exc:
        print(f"tb: {exc}", file=sys.stderr)
        return 1


DEFAULT_MAX_RESULT_CHARS = 4000


def _parse_enqueue(
    argv: list[str],
    *,
    prog: str = "tb enqueue",
    allow_manual: bool = True,
    allow_run_options: bool = False,
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=prog, add_help=True)
    parser.add_argument("--tier", choices=TIERS, default="mid", help="model tier (default: mid)")
    parser.add_argument("--executor", choices=TASK_EXECUTORS, help="agent executor (default: dsh)")
    parser.add_argument("--title", required=True)
    parser.add_argument("--prompt", default="")
    parser.add_argument(
        "--parent-context",
        help="short parent summary, or a JSON object with goal/boundaries/decisions/open_questions/artifacts",
    )
    parser.add_argument("--file", dest="prompt_file", help="read prompt from a file")
    parser.add_argument("--workspace", default=os.getcwd(), help="agent working directory (default: cwd)")
    parser.add_argument("--timeout", type=float, help="execution timeout in seconds")
    if allow_manual:
        parser.add_argument("--manual", action="store_true", help="reserve this task for external claim")
    parser.add_argument(
        "--readonly",
        action="store_true",
        help="enforce read-only workspace check and restrict write tools",
    )
    parser.add_argument(
        "--max-tool-calls",
        type=int,
        help="stop execution when tool calls exceed this budget (0 = unlimited)",
    )
    parser.add_argument(
        "--accept-command",
        help="independent acceptance command, parsed with shlex and run without a shell",
    )
    if allow_run_options:
        parser.add_argument(
            "--max-result-chars",
            type=int,
            default=DEFAULT_MAX_RESULT_CHARS,
            help=(
                f"truncate inline result returned to caller (default: {DEFAULT_MAX_RESULT_CHARS}; "
                "0 = unlimited; full output is always persisted to result_path)"
            ),
        )
        parser.add_argument(
            "--no-cancel-on-timeout",
            dest="cancel_on_timeout",
            action="store_false",
            default=True,
            help="leave the background task running if wait times out",
        )
    parser.add_argument("--json", action="store_true", help="output structured JSON")
    return parser.parse_args(argv)


def _plan_of(task: dict[str, Any]) -> dict[str, Any] | None:
    plan = task.get("plan")
    return plan if isinstance(plan, dict) else None


def _plan_summary(task: dict[str, Any]) -> dict[str, Any]:
    plan = _plan_of(task) or {}
    return {
        "task_id": task.get("id"),
        "task_status": task.get("status"),
        "plan_status": plan.get("status"),
        "goal": plan.get("goal"),
        "workspace": plan.get("workspace"),
        "workspaces": plan.get("workspaces") or ([plan["workspace"]] if plan.get("workspace") else []),
        "pipeline_id": plan.get("pipeline_id"),
        "title": plan.get("title"),
        "error": plan.get("error"),
        "fallback": plan.get("fallback"),
        "attachments": plan.get("attachments", []),
    }


def cmd_plan(argv: list[str]) -> int:
    """Submit one goal to high-tier planning, or inspect existing plans."""
    usage = (
        "usage: tb plan submit GOAL [--workspace DIR] | "
        "tb plan list [--json] | tb plan show TASK_ID [--json] | "
        "tb plan revise PIPELINE_ID [--prompt | --candidate FILE] [--apply] [--json]"
    )
    if not argv or argv[0] in {"-h", "--help"}:
        print(usage, file=sys.stderr)
        return 2 if not argv else 0
    action, rest = argv[0], argv[1:]
    data_dir = _data_dir()

    if action == "submit":
        from tb.brain import submit_goal

        parser = argparse.ArgumentParser(prog="tb plan submit")
        parser.add_argument("goal", nargs="+", help="what the plan should accomplish")
        parser.add_argument("--workspace", default=os.getcwd(), help="existing directory the plan may modify (default: cwd)")
        parser.add_argument(
            "--add-workspace",
            dest="extra_workspaces",
            action="append",
            default=[],
            help="additional repository directory for multi-repo planning (repeatable)",
        )
        parser.add_argument("--executor", choices=TASK_EXECUTORS, help="planner executor (optional override)")
        args = parser.parse_args(rest)
        goal = " ".join(args.goal).strip()
        if not goal:
            raise ValueError("goal 不能为空")
        task = submit_goal(
            goal,
            args.workspace,
            data_dir,
            workspaces=args.extra_workspaces or None,
            executor=args.executor,
        )
        plan = _plan_of(task) or {}
        print(f"planning {task['id']} on {task.get('tier') or 'high'}: {plan.get('goal')}")
        print(f"workspace: {plan.get('workspace')}")
        extra = [ws for ws in (plan.get("workspaces") or []) if ws != plan.get("workspace")]
        if extra:
            print("extra_workspaces: " + ", ".join(extra))
        print("status: planning; a valid plan creates the pipeline automatically")
        return 0
    if action in {"list", "ls"}:
        parser = argparse.ArgumentParser(prog="tb plan list")
        parser.add_argument("--json", action="store_true")
        args = parser.parse_args(rest)
        plans = sorted(
            (task for task in iter_tasks(data_dir) if _plan_of(task)),
            key=lambda task: str(task.get("created_at") or ""),
            reverse=True,
        )
        if args.json:
            print(json.dumps([_plan_summary(task) for task in plans], ensure_ascii=False, indent=2))
            return 0
        if not plans:
            print("no plans yet")
            print("submit one: tb plan submit '目标'")
            return 0
        for task in plans:
            plan = _plan_of(task) or {}
            goal = str(plan.get("goal") or "").splitlines()[0]
            line = f"{task['id']}  {str(plan.get('status') or '-'):<11} {str(task['status']):<9} {goal}"
            if plan.get("pipeline_id"):
                line += f"  -> {plan['pipeline_id']}"
            if plan.get("error"):
                line += f"  ! {plan['error']}"
            print(line)
        return 0
    if action == "revise":
        from tb.pipeline import format_pipeline, load_pipeline
        from tb.plan_revision import (
            format_context,
            format_revision,
            render_revision_prompt,
            revise_pipeline,
            revision_context,
        )

        parser = argparse.ArgumentParser(prog="tb plan revise")
        parser.add_argument("pipeline_id")
        parser.add_argument("--candidate", default="", help="candidate revision JSON file")
        parser.add_argument("--prompt", action="store_true", help="print the high-tier re-planner prompt")
        parser.add_argument("--apply", action="store_true", help="replace pending work after validation")
        parser.add_argument("--json", action="store_true")
        args = parser.parse_args(rest)
        if args.prompt:
            context = revision_context(args.pipeline_id, data_dir)
            print(render_revision_prompt(context, load_pipeline(args.pipeline_id, data_dir)))
            return 0
        if not args.candidate:
            context = revision_context(args.pipeline_id, data_dir)
            if args.json:
                print(json.dumps(context, ensure_ascii=False, indent=2))
            else:
                print(format_context(context))
            return 0
        candidate = json.loads(Path(args.candidate).read_text(encoding="utf-8"))
        result = revise_pipeline(args.pipeline_id, candidate, data_dir, apply=args.apply)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        print(format_revision(result))
        print()
        print(format_pipeline(result["plan"], data_dir))
        return 0
    if action == "show":
        parser = argparse.ArgumentParser(prog="tb plan show")
        parser.add_argument("task_id")
        parser.add_argument("--json", action="store_true")
        args = parser.parse_args(rest)
        task = find_task(args.task_id, data_dir)
        if task is None:
            raise FileNotFoundError(f"task not found: {args.task_id}")
        plan = _plan_of(task)
        if plan is None:
            raise ValueError(f"task {args.task_id} 不是规划任务；用 tb logs 查看普通任务")
        if args.json:
            view = dict(task)
            if plan.get("pipeline_id"):
                try:
                    from tb.pipeline import load_pipeline

                    view["pipeline"] = load_pipeline(str(plan["pipeline_id"]), _data_dir())
                except (FileNotFoundError, OSError, ValueError):
                    pass
            print(json.dumps(view, ensure_ascii=False, indent=2))
            return 0
        print(f"task: {task['id']}")
        print(f"task_status: {task['status']}")
        print(f"plan: {plan.get('status')}")
        print(f"goal: {plan.get('goal')}")
        print(f"workspace: {plan.get('workspace')}")
        if plan.get("title"):
            print(f"title: {plan['title']}")
        summary = plan.get("supplement_summary")
        if isinstance(summary, dict) and summary.get("text"):
            print(f"补充信息: {summary['text']}")
        assumptions = plan.get("assumptions")
        if isinstance(assumptions, list) and assumptions:
            print("假设:")
            for assumption in assumptions:
                print(f"  - {assumption}")
        questions = plan.get("questions")
        if isinstance(questions, list) and questions:
            statuses: dict[str, str] = {}
            pipeline_id = plan.get("pipeline_id")
            if pipeline_id:
                try:
                    from tb import supplements as supplement_store
                    channel = _data_dir() / "supplements" / str(pipeline_id)
                    statuses = {
                        row["id"]: row["status"]
                        for row in supplement_store.list(channel, plan_id=str(pipeline_id))
                        if row.get("kind") == "question"
                    }
                except (OSError, ValueError):
                    statuses = {}
            print("待确认问题:")
            for question in questions:
                if not isinstance(question, dict):
                    continue
                step = f"[{question['step_id']}] " if question.get("step_id") else ""
                status = statuses.get(str(question.get("id")), "open")
                print(f"  - {question.get('id')} {step}{status}：{question.get('question')}")
                if question.get("reason"):
                    print(f"    原因: {question['reason']}")
                if question.get("expected_answer"):
                    print(f"    期望回答: {question['expected_answer']}")
                if question.get("default"):
                    print(f"    默认值: {question['default']}")
        if plan.get("pipeline_id"):
            print(f"pipeline: {plan['pipeline_id']}")
            try:
                from tb.pipeline import format_pipeline, load_pipeline

                print()
                print(format_pipeline(load_pipeline(str(plan["pipeline_id"]), _data_dir()), _data_dir()))
            except (FileNotFoundError, OSError, ValueError):
                pass
        if plan.get("error"):
            print(f"error: {plan['error']}")
        if plan.get("fallback"):
            print("fallback: " + json.dumps(plan["fallback"], ensure_ascii=False))
        for item in plan.get("attachments") or []:
            print(f"attachment: {item.get('name')} ({item.get('size')} bytes)")
        return 0
    print(usage, file=sys.stderr)
    return 2


def _parent_lineage(data_dir: Path) -> dict[str, Any]:
    parent_id = os.environ.get("TB_TASK_ID", "").strip()
    if not parent_id:
        return {}
    parent = find_task(parent_id, data_dir)
    depth = 1
    if isinstance(parent, dict):
        try:
            depth = int(parent.get("depth") or 0) + 1
        except (TypeError, ValueError):
            depth = 1
    return {"parent_task_id": parent_id, "depth": depth}


def _build_task_meta(args: argparse.Namespace, data_dir: Path) -> dict[str, Any]:
    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.is_dir():
        raise ValueError(f"workspace 不存在: {workspace}")
    if args.timeout is not None and args.timeout <= 0:
        raise ValueError("--timeout 必须大于 0")
    if args.max_tool_calls is not None and args.max_tool_calls < 0:
        raise ValueError("--max-tool-calls 不能小于 0")
    meta: dict[str, Any] = {"workspace": str(workspace), "timeout_seconds": args.timeout}
    if args.executor is not None:
        meta["executor"] = args.executor
    if getattr(args, "manual", False):
        meta["manual"] = True
    if args.readonly:
        meta["readonly"] = True
    if args.max_tool_calls is not None:
        meta["max_tool_calls"] = args.max_tool_calls
    if args.accept_command is not None:
        accept_argv = shlex.split(args.accept_command)
        if not accept_argv:
            raise ValueError("--accept-command 不能为空")
        meta["accept"] = {"type": "command", "argv": accept_argv}
    meta.update(_parent_lineage(data_dir))
    if args.parent_context:
        from tb.store import parse_cli_parent_context

        meta["parent_context"] = parse_cli_parent_context(args.parent_context)
    return meta


def cmd_enqueue(argv: list[str]) -> int:
    if argv and argv[0] in TIERS:
        print(
            f"tb: 位置参数 `{argv[0]}` 已移除；请使用 "
            f"tb enqueue --tier {argv[0]} --title TITLE --prompt PROMPT",
            file=sys.stderr,
        )
        return 2
    args = _parse_enqueue(argv, prog="tb enqueue", allow_manual=True)
    prompt = args.prompt
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    elif not prompt and not sys.stdin.isatty():
        prompt = sys.stdin.read()
    data_dir = _data_dir()
    meta = _build_task_meta(args, data_dir)
    task = enqueue_task(
        args.tier,
        args.title,
        prompt,
        data_dir,
        meta=meta,
    )
    started = None if args.manual else maybe_autostart(data_dir=data_dir)
    if args.json:
        payload: dict[str, Any] = {
            "id": task["id"],
            "status": task["status"],
            "tier": task["tier"],
            "title": task["title"],
            "workspace": task.get("workspace"),
            "manual": bool(task.get("manual")),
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
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    print(f"enqueued {task['id']} on {task['tier']}: {task['title']}")
    if started and started.get("running"):
        print(f"started worker pid={started.get('pid')}")
    elif started and started.get("starting"):
        print(f"starting worker pid={started.get('pid')}")
    return 0


def _terminal(task: dict[str, Any]) -> bool:
    return str(task.get("status")) in {"done", "failed", "canceled", "rejected"}


def _parked(task: dict[str, Any]) -> bool:
    return str(task.get("status")) in {"needs_input", "input_blocked"}


def _ensure_result_path(task: dict[str, Any], data_dir: Path) -> str | None:
    existing = task.get("result_path")
    if isinstance(existing, str) and existing and Path(existing).is_file():
        return existing
    if _terminal(task) or _parked(task) or task.get("result") or task.get("error"):
        from tb.store import persist_task_artifact

        return str(persist_task_artifact(task, data_dir))
    return existing if isinstance(existing, str) else None


def _truncate_inline(text: str, limit: int, result_path: str | None) -> tuple[str, bool]:
    if limit <= 0 or len(text) <= limit:
        return text, False
    omitted = len(text) - limit
    pointer = f"完整结果已落盘: {result_path}" if result_path else "完整结果请查看任务日志"
    marker = f"\n…[已截断 {omitted} 字符，{pointer}]…\n"
    keep = max(40, limit - len(marker))
    head = max(20, int(keep * 0.7))
    tail = max(0, keep - head)
    clipped = text[:head] + marker + (text[-tail:] if tail else "")
    return clipped, True


def _task_payload(
    task: dict[str, Any],
    data_dir: Path | None = None,
    *,
    max_result_chars: int = DEFAULT_MAX_RESULT_CHARS,
) -> dict[str, Any]:
    resolved_dir = data_dir if data_dir is not None else _data_dir()
    execution = task.get("execution") if isinstance(task.get("execution"), dict) else {}
    result_path = _ensure_result_path(task, resolved_dir)
    raw_result = task.get("result")
    result_text: str | None = None
    result_truncated = False
    result_chars = 0
    if raw_result is not None:
        full_text = str(raw_result)
        result_chars = len(full_text)
        result_text, result_truncated = _truncate_inline(full_text, max_result_chars, result_path)
    payload: dict[str, Any] = {
        "id": task.get("id"),
        "status": task.get("status"),
        "tier": task.get("tier"),
        "title": task.get("title"),
        "result": result_text,
        "result_path": result_path,
        "result_truncated": result_truncated,
        "result_chars": result_chars,
        "error": task.get("error"),
        "artifact": task.get("artifact"),
        "executor": execution.get("executor"),
        "model": execution.get("model"),
        "tool_calls": execution.get("tool_calls"),
        "usage": execution.get("usage"),
        "started_at": task.get("started_at"),
        "finished_at": task.get("finished_at"),
    }
    if task.get("readonly"):
        payload["readonly"] = True
    if task.get("parent_task_id"):
        payload["parent_task_id"] = task.get("parent_task_id")
        payload["depth"] = task.get("depth")
    if execution.get("fallback_from") or execution.get("fallback_to"):
        payload["fallback"] = {
            "from": execution.get("fallback_from"),
            "to": execution.get("fallback_to"),
        }
    return payload


def _best_effort_cancel(task_id: str, data_dir: Path) -> bool:
    try:
        cancel_task(task_id, data_dir)
        return True
    except (FileNotFoundError, ValueError, OSError, TaskStateConflict):
        return False


def _print_task_text(payload: dict[str, Any]) -> None:
    status = payload.get("status")
    print(f"{payload.get('id')}  {status}")
    if status in {"needs_input", "input_blocked"}:
        print("  需要补充信息，请查看: tb supplement list", file=sys.stderr)
    if payload.get("result_path"):
        print(f"  result_path: {payload['result_path']}")
    if payload.get("error"):
        print(f"  error: {payload['error']}")
    if payload.get("result"):
        print(str(payload["result"]))


def _wait_for_many(
    task_ids: list[str],
    timeout: float,
    *,
    as_json: bool,
    wait_any: bool = False,
    max_result_chars: int = DEFAULT_MAX_RESULT_CHARS,
    cancel_on_timeout: bool = False,
) -> int:
    data_dir = _data_dir()
    single = len(task_ids) == 1
    deadline = time.monotonic() + timeout
    try:
        while True:
            found: dict[str, dict[str, Any]] = {}
            missing: list[str] = []
            for task_id in task_ids:
                task = find_task(task_id, data_dir)
                if task is None:
                    missing.append(task_id)
                else:
                    found[task_id] = task
            if missing:
                if as_json:
                    if single:
                        print(json.dumps({
                            "id": missing[0],
                            "status": "not_found",
                            "error": f"任务不存在: {missing[0]}",
                        }, ensure_ascii=False))
                    else:
                        print(json.dumps({
                            "status": "not_found",
                            "missing": missing,
                            "error": f"任务不存在: {', '.join(missing)}",
                        }, ensure_ascii=False))
                else:
                    print(f"tb: 任务不存在: {', '.join(missing)}", file=sys.stderr)
                return 2

            settled_ids = [
                tid for tid in task_ids if _terminal(found[tid]) or _parked(found[tid])
            ]
            pending_ids = [tid for tid in task_ids if tid not in settled_ids]

            if (wait_any and settled_ids) or not pending_ids:
                if single:
                    payload = _task_payload(
                        found[task_ids[0]],
                        data_dir,
                        max_result_chars=max_result_chars,
                    )
                    if as_json:
                        print(json.dumps(payload, ensure_ascii=False))
                    else:
                        _print_task_text(payload)
                    return 0 if payload.get("status") == "done" else 1

                payloads = [
                    _task_payload(found[tid], data_dir, max_result_chars=max_result_chars)
                    for tid in (settled_ids if wait_any else task_ids)
                ]
                all_done = bool(payloads) and all(item.get("status") == "done" for item in payloads)
                overall = "done" if (all_done and not pending_ids) else ("partial" if wait_any else "failed")
                if all_done and wait_any:
                    overall = "done"
                if as_json:
                    print(json.dumps({
                        "status": overall,
                        "tasks": payloads,
                        "pending": pending_ids,
                    }, ensure_ascii=False))
                else:
                    for item in payloads:
                        _print_task_text(item)
                    if pending_ids:
                        print(f"pending: {', '.join(pending_ids)}")
                return 0 if all_done else 1

            if time.monotonic() > deadline:
                canceled_ids: list[str] = []
                if cancel_on_timeout:
                    for tid in pending_ids:
                        if _best_effort_cancel(tid, data_dir):
                            canceled_ids.append(tid)
                if as_json:
                    if single:
                        tid = task_ids[0]
                        print(json.dumps({
                            "id": tid,
                            "status": "timeout",
                            "task_status": found[tid].get("status"),
                            "canceled": tid in canceled_ids,
                            "error": f"等待超时（{timeout:g} 秒），任务仍在 {found[tid].get('status')}",
                        }, ensure_ascii=False))
                    else:
                        done_payloads = [
                            _task_payload(found[tid], data_dir, max_result_chars=max_result_chars)
                            for tid in settled_ids
                        ]
                        print(json.dumps({
                            "status": "timeout",
                            "tasks": done_payloads,
                            "pending": pending_ids,
                            "canceled": canceled_ids,
                            "error": f"等待超时（{timeout:g} 秒），仍有 {len(pending_ids)} 个任务未完成",
                        }, ensure_ascii=False))
                else:
                    if single:
                        tid = task_ids[0]
                        note = "（已取消）" if tid in canceled_ids else ""
                        print(
                            f"tb: 等待超时（{timeout:g} 秒），任务仍在 {found[tid].get('status')}{note}",
                            file=sys.stderr,
                        )
                    else:
                        note = f"；已取消: {', '.join(canceled_ids)}" if canceled_ids else ""
                        print(
                            f"tb: 等待超时（{timeout:g} 秒），未完成: {', '.join(pending_ids)}{note}",
                            file=sys.stderr,
                        )
                return 1
            time.sleep(0.5)
    except KeyboardInterrupt:
        if cancel_on_timeout:
            for tid in task_ids:
                _best_effort_cancel(tid, data_dir)
        return 130


def _wait_for(
    task_id: str,
    timeout: float,
    *,
    as_json: bool,
    max_result_chars: int = DEFAULT_MAX_RESULT_CHARS,
    cancel_on_timeout: bool = False,
) -> int:
    return _wait_for_many(
        [task_id],
        timeout,
        as_json=as_json,
        max_result_chars=max_result_chars,
        cancel_on_timeout=cancel_on_timeout,
    )


def cmd_wait(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="tb wait")
    parser.add_argument("task_ids", nargs="+", metavar="TASK_ID")
    parser.add_argument("--timeout", type=float, default=900.0, help="wait timeout in seconds (default: 900)")
    parser.add_argument("--any", dest="wait_any", action="store_true", help="return as soon as any task finishes")
    parser.add_argument(
        "--max-result-chars",
        type=int,
        default=DEFAULT_MAX_RESULT_CHARS,
        help=f"truncate inline result (default: {DEFAULT_MAX_RESULT_CHARS}; 0 = unlimited)",
    )
    parser.add_argument(
        "--cancel-on-timeout",
        action="store_true",
        help="cancel still-pending/running tasks when wait times out",
    )
    parser.add_argument("--json", action="store_true", help="output structured JSON")
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        raise ValueError("--timeout 必须大于 0")
    if args.max_result_chars < 0:
        raise ValueError("--max-result-chars 不能小于 0")
    return _wait_for_many(
        args.task_ids,
        args.timeout,
        as_json=args.json,
        wait_any=args.wait_any,
        max_result_chars=args.max_result_chars,
        cancel_on_timeout=args.cancel_on_timeout,
    )


def cmd_run(argv: list[str]) -> int:
    args = _parse_enqueue(argv, prog="tb run", allow_manual=False, allow_run_options=True)
    if args.max_result_chars < 0:
        raise ValueError("--max-result-chars 不能小于 0")
    parent_id = os.environ.get("TB_TASK_ID", "").strip()
    if parent_id and os.environ.get("TB_ALLOW_NESTED_RUN") != "1":
        raise ValueError(
            f"检测到当前处于子任务上下文（TB_TASK_ID={parent_id}），默认禁止嵌套调用阻塞式 `tb run` "
            "以防递归死循环或单槽位 Worker 死锁；如确需放行请设置 TB_ALLOW_NESTED_RUN=1"
        )
    prompt = args.prompt
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    elif not prompt and not sys.stdin.isatty():
        prompt = sys.stdin.read()
    if not prompt.strip():
        print("tb: run 需要 --prompt 或 --file（或从 stdin 读）", file=sys.stderr)
        return 2
    data_dir = _data_dir()
    meta = _build_task_meta(args, data_dir)
    task = enqueue_task(args.tier, args.title, prompt, data_dir, meta=meta)
    maybe_autostart(data_dir=data_dir)
    timeout = args.timeout if args.timeout is not None else 900.0
    return _wait_for(
        task["id"],
        float(timeout) + 60,
        as_json=args.json,
        max_result_chars=args.max_result_chars,
        cancel_on_timeout=args.cancel_on_timeout,
    )


def cmd_available(argv: list[str]) -> int:
    from tb.handoff import available_tasks

    if argv and argv[0] in TIERS:
        print(f"tb: 请使用 tb available --tier {argv[0]}", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(prog="tb available")
    parser.add_argument("--tier", choices=TIERS, help="only list tasks of this model tier")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    tasks = available_tasks(args.tier, _data_dir())
    if args.json:
        print(json.dumps(tasks, ensure_ascii=False, indent=2))
        return 0
    if not tasks:
        print("no available tasks")
        return 0
    for task in tasks:
        manual = " [manual]" if task.get("manual") else ""
        plan = " [plan]" if _plan_of(task) else ""
        print(f"{task['id']} [{task.get('tier') or '-'}]{manual}{plan} {task['title']}")
    return 0


def cmd_claim(argv: list[str]) -> int:
    from tb.handoff import claim_task

    if argv and argv[0] in TIERS:
        print(f"tb: 请使用 tb claim --tier {argv[0]} --agent NAME", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(prog="tb claim")
    parser.add_argument("--tier", choices=TIERS, help="only claim a task of this model tier")
    parser.add_argument("--agent", required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    task = claim_task(args.tier, args.agent, _data_dir())
    if task is None:
        if args.json:
            print("null")
        else:
            print("no available tasks", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(task, ensure_ascii=False, indent=2))
        return 0
    print(f"claimed {task['id']}")
    print(f"attempt_id: {task['attempt_id']}")
    print(f"tier: {task.get('tier') or '-'}")
    print(f"title: {task['title']}")
    print(f"workspace: {task['workspace']}")
    plan = _plan_of(task)
    if plan is not None:
        print(f"plan: {plan.get('status')}")
        print(f"goal: {plan.get('goal')}")
    print("accept: " + json.dumps(task["accept"], ensure_ascii=False))
    print("prompt:")
    print(task["prompt"])
    if task.get("parent_context"):
        print("parent context (reference only):")
        print(task["parent_context"])
    return 0


def cmd_submit(argv: list[str]) -> int:
    from tb.handoff import submit_task

    parser = argparse.ArgumentParser(prog="tb submit")
    parser.add_argument("task_id")
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--artifact", required=True)
    result = parser.add_mutually_exclusive_group()
    result.add_argument("--result")
    result.add_argument("--result-file")
    args = parser.parse_args(argv)
    result_text = args.result
    if args.result_file is not None:
        result_text = Path(args.result_file).read_text(encoding="utf-8")
    task = submit_task(
        args.task_id,
        args.attempt,
        args.artifact,
        result_text,
        _data_dir(),
    )
    if task["status"] == "failed":
        print(f"rejected {task['id']}: {task.get('error') or '验收未通过'}", file=sys.stderr)
        return 1
    print(f"submitted {task['id']}; acceptance passed")
    print(f"artifact: {task['artifact']}")
    return 0


def cmd_fail(argv: list[str]) -> int:
    from tb.handoff import fail_submission

    parser = argparse.ArgumentParser(prog="tb fail")
    parser.add_argument("task_id")
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--error", required=True)
    args = parser.parse_args(argv)
    task = fail_submission(args.task_id, args.attempt, args.error, _data_dir())
    print(f"failed {task['id']}: {task['error']}")
    return 0


_SINCE = re.compile(r"^(\d+)([smhd])$")


def _parse_since(value: str) -> timedelta:
    match = _SINCE.fullmatch(value.strip().lower())
    if not match:
        raise argparse.ArgumentTypeError("duration must look like 30s, 10m, 2h, or 1d")
    amount = int(match.group(1))
    if amount < 1:
        raise argparse.ArgumentTypeError("duration must be positive; use --all to show every task")
    scale = {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]
    return timedelta(seconds=amount * scale)


def _format_since(since: timedelta) -> str:
    seconds = int(since.total_seconds())
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size and seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def _task_in_window(task: dict[str, Any], cutoff: datetime) -> bool:
    if task["status"] in {"running", "pending"}:
        return True
    stamp = task.get("finished_at") or task.get("updated_at") or task.get("created_at")
    if not stamp:
        return False
    try:
        when = datetime.fromisoformat(stamp)
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.astimezone()
    return when >= cutoff


def cmd_tasks(argv: list[str]) -> int:
    if argv and argv[0] in TIERS:
        print(f"tb: 队列只有一条；请使用 tb tasks --tier {argv[0]}", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(prog="tb tasks")
    parser.add_argument("--tier", choices=TIERS, help="filter the timeline by model tier")
    parser.add_argument("--status", choices=STATUSES)
    parser.add_argument("--limit", type=int, default=20, help="maximum tasks in the timeline")
    parser.add_argument(
        "--since",
        default=timedelta(minutes=10),
        type=_parse_since,
        metavar="DURATION",
        help="show tasks active within this duration (default: 10m)",
    )
    parser.add_argument("--all", action="store_true", help="show tasks of any age")
    parser.add_argument("--once", action="store_true", help="print one snapshot")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be positive")
    if args.all and any(arg == "--since" or arg.startswith("--since=") for arg in argv):
        parser.error("--all and --since cannot be used together")
    since = None if args.all else args.since
    data_dir = _data_dir()
    window = "" if since is None else f"  近{_format_since(since)}"

    def render() -> None:
        width = shutil.get_terminal_size((100, 24)).columns
        print("\n".join(_tasks_lines(data_dir, args.tier, args.status, args.limit, since, width)))

    interactive = sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM") != "dumb"
    if args.once or not interactive:
        render()
        return 0
    return _live_view(f"tb tasks{window}", render)


def _tasks_lines(
    data_dir: Path,
    tier: str | None,
    status: str | None,
    limit: int,
    since: timedelta | None,
    width: int,
) -> list[str]:
    """Render one physical queue as a single running -> pending -> finished timeline."""
    tasks = list(iter_tasks(data_dir, tier=tier))
    cutoff = None if since is None else datetime.now().astimezone() - since
    window = None if since is None else _format_since(since)
    by_status = {state: [] for state in STATUSES}
    hidden_old = 0
    for task in tasks:
        if cutoff is not None and not _task_in_window(task, cutoff):
            if status is None or task["status"] == status:
                hidden_old += 1
            continue
        by_status[task["status"]].append(task)
    states = ("running", "pending", "failed", "done", "canceled")
    counts_text = "  ".join(f"{state} {len(by_status[state])}" for state in states)
    running = sorted(by_status["running"], key=lambda task: task.get("started_at") or task.get("created_at") or "")
    pending = sorted(by_status["pending"], key=lambda task: (task.get("created_at") or "", task["id"]))
    waiting_input = sorted(
        by_status.get("needs_input", []) + by_status.get("input_blocked", []),
        key=lambda task: task.get("updated_at") or task.get("created_at") or "",
        reverse=True,
    )
    finished = [task for state in ("failed", "done", "canceled") for task in by_status[state]]
    finished.sort(key=lambda task: task.get("finished_at") or task.get("updated_at") or task.get("created_at") or "", reverse=True)
    visible = running + waiting_input + pending + finished
    if status:
        visible = [task for task in visible if task["status"] == status]
    shown = visible[:limit]
    heading = "SINGLE QUEUE" + (f"  tier={tier}" if tier else "")
    lines = [heading, counts_text]
    if shown:
        lines.extend(_tasks_rows(shown, width))
    else:
        lines.append(f"没有 {status} 任务" if status else "暂无任务")
    if len(visible) > limit:
        lines.append(f"还有 {len(visible) - limit} 条，可用 --limit 展开")
    if hidden_old:
        lines.append(f"还有 {hidden_old} 条早于 {window}，可用 --all 或 --since")
    return lines


def _tasks_rows(tasks: list[dict[str, Any]], width: int) -> list[str]:
    titles = [
        " ".join(str(task.get("title") or "").split()) + (" [plan]" if _plan_of(task) else "")
        for task in tasks
    ]
    ids = [str(task["id"]) for task in tasks]
    rows = [("STATUS", "TIER", "TITLE", "ID")]
    rows.extend(
        (str(task["status"]), str(task.get("tier") or "-"), title, task_id)
        for task, title, task_id in zip(tasks, titles, ids)
    )
    status_width = 9
    tier_width = 4
    id_width = max(len(task_id) for _, _, _, task_id in rows)
    title_width = max(4, width - status_width - tier_width - id_width - 3)
    lines = []
    for status, tier, title, task_id in rows:
        title = _clip(title, title_width)
        title = title + " " * max(0, title_width - _display_width(title))
        lines.append(f"{status:<{status_width}} {tier:<{tier_width}} {title} {task_id}")
    return lines


def _display_width(text: str) -> int:
    return sum(_char_width(ch) for ch in text)


def _clip(text: str, width: int) -> str:
    if _display_width(text) <= width:
        return text
    used = 0
    out: list[str] = []
    limit = max(1, width - 1)
    for ch in text:
        cw = _char_width(ch)
        if used + cw > limit:
            break
        out.append(ch)
        used += cw
    return "".join(out).rstrip() + "…"


def _char_width(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    if unicodedata.east_asian_width(ch) in {"W", "F"}:
        return 2
    return 1


def _fit(text: str, width: int) -> str:
    used = 0
    out: list[str] = []
    for ch in text:
        cw = _char_width(ch)
        if used + cw > width:
            break
        out.append(ch)
        used += cw
    return "".join(out) + " " * (width - used)


def _fmt_worker(state: dict[str, Any]) -> str:
    if state.get("running"):
        tasks = state.get("current_tasks") or []
        concurrency = state.get("concurrency") or 1
        if len(tasks) > 1:
            current = f"{len(tasks)}/{concurrency} ({tasks[0].get('id')}, ...)"
        else:
            current = state.get("current_task") or "idle"
        model = state.get("model") or "unset"
        tier = state.get("tier") or "-"
        slots = f" slots={len(tasks)}/{concurrency}" if concurrency > 1 else ""
        return f"worker: running pid={state.get('pid')}{slots} tier={tier} model={model} task={current}"
    return "worker: stopped"


def cmd_status(_argv: list[str]) -> int:
    data_dir = _data_dir()
    c = counts(data_dir)
    state = worker_status(data_dir=data_dir)
    q = c["task_status"]
    print("queue")
    print(
        f"  pending={q['pending']} running={q['running']} "
        f"done={q['done']} failed={q['failed']} canceled={q['canceled']} "
        f"needs_input={q['needs_input']} input_blocked={q['input_blocked']}"
    )
    print("tiers")
    for tier in TIERS:
        bucket = c["by_tier"][tier]
        print(
            f"  {tier}: pending={bucket['pending']} running={bucket['running']} "
            f"done={bucket['done']} failed={bucket['failed']} canceled={bucket['canceled']} "
            f"needs_input={bucket['needs_input']} input_blocked={bucket['input_blocked']}"
        )
    print("worker")
    print("  " + _fmt_worker(state))
    plans = [task for task in iter_tasks(data_dir) if _plan_of(task)]
    if plans:
        states = [str((_plan_of(task) or {}).get("status") or "-") for task in plans]
        print("plans")
        print(
            "  active={} dispatched={} rejected={} failed={}".format(
                sum(state in {"planning", "dispatching"} for state in states),
                states.count("dispatched"),
                states.count("rejected"),
                states.count("failed"),
            )
        )
    running_tasks = list(iter_tasks(data_dir, status="running"))
    if running_tasks:
        print("in progress")
        for task in running_tasks:
            plan = " [plan]" if _plan_of(task) else ""
            print(f"  {task['id']} [{task.get('tier') or '-'}]{plan} {task['title']}")
    return 0


def cmd_watch(_argv: list[str]) -> int:
    try:
        while True:
            sys.stdout.write("\033[2J\033[H")
            print(f"tb watch  {time.strftime('%Y-%m-%d %H:%M:%S')}   Ctrl-C to exit")
            print()
            cmd_status([])
            print()
            print("recent pending")
            pending = list(iter_tasks(_data_dir(), status="pending"))
            if not pending:
                print("  (empty)")
            else:
                for task in pending[:8]:
                    print(f"  {task['id']} [{task.get('tier') or '-'}] {task['title']}")
            sys.stdout.flush()
            time.sleep(1)
    except KeyboardInterrupt:
        print()
        return 0


def cmd_logs(argv: list[str]) -> int:
    data_dir = _data_dir()
    if argv:
        task = find_task(argv[0], data_dir)
        if not task:
            raise FileNotFoundError(f"task not found: {argv[0]}")
        print(json.dumps({k: v for k, v in task.items() if not k.startswith('_')}, ensure_ascii=False, indent=2))
        return 0
    path = worker_log_path(data_dir)
    print(f"== worker ({path}) ==")
    if not path.exists():
        print("(no log yet)")
        return 0
    lines = path.read_text(encoding="utf-8").splitlines()
    for line in lines[-20:]:
        print(line)
    print()
    return 0


def cmd_cancel(argv: list[str]) -> int:
    if not argv:
        print("usage: tb cancel TASK_ID", file=sys.stderr)
        return 2
    task = cancel_task(argv[0], _data_dir())
    print(f"canceled {task['id']}")
    return 0


def cmd_setup(_argv: list[str]) -> int:
    return run_setup(_data_dir())


def cmd_worker(argv: list[str]) -> int:
    usage = "usage: tb worker start|stop|restart|run"
    if not argv:
        print(usage, file=sys.stderr)
        return 2
    action, rest = argv[0], argv[1:]
    if action in {"setup", "init", "config"}:
        print("tb: tb worker setup 已移除；请使用 tb setup", file=sys.stderr)
        return 2
    if rest:
        if rest[0] in TIERS:
            print(f"tb: Worker 不再分档；请使用 tb worker {action}", file=sys.stderr)
        else:
            print(usage, file=sys.stderr)
        return 2
    if action == "run":
        return run_worker_loop(_data_dir())
    if action not in {"start", "stop", "restart"}:
        print(usage, file=sys.stderr)
        return 2
    data_dir = _data_dir()
    if action == "stop":
        if stop_worker(data_dir=data_dir):
            print("stopped worker")
        else:
            print("worker is not running")
        return 0
    if action == "restart":
        stop_worker(data_dir=data_dir)
        state = start_worker(data_dir=data_dir)
        print(f"restarted worker pid={state.get('pid')}")
        return 0
    state = start_worker(data_dir=data_dir)
    if state.get("running"):
        print(f"started worker pid={state.get('pid')}")
    else:
        print(f"tried to start worker pid={state.get('pid')}")
    return 0


def cmd_config(argv: list[str]) -> int:
    if not argv or argv[0] == "show":
        cfg = load_config()
        from tb.config import dump_simple_yaml

        print(dump_simple_yaml(cfg), end="")
        print("密钥（不显示内容）：")
        tiers = cfg.get("tiers") or cfg.get("workers") or {}
        for tier in TIERS:
            env_name = str((tiers.get(tier) or {}).get("api_key_env") or f"TB_{tier.upper()}_API_KEY")
            print(f"  {tier:<4} {env_name}: {secret_status(env_name, _data_dir())}")
        return 0
    if argv[0] in {"setup", "init"}:
        return run_setup(_data_dir())
    if argv[0] == "set":
        if len(argv) < 3:
            print("usage: tb config set KEY VALUE", file=sys.stderr)
            return 2
        set_config_value(argv[1], " ".join(argv[2:]))
        print(f"set {argv[1]}")
        return 0
    print("usage: tb config show|set|setup", file=sys.stderr)
    return 2


def _live_view(title: str, render, interval: float = 1.0) -> int:
    try:
        while True:
            sys.stdout.write("\033[2J\033[H")
            print(f"{title}  {time.strftime('%Y-%m-%d %H:%M:%S')}   Ctrl-C to exit")
            print()
            render()
            sys.stdout.flush()
            time.sleep(interval)
    except KeyboardInterrupt:
        print()
        return 0


def cmd_list(argv: list[str]) -> int:
    aliases = {
        "worker": "worker",
        "workers": "worker",
        "task": "task",
        "tasks": "task",
    }
    removed = {"queue", "queues", "factory", "factories", "任务工厂"}
    once = False
    kind = "all"
    for arg in argv:
        if arg in {"--once", "-1"}:
            once = True
            continue
        if arg in removed:
            print("tb: 该视图已移除；tb list 只保留 worker|task", file=sys.stderr)
            return 2
        mapped = aliases.get(arg)
        if mapped is None:
            print("usage: tb list [worker|task] [--once]", file=sys.stderr)
            return 2
        kind = mapped

    def render() -> None:
        if kind in {"all", "worker"}:
            if kind == "all":
                print("worker")
            _list_workers()
        if kind == "all":
            print()
        if kind in {"all", "task"}:
            if kind == "all":
                print("tasks")
            _list_tasks()

    if once:
        render()
        return 0
    title = {"all": "tb list", "worker": "tb list worker", "task": "tb list task"}[kind]
    return _live_view(title, render)


def _list_workers() -> int:
    state = worker_status(data_dir=_data_dir())
    print(f"{'WORKER':<8} {'STATE':<10} {'PID':<8} {'SLOTS':<8} {'TIER':<6} {'PROVIDER':<18} {'MODEL':<16} TASK")
    running = "running" if state.get("running") else "stopped"
    pid = str(state.get("pid") or "-")
    tasks = state.get("current_tasks") or ([] if not state.get("current_task") else [{"id": state["current_task"]}])
    concurrency = state.get("concurrency") or 1
    slots = f"{len(tasks)}/{concurrency}" if state.get("running") else f"0/{concurrency}"
    tier = str(state.get("tier") or "-")
    provider = str(state.get("provider") or "stub")
    model = str(state.get("model") or "unset")
    if len(tasks) > 1:
        task = f"{tasks[0].get('id')} (+{len(tasks) - 1})"
    else:
        task = state.get("current_task") or "-"
    print(f"{'worker':<8} {running:<10} {pid:<8} {slots:<8} {tier:<6} {provider:<18} {model:<16} {task}")
    return 0


def _list_tasks() -> int:
    c = counts(_data_dir())
    q = c["task_status"]
    print(f"{'TIER':<6} {'PENDING':<9} {'RUNNING':<9} {'DONE':<8} {'FAILED':<8} {'CANCELED'}")
    for tier in TIERS:
        bucket = c["by_tier"][tier]
        print(
            f"{tier:<6} {bucket['pending']:<9} {bucket['running']:<9} "
            f"{bucket['done']:<8} {bucket['failed']:<8} {bucket['canceled']}"
        )
    print(
        f"{'all':<6} {q['pending']:<9} {q['running']:<9} "
        f"{q['done']:<8} {q['failed']:<8} {q['canceled']}"
    )
    return 0


def _format_pipeline_check(pipeline: dict[str, Any], report: dict[str, Any]) -> str:
    """Render one manual goal check without changing the Pipeline."""
    lines = [f"pipeline: {pipeline.get('id') or '-'}"]
    title = pipeline.get("title")
    if isinstance(title, str) and title.strip():
        lines.append(f"title: {title.strip()}")
    lines.append(f"goal: {report.get('goal') or '-'}")
    lines.append(f"status: {report.get('status') or '-'}")

    checkpoints = report.get("checkpoints")
    lines.append("checkpoints:")
    if not isinstance(checkpoints, list) or not checkpoints:
        lines.append("  (none)")
    else:
        for checkpoint in checkpoints:
            if not isinstance(checkpoint, dict):
                continue
            lines.append(
                "  {step}  {done}/{total}  completed_at={at}".format(
                    step=checkpoint.get("step_id") or "-",
                    done=checkpoint.get("done", 0),
                    total=checkpoint.get("total", 0),
                    at=checkpoint.get("completed_at") or "-",
                )
            )

    signals = report.get("signals")
    lines.append("signals:")
    if not isinstance(signals, list) or not signals:
        lines.append("  (none)")
    else:
        for signal in signals:
            if not isinstance(signal, dict):
                continue
            lines.append(
                "  {level}  {step}  {message}".format(
                    level=signal.get("level") or "-",
                    step=signal.get("step_id") or "-",
                    message=signal.get("message") or "",
                )
            )

    lines.append("goal_check:")
    check = pipeline.get("goal_check")
    if not isinstance(check, dict):
        lines.append("  (none)")
    else:
        lines.append(f"  at: {check.get('at') or '-'}")
        lines.append(f"  status: {check.get('status') or '-'}")
        note = check.get("note")
        lines.append(f"  note: {note.strip() if isinstance(note, str) and note.strip() else '-'}")
        stored = check.get("signals")
        if isinstance(stored, list):
            lines.append(f"  signals: {len(stored)}")
    return "\n".join(lines)


def cmd_pipeline(argv: list[str]) -> int:
    from tb.drift import drift_report
    from tb.pipeline import (
        delete_pipeline,
        format_pipeline,
        is_allowed_step_failure,
        list_pipelines,
        load_pipeline,
        pause_pipeline,
        reconcile_allowed_failures,
        record_goal_check,
        resume_pipeline,
        submit_pipeline,
    )

    usage = (
        "usage: tb pipeline submit FILE [--json] | wait ID [--timeout SECONDS] [--json] | "
        "list | show ID [--json] | check ID [--json] [--ack] [--note TEXT] | "
        "pause ID [--note TEXT] | resume ID | delete ID"
    )
    if not argv or argv[0] in {"-h", "--help"}:
        print(usage, file=sys.stderr)
        return 2
    action, rest = argv[0], argv[1:]
    data_dir = _data_dir()

    if action == "submit":
        parser = argparse.ArgumentParser(prog="tb pipeline submit")
        parser.add_argument("file", metavar="FILE")
        parser.add_argument("--json", action="store_true")
        args = parser.parse_args(rest)
        doc = json.loads(Path(args.file).read_text(encoding="utf-8"))
        pipeline = submit_pipeline(doc, data_dir)
        if args.json:
            print(json.dumps({
                "id": pipeline["id"],
                "title": pipeline.get("title"),
                "status": pipeline.get("status"),
                "steps": [
                    {"id": s["id"], "status": s.get("status"), "task_id": s.get("task_id")}
                    for s in (pipeline.get("steps") or [])
                ],
            }, ensure_ascii=False))
            return 0
        print(format_pipeline(pipeline, data_dir))
        return 0
    if action == "wait":
        parser = argparse.ArgumentParser(prog="tb pipeline wait")
        parser.add_argument("id", metavar="ID")
        parser.add_argument("--timeout", type=float, default=1800.0)
        parser.add_argument("--json", action="store_true")
        args = parser.parse_args(rest)
        if args.timeout < 0:
            raise ValueError("--timeout 不能小于 0")
        from tb.step_input import coordinate

        def step_rows(resolve_result_path: bool) -> list[dict[str, Any]]:
            rows = []
            for step in pipeline.get("steps") or []:
                tid = step.get("task_id")
                result_path = None
                if resolve_result_path and tid:
                    task_rec = find_task(str(tid), data_dir)
                    if task_rec is not None:
                        result_path = _ensure_result_path(task_rec, data_dir)
                rows.append({
                    "id": step.get("id"),
                    "title": step.get("title"),
                    "status": step.get("status"),
                    "allow_failure": bool(step.get("allow_failure")),
                    "task_id": tid,
                    "summary": step.get("summary"),
                    "result_path": result_path,
                    "error": step.get("error"),
                })
            return rows

        deadline = time.monotonic() + args.timeout
        while True:
            try:
                coordinate(data_dir, args.id, autostart=True)
                pipeline = load_pipeline(args.id, data_dir)
                if pipeline["status"] == "blocked" and any(is_allowed_step_failure(step) for step in pipeline["steps"]):
                    reconcile_allowed_failures(args.id, data_dir)
                    pipeline = load_pipeline(args.id, data_dir)
            except FileNotFoundError:
                if args.json:
                    print(json.dumps({
                        "id": args.id,
                        "status": "not_found",
                        "error": f"流水线不存在: {args.id}",
                    }, ensure_ascii=False))
                else:
                    print(f"tb: 流水线不存在: {args.id}", file=sys.stderr)
                return 2
            status = str(pipeline.get("status") or "running")
            if status in {"done", "blocked", "waiting_input"}:
                payload = {
                    "id": pipeline.get("id"),
                    "title": pipeline.get("title"),
                    "status": status,
                    "gate": pipeline.get("gate"),
                    "steps": step_rows(resolve_result_path=True),
                }
                if args.json:
                    print(json.dumps(payload, ensure_ascii=False))
                else:
                    print(format_pipeline(pipeline, data_dir))
                    if status == "waiting_input":
                        print("需要补充信息，请查看: tb supplement list", file=sys.stderr)
                return 0 if status == "done" else 1
            if time.monotonic() > deadline:
                message = (
                    f"客户端等待流水线超时（{args.timeout:g} 秒），当前状态为 {status}；"
                    "流水线仍会继续运行，本次等待不会取消或重排步骤"
                )
                if args.json:
                    print(json.dumps({
                        "id": args.id,
                        "title": pipeline.get("title"),
                        "status": "timeout",
                        "pipeline_status": status,
                        "error": message,
                        "gate": pipeline.get("gate"),
                        "steps": step_rows(resolve_result_path=False),
                    }, ensure_ascii=False))
                else:
                    print(f"tb: {message}", file=sys.stderr)
                return 1
            time.sleep(0.5)
    if action == "check":
        parser = argparse.ArgumentParser(prog="tb pipeline check")
        parser.add_argument("id", metavar="ID")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--ack", action="store_true", help="record one manual goal check")
        parser.add_argument("--note", metavar="TEXT", default="", help="note stored with --ack")
        args = parser.parse_args(rest)
        pipeline = load_pipeline(args.id, data_dir)
        report = drift_report(pipeline)
        if args.ack:
            pipeline = record_goal_check(args.id, args.note, data_dir)
            report = drift_report(pipeline)
        if args.json:
            payload = {
                "drift": report,
                "goal_check": pipeline.get("goal_check"),
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        print(_format_pipeline_check(pipeline, report))
        if args.ack:
            check = pipeline.get("goal_check")
            at = check.get("at") if isinstance(check, dict) else None
            print(f"acknowledged at {at or '-'}")
        return 0
    if action in {"list", "ls"}:
        items = list_pipelines(data_dir)
        if not items:
            print("no pipelines")
            return 0
        for item in items:
            done = sum(step["status"] == "done" for step in item["steps"])
            print(f"{item['id']}  {item['status']:<8} {done}/{len(item['steps'])}  {item['title']}")
        return 0
    if action == "revise":
        from tb.pipeline import format_pipeline, load_pipeline
        from tb.plan_revision import (
            format_context,
            format_revision,
            render_revision_prompt,
            revise_pipeline,
            revision_context,
        )

        parser = argparse.ArgumentParser(prog="tb plan revise")
        parser.add_argument("pipeline_id")
        parser.add_argument("--candidate", default="", help="candidate revision JSON file")
        parser.add_argument("--prompt", action="store_true", help="print the high-tier re-planner prompt")
        parser.add_argument("--apply", action="store_true", help="replace pending work after validation")
        parser.add_argument("--json", action="store_true")
        args = parser.parse_args(rest)
        if args.prompt:
            context = revision_context(args.pipeline_id, data_dir)
            print(render_revision_prompt(context, load_pipeline(args.pipeline_id, data_dir)))
            return 0
        if not args.candidate:
            context = revision_context(args.pipeline_id, data_dir)
            if args.json:
                print(json.dumps(context, ensure_ascii=False, indent=2))
            else:
                print(format_context(context))
            return 0
        candidate = json.loads(Path(args.candidate).read_text(encoding="utf-8"))
        result = revise_pipeline(args.pipeline_id, candidate, data_dir, apply=args.apply)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        print(format_revision(result))
        print()
        print(format_pipeline(result["plan"], data_dir))
        return 0
    if action == "show":
        parser = argparse.ArgumentParser(prog="tb pipeline show")
        parser.add_argument("id")
        parser.add_argument("--json", action="store_true")
        args = parser.parse_args(rest)
        from tb.step_input import coordinate

        coordinate(data_dir, args.id, autostart=True)
        pipeline = load_pipeline(args.id, data_dir)
        if args.json:
            print(json.dumps(pipeline, ensure_ascii=False, indent=2))
        else:
            print(format_pipeline(pipeline, data_dir))
        return 0
    if action == "pause":
        parser = argparse.ArgumentParser(prog="tb pipeline pause")
        parser.add_argument("id", metavar="ID")
        parser.add_argument("--note", default="", help="暂停原因，最多 200 字")
        args = parser.parse_args(rest)
        pipeline = pause_pipeline(args.id, data_dir, note=args.note)
        print(format_pipeline(pipeline, data_dir))
        return 0
    if action == "resume":
        if len(rest) != 1:
            print("usage: tb pipeline resume ID", file=sys.stderr)
            return 2
        pipeline = resume_pipeline(rest[0], data_dir)
        print(format_pipeline(pipeline, data_dir))
        return 0
    if action == "delete":
        if len(rest) != 1:
            print("usage: tb pipeline delete ID", file=sys.stderr)
            return 2
        deleted = delete_pipeline(rest[0], data_dir)
        print(f"deleted {deleted['id']}; removed {deleted['deleted_tasks']} task(s)")
        return 0
    print(usage, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
