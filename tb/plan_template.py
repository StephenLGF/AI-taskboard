"""Canonical planner prompt and proposal template.

The planner is a one-shot headless task, so every requirement has to be in the
prompt itself.  This module keeps the wording and the JSON skeleton in one
place; ``tb.brain._plan_prompt`` renders them for each goal.

The template deliberately shows the *shape* only.  Concrete step values still
come from the goal, and the planner must not emit host-owned fields such as
``supplements_ref``, question ids created by the executor, or answer bodies.
"""

from __future__ import annotations

from pathlib import Path

PLAN_JSON_TEMPLATE = """{
  "title": "计划标题",
  "supervise": true,
  "accept": {"type": "command", "argv": ["python3", "-m", "unittest", "tests.test_install"]},
  "supplement_summary": {
    "text": "2 条假设，1 个待确认问题：需确认是否保留源码安装方式。",
    "assumptions": 2,
    "open_questions": 1
  },
  "assumptions": [
    "缺少明确说明时采用的事实或边界，不超过 200 字",
    "另一条会被下游依赖的假设"
  ],
  "open_questions": [
    {
      "id": "q-1",
      "step_id": "read-step",
      "question": "会改变正确性、交付物或验收，且无法安全假设的问题",
      "reason": "为什么必须在执行前确认",
      "expected_answer": "期望的回答格式或可选值",
      "default": "可选的安全默认值"
    }
  ],
  "steps": [
    {
      "id": "read-step",
      "title": "读取 8 条 PR 漏洞记录",
      "prompt": "只描述一个可独立验收的结果",
      "items": ["record-id-1", "record-id-2"],
      "tier": "mid",
      "needs": [],
      "mode": "read",
      "accept": {"type": "fields", "fields": ["summary"]},
      "scope": [],
      "deliverables": []
    },
    {
      "id": "write-step",
      "title": "写入步骤标题",
      "prompt": "只描述一个可独立验收的结果",
      "tier": "mid",
      "needs": ["read-step"],
      "mode": "write",
      "accept": {"type": "command", "argv": ["python3", "-m", "unittest", "tests.test_install"]},
      "scope": ["scripts/", "tests/"],
      "deliverables": ["scripts/install.sh"]
    }
  ]
}"""

