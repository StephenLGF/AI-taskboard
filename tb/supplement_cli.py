"""CLI surface for the append-only supplement channel.

The three subcommands share ``tb.supplements`` and therefore one
``supplement.jsonl`` per plan.  Plan channels live under
``<TB_DATA_DIR>/supplements/<plan_id>/`` so user notes never write into the
plan workspace.

Answer binding is encoded in the record id (``answer-<question_id>``), because
the eight-field storage schema intentionally has no ``question_id`` column.
The deterministic id makes retries idempotent while keeping the storage
contract unchanged.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from tb import guardrails

_PLAN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}\Z")
_CONTENT_LIMIT = 60
_SUPPLEMENT_DIR = "supplements"

COMMANDS = (
    "tb supplement add PLAN_ID CONTENT",
    "tb supplement list PLAN_ID [--json]",
    "tb supplement answer PLAN_ID QUESTION_ID CONTENT",
)


def plan_channel_dir(data_dir: str | Path, plan_id: str) -> Path:
    """Return the channel directory for *plan_id*, rejecting path traversal."""
    if not isinstance(plan_id, str) or not _PLAN_ID_RE.fullmatch(plan_id):
        raise ValueError(
            "plan_id 必须是 1-200 位且只含字母、数字、点、下划线或连字符的标识"
        )
    return Path(data_dir).expanduser() / _SUPPLEMENT_DIR / plan_id


def _supplements() -> Any:
    """Import the storage module lazily so ``--help`` works before it is installed."""
    from tb import supplements

    return supplements


def _path(plan_dir: Path) -> Path:
    return _supplements().supplement_path(plan_dir)


def _clip(value: Any, width: int) -> str:
    text = str(value if value is not None else "-").replace("\r", " ").replace("\n", " ")
    if len(text) <= width:
        return text
    return text[: max(0, width - 1)] + "…"


def _print_records(plan_id: str, path: Path, records: list[dict[str, Any]]) -> None:
    open_questions = sum(
        record["kind"] == "question" and record["status"] == "open" for record in records
    )
    print(f"plan: {plan_id}")
    print(f"file: {path}")
    print(f"records: {len(records)}  open questions: {open_questions}")
    if not records:
        print()
        print(f"no supplements for plan {plan_id}")
        print(f"add one: tb supplement add {plan_id} '需要补充的说明'")
        return
    ordered = sorted(records, key=lambda item: (item.get("created_at") or "", item["id"]))
    id_width = max(26, max(len(record["id"]) for record in ordered))
    step_width = max(18, max(len(record["step_id"] or "-") for record in ordered))
    print()
    print(
        f"{'ID':<{id_width}} {'KIND':<9} {'STEP':<{step_width}} "
        f"{'STATUS':<10} {'CREATED':<26} CONTENT"
    )
    for record in ordered:
        print(
            f"{_clip(record['id'], id_width):<{id_width}} "
            f"{_clip(record['kind'], 9):<9} "
            f"{_clip(record['step_id'], step_width):<{step_width}} "
            f"{_clip(record['status'], 10):<10} "
            f"{_clip(record['created_at'], 26):<26} "
            f"{_clip(record['content'], _CONTENT_LIMIT)}"
        )


def _load(plan_dir: Path, plan_id: str) -> list[dict[str, Any]]:
    return _supplements().list(plan_dir, plan_id=plan_id)


def _add(plan_dir: Path, plan_id: str, content: str) -> dict[str, Any]:
    content = content.strip()
    if not content:
        raise ValueError("content 不能为空；用法: tb supplement add PLAN_ID CONTENT")
    return _supplements().append(
        plan_dir,
        plan_id,
        step_id=None,
        kind="note",
        content=content,
        status="answered",
    )


def _answer(
    plan_dir: Path, plan_id: str, question_id: str, content: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Answer one open question atomically under the storage lock.

    Returns ``(answer_record, question_record)``.  The answer id is
    deterministic so an interrupted retry can heal the question snapshot
    instead of creating a second answer.
    """
    question_id = question_id.strip()
    content = guardrails.redact_payload(content.strip())
    if not question_id:
        raise ValueError("question_id 不能为空")
    if not content:
        raise ValueError("content 不能为空；用法: tb supplement answer PLAN_ID QUESTION_ID CONTENT")

    store = _supplements()
    path = store.supplement_path(plan_dir)
    # Reuse the storage lock and append helpers so the answer and the
    # question's status snapshot are one critical section.  The public
    # append() takes the same lock itself and is deliberately not nested here.
    with store._exclusive_lock(path.parent):
        current = store.dedupe(store._read_records(path))
        question = next(
            (
                item
                for item in current
                if item["plan_id"] == plan_id and item["id"] == question_id
            ),
            None,
        )
        if question is None:
            raise ValueError(f"问题不存在: {question_id}")
        if question["kind"] != "question":
            raise ValueError(f"记录 {question_id} 不是问题（kind={question['kind']}），不能回答")
        if question["status"] in store.TERMINAL_STATUSES:
            raise ValueError(f"问题 {question_id} 已处于终态 {question['status']}，不能回答")

        answer_id = f"answer-{question_id}"
        existing = next(
            (
                item
                for item in current
                if item["plan_id"] == plan_id and item["id"] == answer_id
            ),
            None,
        )
        if existing is not None and existing["kind"] != "answer":
            raise ValueError(f"记录 {answer_id} 已存在且不是 answer，不能用固定回答 ID")
        if existing is not None and existing["step_id"] != question["step_id"]:
            raise ValueError(f"记录 {answer_id} 绑定的 step 与问题不一致")
        if existing is not None and existing["content"] != content:
            raise ValueError(f"问题 {question_id} 已有不同的回答；如需更正请提交新的 note")
        if existing is not None and question["status"] == "answered":
            return existing, question

        if existing is None:
            existing = store._build_record(
                plan_id=plan_id,
                step_id=question["step_id"],
                kind="answer",
                content=content,
                record_id=answer_id,
                status="answered",
                created_at=None,
                consumed_at=None,
                now=store._now_iso(),
            )
            store._append_line(path, existing)
        if question["status"] == "open":
            question = dict(question)
            question["status"] = "answered"
            question["consumed_at"] = None
            store._append_line(path, question)
        return existing, question


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tb supplement",
        description=(
            "补充信息通道：note / question / answer 统一追加写入计划目录下的 "
            "supplement.jsonl。"
        ),
        epilog=(
            "commands:\n  "
            + "\n  ".join(COMMANDS)
            + "\n\nplan channel: <TB_DATA_DIR>/supplements/<plan_id>/supplement.jsonl"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="action", required=True, metavar="{add,list,answer}")

    add = subparsers.add_parser(
        "add",
        help="注入一条计划级 note（用户随时可用）",
        description="注入一条计划级 note；写入 supplement.jsonl，状态为 answered。",
        epilog="example: tb supplement add tb-20261209-100000-ab12cd '验收以 README 为准'",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add.add_argument("plan_id", metavar="PLAN_ID", help="计划 ID（规划任务的 task id）")
    add.add_argument("content", metavar="CONTENT", help="补充正文；含空格时请加引号")

    show = subparsers.add_parser(
        "list",
        help="查看某计划的 note / question / answer 及状态",
        description="查看某计划补充记录的当前状态（坏行自动跳过）。",
        epilog="example: tb supplement list tb-20261209-100000-ab12cd --json",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    show.add_argument("plan_id", metavar="PLAN_ID", help="计划 ID（规划任务的 task id）")
    show.add_argument("--json", action="store_true", help="输出记录数组的 JSON")

    answer = subparsers.add_parser(
        "answer",
        help="回答执行中提出的问题",
        description=(
            "回答一个 open 状态的 question；answer 继承问题的 step_id，"
            "并把问题推进为 answered。"
        ),
        epilog=(
            "example: tb supplement answer tb-20261209-100000-ab12cd "
            "question-001 'Python 3.9 及以上'"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    answer.add_argument("plan_id", metavar="PLAN_ID", help="计划 ID（规划任务的 task id）")
    answer.add_argument(
        "question_id", metavar="QUESTION_ID", help="问题记录 ID（来自 supplement list）"
    )
    answer.add_argument("content", metavar="CONTENT", help="回答正文；含空格时请加引号")
    return parser


def cmd_supplement(argv: list[str], data_dir: str | Path) -> int:
    """Run one supplement subcommand.  Returns a process exit code."""
    parser = _build_parser()
    if not argv:
        parser.print_help(sys.stderr)
        return 2
    args = parser.parse_args(argv)
    plan_dir = plan_channel_dir(data_dir, args.plan_id)

    if args.action == "add":
        record = _add(plan_dir, args.plan_id, args.content)
        print(f"added supplement {record['kind']} {record['id']} for plan {args.plan_id}")
        print(f"status: {record['status']}; file: {_path(plan_dir)}")
        return 0

    if args.action == "list":
        from tb.step_input import coordinate

        coordinate(Path(data_dir), args.plan_id, autostart=True)
        records = _load(plan_dir, args.plan_id)
        if args.json:
            print(json.dumps(records, ensure_ascii=False, indent=2))
            return 0
        _print_records(args.plan_id, _path(plan_dir), records)
        return 0

    if args.action == "answer":
        from tb.step_input import QUESTION_PREFIX, coordinate

        if args.question_id.strip().startswith(QUESTION_PREFIX):
            _, answer = coordinate(Path(data_dir), args.plan_id, answer_id=args.question_id.strip(),
                                   content=args.content.strip(), autostart=True)
            print(f"accepted answer {answer['id']} for plan {args.plan_id}; step requeued")
            return 0
        answer, question = _answer(plan_dir, args.plan_id, args.question_id, args.content)
        print(
            f"answered question {question['id']} with supplement {answer['id']} "
            f"for plan {args.plan_id}"
        )
        print(f"question status: {question['status']}; file: {_path(plan_dir)}")
        return 0

    parser.print_help(sys.stderr)
    return 2


__all__ = ["COMMANDS", "cmd_supplement", "plan_channel_dir"]
