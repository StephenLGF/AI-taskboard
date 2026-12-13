"""Turn one user goal into a reviewed high-tier plan and a mid/low pipeline."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any

from tb import supplements
from tb.attachments import attachment_context, save_attachments
from tb.config import task_executor
from tb.paths import TIERS
from tb.pipeline import (
    _is_git_workspace,
    _normalize_gate_accept,
    _step_allow_failure,
    _step_scope,
    normalize_assumptions,
    normalize_open_questions,
    normalize_supplement_summary,
    normalize_supplements_ref,
    submit_pipeline,
    validate_pipeline,
)
from tb.plan_template import render_plan_prompt
from tb.store import FileLock, enqueue_task, find_task, new_task_id, write_task_file
from tb.task_policy import validate_task_prompt
from tb.work_scope import (
    items_block,
    normalize_items,
    scaled_pipeline_title,
    scaled_title,
    validate_bounded_prompt,
)

MAX_STEPS = 16
MAX_GOAL_CHARS = 1200
MAX_WORKSPACES = 8
QUESTION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


def normalize_workspaces(workspace: Any, workspaces: Any = None) -> list[str]:
    """Resolve the primary workspace plus optional approved sibling repositories."""
    if workspace in ("", None):
        raise ValueError("工作目录必填：请指定要修改的目录，TB 不再自动创建临时工作区")
    primary = Path(_text(workspace, "工作目录", 4096)).expanduser()
    if not primary.is_absolute() or not primary.is_dir():
        raise ValueError(f"工作目录必须是已存在的绝对路径: {primary}")
    resolved = [str(primary.resolve())]
    if workspaces in (None, []):
        return resolved
    if not isinstance(workspaces, (list, tuple)):
        raise ValueError("附加工作目录 workspaces 必须是路径数组")
    for raw in workspaces:
        if raw in ("", None):
            continue
        extra = Path(_text(raw, "附加工作目录", 4096)).expanduser()
        if not extra.is_absolute() or not extra.is_dir():
            raise ValueError(f"附加工作目录必须是已存在的绝对路径: {extra}")
        item = str(extra.resolve())
        if item not in resolved:
            resolved.append(item)
        if len(resolved) > MAX_WORKSPACES:
            raise ValueError(f"工作目录总数不能超过 {MAX_WORKSPACES} 个")
    return resolved


def _workspaces_overlap(left: str, right: str) -> bool:
    a, b = Path(left), Path(right)
    return a == b or a in b.parents or b in a.parents


def _text(value: Any, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"{label} 必须为 1–{limit} 字符的文本")
    return value.strip()


def _step_tier(item: dict[str, Any], step_id: str) -> str:
    """Read the step tier, accepting the legacy ``queue`` field as an alias."""
    has_tier = "tier" in item
    has_queue = "queue" in item
    if has_tier and has_queue and item["tier"] != item["queue"]:
        raise ValueError(f"{step_id}：tier 与 queue 别名不一致")
    value = item["tier"] if has_tier else item["queue"]
    if value not in TIERS:
        raise ValueError(f"{step_id}：tier 只能为 high/mid/low")
    return str(value)


def _question_content(question: dict[str, Any]) -> str:
    """Readable channel body for one planner question; metadata stays with it."""
    lines = [
        f"待确认问题：{question['question']}",
        f"原因：{question['reason']}",
        f"期望回答：{question['expected_answer']}",
    ]
    if question.get("default"):
        lines.append(f"默认值：{question['default']}")
    return "\n".join(lines)


def _normalize_plan_questions(
    value: Any, step_ids: set[str]
) -> tuple[list[dict[str, Any]], list[Any]]:
    """Split planner question bodies from schema-level ID references.

    Planner output may carry full question objects so the user can read them in
    ``tb supplement list``.  The plan/pipeline schema itself keeps only refs;
    this function validates bodies, assigns stable ids when omitted, and returns
    ``(bodies, refs)``.  Legacy string refs pass through unchanged.
    """
    if value is None:
        return [], []
    if not isinstance(value, list):
        raise ValueError("open_questions 必须是问题对象或引用数组")
    bodies: list[dict[str, Any]] = []
    refs: list[Any] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if isinstance(item, str):
            refs.append(item)
            continue
        if not isinstance(item, dict):
            raise ValueError("open_questions 的每一项必须是问题对象或引用")
        if "question" not in item:
            if any(key in item for key in ("reason", "expected_answer", "default")):
                raise ValueError(f"第 {index + 1} 个问题缺少 question 正文")
            refs.append(dict(item))
            continue
        question_id = str(item.get("id") or f"q-{index + 1}").strip()
        if not QUESTION_ID.fullmatch(question_id):
            raise ValueError(f"问题 ID {question_id!r} 必须是 1–64 位字母、数字、点、下划线或连字符")
        if question_id in seen:
            raise ValueError(f"问题 ID 重复: {question_id}")
        seen.add(question_id)
        question = _text(item.get("question"), f"{question_id} 问题", 300)
        reason = _text(item.get("reason"), f"{question_id} 原因", 200)
        expected = _text(item.get("expected_answer"), f"{question_id} 期望回答", 100)
        step_id = item.get("step_id")
        if step_id in ("", None):
            step_id = None
        elif not isinstance(step_id, str) or step_id not in step_ids:
            raise ValueError(f"{question_id} 的 step_id 必须是已有步骤 ID")
        default = item.get("default")
        if default is not None:
            if not isinstance(default, str) or not default.strip() or len(default.strip()) > 200:
                raise ValueError(f"{question_id} 的 default 必须为 1–200 字符的文本")
            default = default.strip()
        body = {
            "id": question_id,
            "question": question,
            "reason": reason,
            "expected_answer": expected,
        }
        if step_id:
            body["step_id"] = step_id
        if default:
            body["default"] = default
        bodies.append(body)
        ref: dict[str, Any] = {"question_id": question_id}
        if step_id:
            ref["step_id"] = step_id
        refs.append(ref)
    return bodies, refs


def _planned_isolation(document: dict[str, Any]) -> str:
    """Default new single-repository code plans to one Host-owned worktree."""
    steps = document.get("steps") or []
    primary = document["workspace"]
    if not any(step.get("mode") == "write" for step in steps):
        return "shared"
    if any((step.get("workspace") or primary) != primary for step in steps):
        return "shared"
    if any(step.get("allow_failure") and step.get("mode") != "read" for step in steps):
        # Allowed failures need an isolated dirty checkout, not a shared one.
        return "shared"
    return "shared_worktree" if _is_git_workspace(primary) else "shared"


def normalize_proposal(value: Any, workspace: Any, *, workspaces: Any = None) -> dict[str, Any]:
    """Require a small declarative DAG in the user-selected workspace(s).

    This is deliberately more restrictive than the external/manual API. Within
    any overlapping workspace, write steps must be ordered relative to *every*
    other step in that workspace; read steps and steps targeting distinct
    sibling repositories may run in parallel. Runtime filesystem policy is
    separate from this scheduling constraint.

    The plan header may carry ``supplement_summary``, ``assumptions`` and
    ``open_questions``; it must carry a whole-pipeline ``accept`` (a command or
    a list of files checked after every step finishes). Planner questions arrive
    as small objects with readable text so the Host can write them to the
    supplement channel; the normalized proposal/document keeps only question-ID
    references. ``supplements_ref`` is host-owned and defaults to ``None``.
    Unknown keys are ignored rather than rejected. Per-step acceptance is
    stricter: write steps require a command (``argv``) and a non-empty scope,
    while read steps keep the text-based ``contains``/``fields`` forms.
    """
    if not isinstance(value, dict) or "title" not in value or "steps" not in value:
        raise ValueError("规划必须包含 title 和 steps；其余字段可选")
    if "delivery" in value:
        raise ValueError("delivery 只能由可信的直接提交方声明，规划模型不能开启交付阶段")
    allowed_workspaces = normalize_workspaces(workspace, workspaces)
    primary_workspace = allowed_workspaces[0]
    allowed_set = set(allowed_workspaces)
    accept = _normalize_gate_accept(value.get("accept"))
    if accept is None:
        raise ValueError("计划必须给出整条流水线的 accept（可执行命令或文件清单）")
    raw = value["steps"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_STEPS:
        raise ValueError(f"规划需要 1–{MAX_STEPS} 步")
    assumptions = normalize_assumptions(value.get("assumptions"))
    steps: list[dict[str, Any]] = []
    for item in raw:
        required = {"id", "title", "prompt", "needs", "mode", "accept"}
        tier_fields = {"tier", "queue"}
        if not isinstance(item, dict) or not required <= set(item) or not (set(item) & tier_fields):
            raise ValueError("步骤必须包含 id、title、prompt、tier（旧输入可用 queue）、needs、mode、accept；其余字段可选")
        step_id = _text(item["id"], "步骤 ID", 48)
        tier = _step_tier(item, step_id)
        mode = item["mode"]
        if mode not in ("read", "write"):
            raise ValueError(f"{step_id}：mode 只能为 read/write，tier 只能为 high/mid/low")
        needs = item["needs"]
        if not isinstance(needs, list) or len(needs) >= MAX_STEPS or not all(isinstance(n, str) for n in needs):
            raise ValueError(f"{step_id}：needs 必须是步骤 ID 列表")
        step_accept = _step_accept(item["accept"], mode, step_id)
        scope = _step_scope(item.get("scope"), step_id)
        if mode == "write" and not scope:
            raise ValueError(f"{step_id}：write 步骤必须声明 scope（工作目录内的相对路径前缀）")
        raw_step_ws = item.get("workspace")
        if raw_step_ws in (None, ""):
            step_workspace = primary_workspace
        else:
            ws_path = Path(_text(raw_step_ws, f"{step_id} workspace", 4096)).expanduser()
            if not ws_path.is_absolute() or not ws_path.is_dir():
                raise ValueError(f"{step_id}：workspace 必须是已存在的绝对路径: {ws_path}")
            step_workspace = str(ws_path.resolve())
            if step_workspace not in allowed_set:
                raise ValueError(f"{step_id}：workspace 不在获准工作目录列表内: {step_workspace}")
        user_prompt = _text(item["prompt"], "任务提示词", 3700)
        items = normalize_items(item.get("items"), step_id)
        validate_bounded_prompt(user_prompt, items, step_id)
        step_title = scaled_title(_text(item["title"], "步骤标题", 100), items)
        step_doc: dict[str, Any] = {
            "id": step_id,
            "title": step_title,
            "prompt": user_prompt,
            "items": items,
            "tier": tier,
            "mode": mode,
            "needs": list(dict.fromkeys(needs)),
            "accept": step_accept,
            "scope": scope,
            "open_questions": normalize_open_questions(
                item.get("open_questions"), label=f"{step_id} open_questions"
            ),
            "supplements_ref": normalize_supplements_ref(
                item.get("supplements_ref"), label=f"{step_id} supplements_ref"
            ),
            "deliverables": _deliverables(item.get("deliverables"), step_id, mode),
        }
        if raw_step_ws not in (None, ""):
            step_doc["workspace"] = step_workspace
        if _step_allow_failure(item, step_id):
            step_doc["allow_failure"] = True
        if item.get("executor") is not None:
            step_doc["executor"] = task_executor(item.get("executor"))
        steps.append(step_doc)
    plan_questions, question_refs = _normalize_plan_questions(
        value.get("open_questions"), {s["id"] for s in steps}
    )
    document_open_questions = normalize_open_questions(question_refs)
    document_supplements_ref = normalize_supplements_ref(value.get("supplements_ref"))
    supplement_summary = normalize_supplement_summary(
        value.get("supplement_summary"), assumptions, document_open_questions
    )
    document = {
        "title": scaled_pipeline_title(_text(value["title"], "流水线标题", 100), steps),
        "supervise": bool(value.get("supervise", True)),
        "accept": accept,
        "supplement_summary": supplement_summary,
        "assumptions": assumptions,
        "workspace": primary_workspace,
        "workspaces": allowed_workspaces,
        "open_questions": document_open_questions,
        "supplements_ref": document_supplements_ref,
        "steps": [{**s, "prompt": _execution_prompt(s)} for s in steps],
    }
    # Isolation is Host-owned operational policy, not planner free text.
    document["isolation"] = _planned_isolation(document)
    validate_pipeline(document)
    by_id = {s["id"]: s for s in steps}
    ancestors: dict[str, set[str]] = {}

    def upstream(step_id: str) -> set[str]:
        if step_id not in ancestors:
            ancestors[step_id] = {a for n in by_id[step_id]["needs"] for a in (upstream(n) | {n})}
        return ancestors[step_id]

    for step in steps:
        if step["mode"] != "write":
            continue
        a = step["id"]
        ws_a = step.get("workspace") or primary_workspace
        for b in by_id:
            if a == b:
                continue
            if not _workspaces_overlap(ws_a, by_id[b].get("workspace") or primary_workspace):
                continue
            if b not in upstream(a) and a not in upstream(b):
                raise ValueError(f"{a} 和 {b} 不能在同一工作区并行：至少一步会修改文件，请补充依赖")
    return {
        "proposal": {
            "title": document["title"],
            "accept": accept,
            "supplement_summary": supplement_summary,
            "assumptions": assumptions,
            "open_questions": document_open_questions,
            "supplements_ref": document_supplements_ref,
            "steps": steps,
        },
        "plan_questions": plan_questions,
        "document": document,
    }


def _step_accept(value: Any, mode: str, step_id: str) -> dict[str, Any]:
    """Validate per-step acceptance; write steps may only be command-gated."""
    if not isinstance(value, dict):
        raise ValueError(f"{step_id}：accept 必须是对象")
    kind = value.get("type")
    if mode == "write":
        if kind != "command":
            raise ValueError(
                f"{step_id}：write 步骤的验收必须是 command（argv），文本验收会变成模型自证"
            )
        argv = value.get("argv")
        if (
            not isinstance(argv, list)
            or not argv
            or not all(isinstance(item, str) and item.strip() for item in argv)
        ):
            raise ValueError(f"{step_id}：command 验收必须给出非空 argv 字符串数组")
        result: dict[str, Any] = {"type": "command", "argv": [item.strip() for item in argv]}
        timeout = value.get("timeout_seconds")
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
                raise ValueError(f"{step_id}：command 验收 timeout_seconds 必须是大于 0 的数字")
            result["timeout_seconds"] = timeout
        return result
    if kind not in ("contains", "fields"):
        raise ValueError(
            f"{step_id}：read 步骤的验收必须声明非空 contains.values 或 fields.fields，不允许命令验收"
        )
    key = "fields" if kind == "fields" else "values"
    rules = value.get(key)
    if not isinstance(rules, list) or not 1 <= len(rules) <= 8:
        raise ValueError(
            f"{step_id}：read 步骤的验收必须声明非空 contains.values 或 fields.fields，不允许命令验收"
        )
    return {"type": kind, key: [_text(rule, "验收项", 120) for rule in rules]}


def _execution_prompt(step: dict[str, Any]) -> str:
    prefix = ("只读任务；不要修改文件或外部状态。" if step["mode"] == "read" else
              "仅在获准的工作目录和下述范围内操作。")
    if step["mode"] == "write":
        prefix += "允许改动的路径前缀：" + "、".join(step["scope"]) + "。"
    accept = step["accept"]
    if accept["type"] == "fields":
        suffix = "返回 JSON 对象，须有非空字段：" + "、".join(accept["fields"])
    elif accept["type"] == "contains":
        suffix = "结果需包含：" + "、".join(accept["values"])
    else:
        suffix = "运行命令并通过（退出码 0）：" + json.dumps(accept["argv"], ensure_ascii=False)
    scope = items_block(step.get("items") or [])
    prompt = f"{prefix}\n{scope}{step['prompt']}\n\n验收：{suffix}"
    validate_task_prompt(prompt, label=f"{step['id']} prompt")
    return prompt


def _plan_prompt(goal: str, workspace: Path, *, workspaces: list[str] | None = None) -> str:
    return render_plan_prompt(goal, workspace, workspaces=workspaces)


def _parse_object(result: str) -> dict[str, Any]:
    text = result.strip()
    if text.startswith("```"):
        lines = [line for line in text.splitlines() if not line.startswith("```")]
        text = "\n".join(lines).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("高档结果不是 JSON 对象")
        try:
            value = json.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError("高档结果不是 JSON 对象") from exc
    if not isinstance(value, dict):
        raise ValueError("高档结果不是 JSON 对象")
    return value


def submit_goal(
    goal: Any,
    workspace: Any,
    data_dir: Path,
    attachments: Any = None,
    *,
    workspaces: Any = None,
    tier: str = "high",
    executor: str | None = None,
) -> dict[str, Any]:
    """Queue one high-tier planning task. It does not create execution steps."""
    if tier not in TIERS:
        raise ValueError("tier 必须是 high、mid 或 low")
    resolved_executor = task_executor(executor) if executor is not None else None
    text = _text(goal, "目标", MAX_GOAL_CHARS)
    allowed_workspaces = normalize_workspaces(workspace, workspaces)
    resolved = Path(allowed_workspaces[0])
    extra_workspaces = allowed_workspaces[1:]
    input_dir, manifest = save_attachments(attachments, data_dir)
    owned = input_dir.parent if input_dir else None
    try:
        input_path = str(input_dir) if input_dir else None
        meta: dict[str, Any] = {
            "workspace": str(resolved),
            **({"extra_workspaces": extra_workspaces} if extra_workspaces else {}),
            "plan": {
                "status": "planning",
                "goal": text,
                "workspace": str(resolved),
                "workspaces": allowed_workspaces,
                "pipeline_id": None,
                "error": None,
                "title": None,
                **({"input_dir": input_path, "attachments": manifest} if input_path else {}),
            },
            "accept": {"type": "fields", "fields": ["title", "accept", "steps"]},
        }
        if resolved_executor is not None:
            meta["executor"] = resolved_executor
        task = enqueue_task(
            tier,
            "规划：" + text[:48],
            _plan_prompt(text, resolved, workspaces=allowed_workspaces) + attachment_context(input_path),
            data_dir,
            meta=meta,
        )
    except (ValueError, OSError):
        if owned is not None:
            shutil.rmtree(owned)
        raise
    from tb.worker import maybe_autostart

    maybe_autostart(tier, data_dir)
    return task


def _deliverables(value: Any, step_id: str, mode: str) -> list[str]:
    """A write step must name the files it leaves behind; paths stay inside the workspace."""
    if value in (None, "", []):
        if mode == "write":
            raise ValueError(f"{step_id}：write 步骤必须声明 deliverables（工作目录内的相对文件路径）")
        return []
    if not isinstance(value, list) or len(value) > 12:
        raise ValueError(f"{step_id}：deliverables 必须是 1–12 个相对路径的数组")
    result = []
    for item in value:
        path = str(item or "").strip()
        if not path or path in (".", ".."):
            raise ValueError(f"{step_id}：deliverables 不能是空路径")
        if len(path) > 240:
            raise ValueError(f"{step_id}：deliverables 路径不能超过 240 字符")
        if path.startswith("/") or PurePosixPath(path).is_absolute():
            raise ValueError(f"{step_id}：deliverables 必须是工作目录内的相对路径: {path}")
        if ".." in PurePosixPath(path).parts:
            raise ValueError(f"{step_id}：deliverables 必须是工作目录内的相对路径: {path}")
        if path not in result:
            result.append(path)
    return result


def _store(task: dict[str, Any]) -> None:
    write_task_file(Path(task["_path"]), {key: value for key, value in task.items() if not str(key).startswith("_")})


def preview_plan_acceptance(task: dict[str, Any], result_text: str) -> str | None:
    """Validate a planning task's JSON result without mutating task or pipeline state."""
    plan = task.get("plan")
    if not isinstance(plan, dict) or plan.get("status") != "planning":
        return None
    try:
        proposal = _parse_object(result_text)
        normalize_proposal(proposal, plan.get("workspace"), workspaces=plan.get("workspaces"))
    except ValueError as exc:
        return str(exc)
    return None


