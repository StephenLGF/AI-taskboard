from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "dsh-plugin" / "client.js"


def node_executable() -> str | None:
    node = shutil.which("node")
    if not node:
        return None
    try:
        # Resolve version-manager shims before a deliberately restricted PATH.
        return subprocess.check_output(
            [node, "--eval", "process.stdout.write(process.execPath)"],
            text=True,
            timeout=10,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return node


NODE = node_executable()


def source() -> str:
    return CLIENT.read_text(encoding="utf-8")


def slice_between(text: str, start: str, end: str) -> str:
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


def conversation_elapsed_source(text: str) -> str:
    return slice_between(text, "  const formatDuration =", "  const taskTimingTitle =")


def conversation_state_source(text: str) -> str:
    labels = slice_between(text, "  const LABELS = {", "  const ACCEPT =")
    state = slice_between(text, "  const ATTENTION_STATES =", "  function applyPlugin(")
    return labels + "\n" + state


def home_source(text: str) -> str:
    return slice_between(text, "    function Home({", "    function Graph(")


def actions_source(text: str) -> str:
    return slice_between(text, "    function ConversationActions(", "    function Home({")


def call_span(text: str, open_paren: int) -> tuple[int, int]:
    depth = 0
    quote = ""
    index = open_paren
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in "'\"`":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0:
                return open_paren, index + 1
        index += 1
    raise AssertionError("unbalanced call starting at offset %d" % open_paren)


class HomeConversationMarkupTests(unittest.TestCase):
    def test_history_list_exposes_attention_markup(self) -> None:
        text = source()
        for marker in ("tbc-convoreason", "tbc-convoalert"):
            self.assertIn(marker, text)
        self.assertIn("需处理", text)
        self.assertIn("conversationState", text)
        self.assertIn('"data-attention"', text)
        self.assertNotIn("item.task_status === \"canceled\" ? \"canceled\" : item.status", text)

    def test_labels_cover_blocking_states(self) -> None:
        text = source()
        for marker in ('blocked: "已阻塞"', 'waiting_input: "等待回答"', 'failed: "失败"', 'rejected: "验收未通过"'):
            self.assertIn(marker, text)


class HomeConversationActionTests(unittest.TestCase):
    def test_inline_actions_are_wired_to_existing_host_actions(self) -> None:
        text = source()
        for marker in ("tbc-convoactions", "重跑", "AI 验证", "review_step", "retryable"):
            self.assertIn(marker, text)
        actions = actions_source(text)
        self.assertIn('request("pipeline_retry", { body: { id: actions.pipeline_id } })', actions)
        self.assertIn('request("step_review", { body: { id: actions.pipeline_id, step: actions.review_step, tier: rememberedReviewQueue() } })', actions)
        self.assertIn("useAction(refresh)", actions)
        self.assertIn('"重跑中…"', actions)
        self.assertIn('"验证中…"', actions)
        self.assertIn("已重新排队", actions)
        self.assertIn("已发起 AI 验证", actions)

    def test_actions_cannot_nest_inside_the_selection_button(self) -> None:
        home = home_source(source())
        self.assertIn("tbc-convoactions", home)
        self.assertIn("tbc-convoitem", home)
        buttons = [match.start() for match in re.finditer(r'className: "tbc-convobtn"', home)]
        self.assertEqual(len(buttons), 1)
        start = home.rindex('h("button"', 0, buttons[0])
        _, end = call_span(home, home.index("(", start + 1))
        inside = home[start:end]
        self.assertIn("aria-pressed", inside)
        self.assertNotIn("tbc-convoactions", inside)
        self.assertNotIn("ConversationActions", inside)
        self.assertGreater(home.index("tbc-convoactions"), end)


class PlanTimelineMetaTests(unittest.TestCase):
    def test_timeline_exposes_metadata_and_blocking_markup(self) -> None:
        text = source()
        for marker in ("tbc-convometa", "tbc-convoblock", "开始时间", "完成时间", "总用时"):
            self.assertIn(marker, text)
        timeline = slice_between(text, "    function PlanTimeline(", "    const HOME_PLAN_KEY")
        for marker in ("开始时间", "完成时间", "总用时", "规划用时", "步骤进度", "最近更新",
                       "conversationElapsed(plan, now)", "progress.attention"):
            self.assertIn(marker, timeline)
        self.assertIn("openPipeline(itemPipeline)", timeline)
        self.assertIn("h(Status", timeline)


@unittest.skipUnless(NODE, "Node is required for conversationElapsed checks")
class ConversationElapsedTests(unittest.TestCase):
    def run_elapsed(self, assertions: str) -> None:
        program = conversation_elapsed_source(source()) + "\nconst assert = require('node:assert/strict');\n" + assertions
        subprocess.run([NODE, "--eval", program], check=True, timeout=15)

    def test_completed_plan_stops_at_finish_time(self) -> None:
        self.run_elapsed(
            """
const plan = { created_at: '2026-01-01T00:00:00Z', progress: {
  started_at: '2026-01-01T00:00:00Z', finished_at: '2026-01-01T00:10:30Z',
}};
assert.equal(conversationElapsed(plan, Date.parse('2026-01-02T00:00:00Z')), '10 分 30 秒');
"""
        )

    def test_in_progress_plan_counts_to_now(self) -> None:
        self.run_elapsed(
            """
const plan = { progress: { started_at: '2026-01-01T00:00:00Z', finished_at: null } };
assert.equal(conversationElapsed(plan, Date.parse('2026-01-01T00:05:00Z')), '5 分');
assert.equal(conversationElapsed(plan, Date.parse('2026-01-01T00:06:05Z')), '6 分 5 秒');
"""
        )

    def test_missing_start_time_yields_empty_elapsed(self) -> None:
        self.run_elapsed(
            """
assert.equal(conversationElapsed({}, 123), '');
assert.equal(conversationElapsed(null, 123), '');
assert.equal(conversationElapsed({ created_at: '', progress: { started_at: '', finished_at: '' } }, 123), '');
assert.equal(conversationElapsed({ created_at: '2026-01-01T00:00:00Z', progress: { finished_at: '2026-01-01T00:03:00Z' } }, 123), '3 分');
"""
        )


@unittest.skipUnless(NODE, "Node is required for conversationState checks")
class ConversationStateTests(unittest.TestCase):
    def run_state(self, assertions: str) -> None:
        program = conversation_state_source(source()) + "\nconst assert = require('node:assert/strict');\n" + assertions
        subprocess.run([NODE, "--eval", program], check=True, timeout=15)

    def test_missing_progress_falls_back_to_plan_status(self) -> None:
        self.run_state(
            """
const plan = { status: 'running', task_status: 'running' };
const view = conversationState(plan);
assert.equal(view.state, 'running');
assert.equal(view.label, '执行中');
assert.equal(view.done, 0);
assert.equal(view.total, 0);
assert.equal(view.needsAttention, false);
assert.equal(view.reason, '');

const noPlan = conversationState(null);
assert.equal(noPlan.state, '');
assert.equal(noPlan.needsAttention, false);
"""
        )

    def test_running_reports_done_over_total(self) -> None:
        self.run_state(
            """
const view = conversationState({ status: 'running', progress: {
  state: 'running', done: 2, total: 5, attention: [],
}});
assert.equal(view.state, 'running');
assert.equal(view.tone, 'active');
assert.equal(view.done, 2);
assert.equal(view.total, 5);
assert.equal(view.needsAttention, false);
assert.equal(view.reason, '');
"""
        )

    def test_blocked_carries_truncated_reason(self) -> None:
        self.run_state(
            """
const error = 'E'.repeat(200);
const view = conversationState({ status: 'blocked', progress: {
  state: 'blocked', done: 1, total: 4, attention: [
    { id: 's1', title: '编写迁移脚本', status: 'failed', error },
  ],
}});
assert.equal(view.state, 'blocked');
assert.equal(view.label, '已阻塞');
assert.equal(view.tone, 'danger');
assert.equal(view.needsAttention, true);
assert.equal(view.reason.startsWith('编写迁移脚本：'), true);
assert.equal(Array.from(view.reason).length, 80);
assert.equal(view.reason.endsWith('…'), true);
"""
        )

    def test_waiting_input_needs_attention(self) -> None:
        self.run_state(
            """
const view = conversationState({ progress: {
  state: 'waiting_input', done: 0, total: 2, attention: [
    { id: 's1', title: '确认目标分支', status: 'needs_input', error: '缺少上游仓库地址' },
  ],
}});
assert.equal(view.state, 'waiting_input');
assert.equal(view.label, '等待回答');
assert.equal(view.needsAttention, true);
assert.equal(view.reason, '确认目标分支：缺少上游仓库地址');
assert.equal(view.total, 2);
"""
        )

    def test_done_is_not_attention(self) -> None:
        self.run_state(
            """
const view = conversationState({ progress: {
  state: 'done', done: 3, total: 3, attention: [
    { id: 's1', title: '旧失败', status: 'failed', error: '已重试通过' },
  ],
}});
assert.equal(view.state, 'done');
assert.equal(view.label, '已完成');
assert.equal(view.tone, 'good');
assert.equal(view.needsAttention, false);
assert.equal(view.reason, '');
assert.equal(view.done, 3);
assert.equal(view.total, 3);
"""
        )


if __name__ == "__main__":
    unittest.main()