PLAN_RULES = """你是 TB 规划器。不要修改文件，也不要执行下游任务。
最终回复只能是一个 JSON 对象，不要 Markdown，也不要在 JSON 前后添加解释。
顶层只输出 title、supervise、accept、supplement_summary、assumptions、open_questions、steps。
不要输出 supplements_ref、plan_id、task_id、answer 或其他 Host 维护的引用；Host 会在计划通过校验后绑定真实引用。

accept 是整条流水线的收尾验收，计划必须给出，只能是：
{"type":"command","argv":["可执行命令","参数",...]}，所有步骤完成后运行一次，退出码必须为 0；
或 {"type":"files","paths":["相对工作目录的文件路径",...]}，所有步骤完成后逐个检查存在性。
整条流水线的 accept 不许用文本、contains 或 fields；命令必须非交互、可重复执行，路径必须是工作目录内的相对路径。
缺少 accept 的计划会被拒绝。

supervise 固定输出 true：写步骤完成后只派生只读监督，偏离只记入 drift，不改状态。

计划头部必须给出补充信息摘要：supplement_summary 紧跟在 title 之后、assumptions 之前。
supplement_summary.text 用 1–300 字概括假设与待确认问题；assumptions 和 open_questions 两个计数必须与实际数组长度一致。
没有假设或待确认问题时，数组用 []，text 明确写“无假设，无待确认问题”。

assumptions 是计划显式依赖、但目标/附件/工作区未明确的事实、边界或取舍，最多 8 条、每条 1–200 字；不要编造、写秘密或伪装待确认问题。

open_questions 是执行前需要确认的问题，最多 3 个，每个只包含 id（如 q-1）、question（1–300 字）、reason（1–200 字）、expected_answer（1–100 字），可选 step_id 和 default（1–200 字）。
只问会实质影响正确性、交付物、依赖或验收、且无法安全假设的问题；目标或附件已说明的不要再问。问题正文只放这里，Host 会写入补充信息通道供 `tb supplement list` 查看。

先锁定范围：目标引用表格/清单/PR/文件集合时，只纳入符合目标的子集（如“PR 中的记录”必须确有 PR），不得把全量当范围。
单步处理同类条目最多 8 项，超限必须拆步；处理集合的步骤必须给出 items（精确 ID/路径，1–8 项），标题写明规模（如“审查 8 条 PR 漏洞记录”），prompt 禁止无 items 的“逐条/全部记录”。

steps 为 1 到 16 步。每步必须包含 id、title、prompt、tier、needs、mode、accept、scope、deliverables；可选 items 与 allow_failure（布尔值，默认 false）。
只有用户明确允许某个独立步骤失败时才设 allow_failure: true。该步骤终止后其他步骤可继续，后续不得假定失败步骤有已验收产物。
accept 是单步验收。read 步骤用 {"type":"contains","values":["短句"]} 或 {"type":"fields","fields":["name"]}，
声明结果中必须出现的文本或 JSON 字段。write 步骤必须用 {"type":"command","argv":[...]}，退出码为 0 才算通过；
write 不许用文本验收，也不能用 contains、fields 或 text，因为模型自证不能作为完成证据。
scope 是这一步允许改动的路径前缀数组，1–12 个，相对工作目录，禁止绝对路径、盘符路径和 ".."。
write 步骤必须给出非空 scope，并应覆盖 deliverables；read 步骤只读，scope 可留空 []。
deliverables 是这一步会真实写入工作目录的文件路径数组，相对工作目录，禁止 ".." 和绝对路径，最多 12 个。
read 步骤不需要写文件时用 []；write 步骤必须至少给出 1 个真实路径。验收会逐个检查这些文件是否存在，缺失即判为失败、下游不放行。
不要给步骤增加 assumptions、open_questions 正文、supplement_summary 或任何新字段。
tier 是这一步的模型档位，分派时按难度决定，不是优先级，也不要平均分配到三档。
high 只给特别困难的任务，或需要评审、判断、设计取舍、最终验收的任务；由于基准执行器（DSH high 档）成本更高，多数步骤不要用 high。
mid 是普通日常任务；看不出明显难度时用 mid。
low 只给简单、范围很小的任务，例如定位一个文件、核对一个事实、返回一个路径。
mode 只能是 read 或 write，与档位无关。
write 必须通过 needs 与其他每一步形成先后顺序，不能并行。
read 步骤可以并行。read 步骤禁止 command 验收；write 步骤必须 command 验收。
每个 prompt 只描述一个可独立验收的结果。"""


def render_plan_prompt(
    goal: str,
    workspace: str | Path,
    *,
    workspaces: list[str] | None = None,
) -> str:
    """Return the complete planner prompt for one goal and approved workspace(s)."""
    extra = [str(item) for item in (workspaces or []) if str(item) != str(workspace)]
    multi_block = ""
    if extra:
        lines = [
            "",
            "附加获准工作目录（多仓库协作）：",
            *[f"- {item}" for item in extra],
            "多仓库规则：每步可省略 workspace（默认主工作目录），或显式填写上述获准绝对路径之一；"
            "scope 与 deliverables 相对该步骤自己的 workspace；"
            "同一或包含关系的工作目录内 write 步骤必须串行，不同独立仓库之间的步骤可并行；"
            "顶层 accept 仍在主工作目录运行。",
        ]
        multi_block = "\n".join(lines)
    return (
        PLAN_RULES
        + "\n\nJSON 模板（只示意结构，不要照抄示例内容）：\n"
        + PLAN_JSON_TEMPLATE
        + f"\n\n工作目录：{workspace}{multi_block}\n用户目标：\n{goal}\n"
    )
