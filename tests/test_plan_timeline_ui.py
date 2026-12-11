from __future__ import annotations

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


def timeline_source(text: str) -> str:
    return slice_between(text, "    function PlanTimeline(", "    const HOME_PLAN_KEY")


def helper_source(text: str) -> str:
    return slice_between(text, "    function planOutputChanges(", "    function PlanTimeline(")


def goal_source(text: str) -> str:
    return slice_between(
        text,
        'hasPipeline && h("section", { className: "tbc-convogoalcheck"',
        "            plan.fallback?.to",
    )


class PlanTimelineMarkupTests(unittest.TestCase):
    def test_outputs_block_lists_files_bytes_and_changes(self) -> None:
        timeline = timeline_source(source())
        helpers = helper_source(source())
        for marker in (
            "tbc-convoutputs",
            "交付产物",
            "tbc-convoutputlist",
            "tbc-convoutput",
            "tbc-convofiles",
            "tbc-convofilepath",
            "tbc-convofilesize",
            'file.size + " B"',
            "tbc-node-delta",
            "tbc-delta-add",
            "tbc-delta-mod",
            "tbc-delta-del",
            "还有 ",
            '" 项"',
        ):
            self.assertIn(marker, timeline)
        # The bounded view is derived from progress.outputs, not local files.
        self.assertIn("progress.outputs", helpers)
        self.assertIn("function planOutputView(progress, limit = 6)", helpers)
        self.assertIn("remaining:", helpers)
        self.assertIn("planOutputView(progress)", timeline)
        self.assertNotIn("FileReader", timeline)
        self.assertNotIn("readFile", timeline)

    def test_goal_check_block_warns_acks_and_never_blocks(self) -> None:
        timeline = timeline_source(source())
        helpers = helper_source(source())
        goal = goal_source(timeline)
        for marker in (
            "tbc-convogoalcheck",
            "目标核对",
            "最近核对",
            "未发现偏离",
            "标记已核对",
            "tbc-convoblock",
            '"data-level"',
            "critical",
            "h(Data",
            "goalCheckLabel",
            "disabled: checkAction.pending",
        ):
            self.assertIn(marker, goal)
        for level in ("warning", "critical"):
            self.assertIn(level, helpers)
        self.assertIn(
            'request("pipeline_check", { body: { id: pipelineId, ack: true } })',
            timeline,
        )
        self.assertIn("useAction(refresh)", timeline)
        self.assertNotIn("pipeline_retry", goal)
        self.assertNotIn("step_review", goal)

    def test_blocks_are_gated_on_a_pipeline(self) -> None:
        timeline = timeline_source(source())
        self.assertIn("const hasPipeline = Boolean(pipeline || pipelineId);", timeline)
        self.assertIn("plan.progress.outputs", timeline)
        self.assertIn("plan.progress.drift", timeline)
        self.assertIn("goal_check", timeline)
        self.assertEqual(timeline.count('hasPipeline && h("section"'), 2)


@unittest.skipUnless(NODE, "Node is required for plan timeline helper checks")
class PlanTimelineHelperTests(unittest.TestCase):
    def run_helpers(self, assertions: str) -> None:
        program = (
            helper_source(source())
            + "\nconst assert = require('node:assert/strict');\n"
            + assertions
        )
        subprocess.run([NODE, "--eval", program], check=True, timeout=15)

    def test_outputs_are_bounded_to_six_and_report_remainder(self) -> None:
        self.run_helpers(
            """
const plan = { progress: { outputs: [
  { step_id: 's1', title: '构建 API', files: [
    { path: 'src/api.py', size: 1200 }, { path: 'README.md', size: 0 },
  ], changes: { counts: { added: 3, modified: 1, deleted: 2 } } },
  { step_id: 's2', title: '步骤 2', files: [], changes: {
    added: ['a', 'b'], modified: [], deleted: ['c'],
  } },
  { step_id: 's3', title: '步骤 3' },
  { step_id: 's4', title: '步骤 4' },
  { step_id: 's5', title: '步骤 5' },
  { step_id: 's6', title: '步骤 6' },
  { step_id: 's7', title: '步骤 7' },
  { step_id: 's8', title: '步骤 8' },
] } };
const view = planOutputView(plan.progress);
assert.equal(view.total, 8);
assert.equal(view.items.length, 6);
assert.equal(view.remaining, 2);
assert.equal(view.items[0].title, '构建 API');
assert.deepEqual(view.items[0].files, [
  { path: 'src/api.py', size: 1200 }, { path: 'README.md', size: 0 },
]);
assert.deepEqual(view.items[0].changes, { added: 3, modified: 1, deleted: 2 });
assert.deepEqual(view.items[1].changes, { added: 2, modified: 0, deleted: 1 });
assert.equal(view.items[1].files.length, 0);
"""
        )

    def test_output_view_tolerates_partial_or_malformed_progress(self) -> None:
        self.run_helpers(
            """
const empty = planOutputView(null);
assert.equal(empty.total, 0);
assert.equal(empty.items.length, 0);
assert.equal(empty.remaining, 0);
const junk = planOutputView({ outputs: [
  null, 'x',
  { title: '   ', files: [
    { path: '' }, { path: ' p ', size: -3 }, { path: 'q', size: '9' },
  ] },
] });
assert.equal(junk.items.length, 1);
assert.equal(junk.items[0].title, '未命名步骤');
assert.deepEqual(junk.items[0].files, [
  { path: 'p', size: 0 }, { path: 'q', size: 0 },
]);
assert.deepEqual(junk.items[0].changes, { added: 0, modified: 0, deleted: 0 });
assert.equal(planOutputView({ outputs: [] }, 0).items.length, 0);
"""
        )

    def test_drift_view_keeps_only_warning_and_critical_signals(self) -> None:
        self.run_helpers(
            """
const view = planDriftView({ drift: {
  signals: [
    { code: 'info', level: 'information', message: '信息' },
    { code: 'warn', level: 'warning', step_id: 's1', message: '  需要  关注 ' },
    { code: 'crit', level: 'critical', step_id: 's2', message: '严重偏离' },
  ],
  goal_check: { at: '2026-01-01T00:00:00+00:00', note: '已核对' },
} });
assert.equal(view.signals.length, 2);
assert.equal(view.signals[0].level, 'critical');
assert.equal(view.signals[1].level, 'warning');
assert.equal(view.goalCheck.at, '2026-01-01T00:00:00+00:00');
const none = planDriftView(null);
assert.equal(none.signals.length, 0);
assert.equal(none.goalCheck, null);
const malformed = planDriftView({ drift: { signals: 'bad', goal_check: 'bad' } });
assert.deepEqual(malformed.signals, []);
assert.equal(malformed.goalCheck, null);
"""
        )


if __name__ == "__main__":
    unittest.main()
