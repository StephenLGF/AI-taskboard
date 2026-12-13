"""Bounded work-item metadata for planned tasks.

A planner must not hide an unbounded collection inside one step.  When a step
names the items it will handle, this module keeps that list small, makes the
count visible in the title, and renders the exact scope into the task prompt.
"""

from __future__ import annotations

import re
from typing import Any

MAX_ITEMS_PER_STEP = 8
MAX_ITEM_CHARS = 240
MAX_ITEMS_CHARS = 1200

# Phrases that promise per-item work without naming the items.  They are the
# input pattern that produced a 181-record audit as a single 200-call task.
_UNBOUNDED = re.compile(
    r"(逐条(?:审查|检查|核对|分析|判断|读取|验证|处理)|"
    r"每条(?:记录|漏洞|条目|PR|需求)|"
    r"全部记录|所有记录|全量记录|全部\s*\d+\s*条)"
)
_COLLECTION_COUNT = re.compile(
    r"(?:共|全部|所有)?\s*(\d{2,})\s*(?:条|个|项)\s*"
    r"(?:记录|漏洞|条目|PR|需求|文件)"
)
# An imperative followed by a bare total ("处理 181 项") is not covered by
# _COLLECTION_COUNT because it does not name the collected noun.
_REQUIRED_COUNT = re.compile(
    r"(?:处理|审查|检查|核对|分析|判断|读取|验证|审计|覆盖)\s*"
    r"(?:全部|所有|全量)?\s*(\d{2,})\s*(?:条|个|项)"
)
# Any explicit two-digit total, even without the collected noun, so totals like
# "本步有 181 项要处理" cannot slip past when the prompt also asks for action.
_BARE_COUNT = re.compile(r"(\d{2,})\s*(?:条|个|项)")
_ANY_COUNT = re.compile(r"(\d+)\s*(?:条|个|项)")
# Clauses that frame a total as context, or explicitly exclude it from this
# step, must stay acceptable even when the number exceeds one batch.
_CONTEXT = re.compile(
    r"(背景|上下文|全库|总量|总数|总计|整体|总览|仅供参考)"
)
# Clauses that explicitly keep the total out of this step.  These remain
# acceptable even when they also contain demand words ("不要求处理全量").
_NEGATION = re.compile(
    r"(不要求|不需要|无需|不处理|不要处理|不得处理|禁止|"
    r"仅限本步|只处理本步|本步只(?:处理|审|检查|核对)|"
    r"不在本步范围|范围之外|排除在外)"
)
# References that tie per-item work back to the declared batch rather than to
# an unseen collection.
_SCOPE_REFERENCE = re.compile(
    r"(本步|本批|当前步|该步|这一步|items|已声明|声明的|列出的|下列|上述|"
    r"这一批|清单|条目列表|已列明)"
)
_DEMAND = re.compile(
    r"(必须|务必|需要|要求|处理|审查|检查|核对|分析|判断|读取|验证|审计|"
    r"逐条|逐一|每条|全部|所有|全量|覆盖|完成|"
    r"完整(?:审查|处理|检查)|审完|处理完|检查完|核对完|"
    r"不得遗漏|一条不落|全都)"
)
# A demand to sweep a collection, used when the total itself sits in another
# clause.  Generic "需要读取文件" is deliberately not in this set.
_STRONG_DEMAND = re.compile(
    r"(全部|所有|全量|逐条|逐一|每条|覆盖|"
    r"完整(?:审查|处理|检查)|审完|处理完|检查完|核对完|"
    r"不得遗漏|一条不落|全都)"
)
_CLAUSE_SPLIT = re.compile(r"[，,；;。！？!?\n]")


def normalize_items(value: Any, step_id: str) -> list[str]:
    """Return a small, ordered list of exact item identifiers."""
    if value in (None, "", []):
        return []
    if not isinstance(value, list):
        raise ValueError(f"{step_id}：items 必须是条目 ID/路径数组")
    if len(value) > MAX_ITEMS_PER_STEP:
        raise ValueError(
            f"{step_id}：items 最多 {MAX_ITEMS_PER_STEP} 项；"
            "更大范围必须拆成多个步骤"
        )
    result: list[str] = []
    total = 0
    for raw in value:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(f"{step_id}：items 的每一项必须是非空文本")
        text = raw.strip()
        if len(text) > MAX_ITEM_CHARS:
            raise ValueError(f"{step_id}：items 单项不能超过 {MAX_ITEM_CHARS} 字符")
        if text in result:
            raise ValueError(f"{step_id}：items 不能重复: {text}")
        result.append(text)
        total += len(text)
    if total > MAX_ITEMS_CHARS:
        raise ValueError(f"{step_id}：items 合计不能超过 {MAX_ITEMS_CHARS} 字符")
    return result