def settle_plan(task_id: str, data_dir: Path) -> None:
    """Dispatch a finished planning task through the existing pipeline scheduler."""
    document: dict[str, Any] | None = None
    with FileLock(data_dir):
        task = find_task(task_id, data_dir)
        plan = task.get("plan") if task else None
        if not task or not isinstance(plan, dict) or plan.get("status") != "planning":
            return
        if task.get("status") in {"pending", "running"}:
            return
        if task.get("status") != "done":
            plan["status"] = "failed"
            plan["error"] = task.get("error") or "高档规划失败"
            _store(task)
            return
        try:
            prepared = normalize_proposal(
                _parse_object(str(task.get("result") or "")),
                plan.get("workspace"),
                workspaces=plan.get("workspaces"),
            )
        except ValueError as exc:
            plan["status"] = "rejected"
            plan["error"] = str(exc)
            _store(task)
            return
        proposal = prepared["proposal"]
        plan["status"] = "dispatching"
        plan["title"] = proposal["title"]
        plan["assumptions"] = proposal["assumptions"]
        plan["supplement_summary"] = proposal["supplement_summary"]
        plan["open_questions"] = proposal["open_questions"]
        plan["questions"] = prepared["plan_questions"]
        plan["error"] = None
        _store(task)
        document = prepared["document"]
    assert document is not None

    # Bind one channel to the pipeline id before compiling.  The Host, not the
    # model, owns the reference and writes the readable question bodies.
    pipeline_id = "pl-" + new_task_id().removeprefix("tb-")
    channel_dir = data_dir / "supplements" / pipeline_id
    questions = prepared["plan_questions"]
    created_channel = False
    try:
        if questions:
            created_channel = True
            for question in questions:
                supplements.append(
                    channel_dir,
                    pipeline_id,
                    step_id=question.get("step_id"),
                    kind="question",
                    content=_question_content(question),
                    id=question["id"],
                    status="open",
                )
            document["supplements_ref"] = f"supplements/{pipeline_id}/supplement.jsonl"
        else:
            document["supplements_ref"] = None
        pipeline = submit_pipeline(
            document, data_dir, input_dir=plan.get("input_dir"), pipeline_id=pipeline_id,
            trusted=False,
        )
    except (OSError, ValueError) as exc:
        if created_channel:
            shutil.rmtree(channel_dir, ignore_errors=True)
        with FileLock(data_dir):
            task = find_task(task_id, data_dir)
            plan = task.get("plan") if task else None
            if task and isinstance(plan, dict) and plan.get("status") == "dispatching":
                plan["status"] = "rejected"
                plan["error"] = str(exc)
                _store(task)
        return
    with FileLock(data_dir):
        task = find_task(task_id, data_dir)
        plan = task.get("plan") if task else None
        raw_execution = task.get("execution") if task else None
        execution = raw_execution if isinstance(raw_execution, dict) else {}
        if task and isinstance(plan, dict) and plan.get("status") == "dispatching":
            plan["status"] = "dispatched"
            plan["pipeline_id"] = pipeline["id"]
            plan["supplements_ref"] = pipeline.get("supplements_ref")
            plan["error"] = None
            if execution.get("fallback_to"):
                plan["fallback"] = {"from": execution.get("fallback_from"), "to": execution.get("fallback_to")}
            _store(task)