def validate_bounded_prompt(prompt: str, items: list[str], step_id: str) -> None:
    """Reject an unbounded collection step that does not name its items.

    A declared item list only bounds the work when the prompt stays inside it.
    A one-item step whose prompt still orders "必须处理 181 项" is contradictory
    and must be rejected, while "逐条处理本步 items" and totals introduced as
    background stay valid.
    """
    if not items:
        if _UNBOUNDED.search(prompt):
            raise ValueError(
                f"{step_id}：prompt 描述了逐条/全量处理，但未声明 items；"
                f"请拆成每步最多 {MAX_ITEMS_PER_STEP} 项的批次"
            )
        for match in _COLLECTION_COUNT.finditer(prompt):
            if int(match.group(1)) > MAX_ITEMS_PER_STEP:
                _reject_collection_count(step_id, match.group(1), 0)
        return

    for clause in _CLAUSE_SPLIT.split(prompt):
        clause = clause.strip()
        if not clause or _NEGATION.search(clause):
            continue
        if _CONTEXT.search(clause) and not (
            _DEMAND.search(clause) or _UNBOUNDED.search(clause)
        ):
            continue
        scoped = _SCOPE_REFERENCE.search(clause)
        counts = [
            match.group(1)
            for pattern in (_COLLECTION_COUNT, _REQUIRED_COUNT, _BARE_COUNT)
            for match in pattern.finditer(clause)
        ]
        # "从 181 条中只处理 1 条" mentions a total but scopes the action to a
        # batch; the small count in the same clause keeps it valid.
        scoped_batch = scoped and any(
            int(match.group(1)) <= MAX_ITEMS_PER_STEP
            for match in _ANY_COUNT.finditer(clause)
        )
        for count in counts:
            if (
                int(count) > MAX_ITEMS_PER_STEP
                and _DEMAND.search(clause)
                and not scoped_batch
            ):
                _reject_collection_count(step_id, count, len(items))
        if _UNBOUNDED.search(clause) and not scoped:
            raise ValueError(
                f"{step_id}：prompt 仍要求逐条/全量处理，但本步只声明了 "
                f"{len(items)} 项；请把工作限制在 items 内或拆成多个步骤"
            )
        if _STRONG_DEMAND.search(clause) and not scoped:
            raise ValueError(
                f"{step_id}：prompt 要求覆盖全量，但本步只声明了 "
                f"{len(items)} 项；请把工作限制在 items 内或拆成多个步骤"
            )


def _reject_collection_count(step_id: str, count: str, declared: int) -> None:
    prefix = (
        f"本步只声明了 {declared} 项"
        if declared
        else f"单步最多 {MAX_ITEMS_PER_STEP} 项"
    )
    raise ValueError(
        f"{step_id}：prompt 提到 {count} 个条目，{prefix}；"
        "请把范围收敛到本步 items，或拆成多个步骤"
    )


def scaled_title(title: str, items: list[str]) -> str:
    """Make the exact item count visible without changing a useful title."""
    if not items:
        return title
    count = len(items)
    suffix = f"（{count} 项）"
    if re.search(r"（\d+ 项）$", title):
        title = re.sub(r"（\d+ 项）$", "", title).rstrip()
    elif re.search(rf"(?<!\d){count}(?!\d)", title):
        return title
    if len(title) + len(suffix) > 100:
        title = title[: 100 - len(suffix)].rstrip()
    return title + suffix


def scaled_pipeline_title(title: str, steps: list[dict[str, Any]]) -> str:
    """Make the declared total workload visible without double-counting.

    The total is the number of *distinct* item IDs across steps.  Exact string
    equality is intentional: ``record-1`` in two steps is one item, while
    ``Record-1`` is a different ID.  Step titles keep their own per-step count.
    """
    seen: set[str] = set()
    for step in steps:
        for item in step.get("items") or []:
            if isinstance(item, str):
                seen.add(item)
    total = len(seen)
    if not total:
        return title
    suffix = f"（共 {total} 项）"
    if re.search(r"（共 \d+ 项）$", title):
        title = re.sub(r"（共 \d+ 项）$", "", title).rstrip()
    elif _COLLECTION_COUNT.search(title):
        return title
    if len(title) + len(suffix) > 100:
        title = title[: 100 - len(suffix)].rstrip()
    return title + suffix


def items_block(items: list[str]) -> str:
    """Exact scope block prepended to the task prompt."""
    if not items:
        return ""
    lines = [f"本步范围（共 {len(items)} 项，不得扩展到其他条目）："]
    lines.extend(f"- {item}" for item in items)
    return "\n".join(lines) + "\n"


def normalize_scope(value: Any, step_id: str) -> tuple[list[str], str]:
    """Normalize items, validate that the prompt is bounded, and scale the title."""
    items = normalize_items(value.get("items"), step_id)
    prompt = str(value.get("prompt") or "")
    validate_bounded_prompt(prompt, items, step_id)
    title = scaled_title(str(value.get("title") or "").strip(), items)
    return items, title
