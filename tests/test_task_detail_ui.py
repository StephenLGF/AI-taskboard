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


def helper_source(text: str) -> str:
    return slice_between(
        text,
        "    const EXECUTION_EVENT_LIMIT",
        "    function TaskDetail(",
    )


def task_detail_source(text: str) -> str:
    return slice_between(
        text,
        "    const EXECUTION_EVENT_LIMIT",
        "    function ManualTask(",
    )


class TaskDetailMarkupTests(unittest.TestCase):
    def test_execution_block_shows_counts_events_and_empty_state(self) -> None:
        detail = task_detail_source(source())
        helpers = helper_source(source())
        for marker in (
            '"aria-label": "执行情况"',
            "执行情况",
            "事件类型",
            "工具调用",
            "最近事件",
            "stderr_tail",
            "没有执行日志",
            "taskExecutionView",
            "task?.execution",
            "execution.types",
            "execution.events",
            "execution.stderrTail",
            "execution.found",
        ):
            self.assertIn(marker, detail)
        for marker in (
            "source.event_types",
            "source.tool_calls",
            "source.event_count",
            "source.events",
            "source.stderr_tail",
            'source.found === true',
        ):
            self.assertIn(marker, helpers)
        # The no-log fallback is the false branch of the execution view.
        self.assertIn('h(Data, { label: "Agent 结果", value: task.result })', detail)

    def test_artifact_block_consumes_step_snapshot_with_ten_item_bounds(self) -> None:
        detail = task_detail_source(source())
        helpers = helper_source(source())
        for marker in (
            '"aria-label": "中间产物"',
            "中间产物",
            "step.files",
            "step.changes",
            "step.artifact",
            "step.deliverables",
            "file.size + \" B\"",
            "artifacts.filesRemaining",
            "prefix + \" \" + label + \" \" + change.total",
            "change.remaining",
        ):
            self.assertIn(marker, detail)
        for marker in (
            "EXECUTION_EVENT_LIMIT = 10",
            "STEP_OUTPUT_LIMIT = 10",
            "source.files",
            "source.changes",
            "source.artifact",
            "source.deliverables",
            "files.slice(0, max)",
            "paths.slice(0, limit)",
            '["added", "created"]',
            '["modified", "changed"]',
            '["deleted", "removed"]',
        ):
            self.assertIn(marker, helpers)
        # No local file reads: the panel only consumes the API snapshot.
        for forbidden in ("FileReader", "readFile", "XMLHttpRequest", "fetch("):
            self.assertNotIn(forbidden, detail + helpers)
        # Raw execution events are not dumped; only redacted summaries are used.
        self.assertNotIn('label: "执行记录"', detail)
        self.assertNotIn("value: task.execution", detail)

    def test_both_blocks_follow_agent_result_and_are_gated_on_step(self) -> None:
        detail = task_detail_source(source())
        agent = detail.index('h(Data, { label: "Agent 结果"')
        execution = detail.index('"aria-label": "执行情况"')
        artifacts = detail.index('"aria-label": "中间产物"')
        self.assertLess(agent, execution)
        self.assertLess(execution, artifacts)
        self.assertIn("const step = task?.step;", detail)
        self.assertIn("const execution = taskExecutionView(task?.execution);", detail)
        self.assertIn("const artifacts = stepArtifactView(step);", detail)
        # Both sections share the same `step &&` guard so an empty step hides them.
        self.assertEqual(detail.count('step && h("section"'), 2)


@unittest.skipUnless(NODE, "Node is required for task detail helper checks")
class TaskDetailHelperTests(unittest.TestCase):
    def run_helpers(self, assertions: str) -> None:
        program = (
            helper_source(source())
            + "\nconst assert = require('node:assert/strict');\n"
            + assertions
        )
        subprocess.run([NODE, "--eval", program], check=True, timeout=15)

    def test_execution_view_bounds_events_and_exposes_counts(self) -> None:
        self.run_helpers(
            """
const events = Array.from({ length: 12 }, (_, index) => ({ index, summary: 'event-' + index }));
const view = taskExecutionView({
  found: true, attempt_id: 'attempt-1', event_count: 12, tool_calls: 2,
  event_types: { system: 1, tool_call: 2, assistant: 3 },
  events, stderr_tail: 'tail', truncated: true,
});
assert.equal(view.found, true);
assert.equal(view.attemptId, 'attempt-1');
assert.equal(view.eventCount, 12);
assert.equal(view.toolCalls, 2);
assert.deepEqual(view.types, [
  { type: 'assistant', count: 3 },
  { type: 'tool_call', count: 2 },
  { type: 'system', count: 1 },
]);
assert.equal(view.events.length, 10);
assert.equal(view.events[0].index, 2);
assert.equal(view.events[9].summary, 'event-11');
assert.equal(view.remaining, 2);
assert.equal(view.stderrTail, 'tail');
assert.equal(view.truncated, true);
"""
        )

    def test_execution_view_degrades_to_no_log_on_missing_or_junk_data(self) -> None:
        self.run_helpers(
            """
const empty = taskExecutionView(null);
assert.equal(empty.found, false);
assert.equal(empty.eventCount, 0);
assert.equal(empty.toolCalls, 0);
assert.deepEqual(empty.types, []);
assert.deepEqual(empty.events, []);
assert.equal(empty.stderrTail, '');
assert.equal(empty.truncated, false);
const junk = taskExecutionView({
  found: true, event_count: 3, tool_calls: 'bad',
  event_types: { good: 2, bad: 'x', zero: 0 },
  events: ['x', { index: 4 }, { summary: '  s  ' }],
});
assert.equal(junk.types.length, 1);
assert.equal(junk.types[0].type, 'good');
assert.equal(junk.events.length, 3);
assert.equal(junk.events[0].index, 0);
assert.equal(junk.events[0].summary, 'unknown');
assert.equal(junk.events[1].index, 4);
assert.equal(junk.events[2].summary, 's');
assert.equal(junk.toolCalls, 0);
assert.equal(junk.stderrTail, '');
"""
        )

    def test_artifact_view_bounds_files_and_each_change_list(self) -> None:
        self.run_helpers(
            """
const files = Array.from({ length: 12 }, (_, index) => ({
  path: 'src/f' + index, size: (index + 1) * 10,
}));
const view = stepArtifactView({
  files,
  changes: {
    counts: { added: 12, modified: 2, deleted: 0 },
    added: Array.from({ length: 12 }, (_, index) => 'src/a' + index),
    modified: ['b', 'a'], deleted: [],
  },
  artifact: 'artifact text',
  deliverables: [' d1 ', '', null, 'd2'],
});
assert.equal(view.files.length, 10);
assert.equal(view.filesTotal, 12);
assert.equal(view.filesRemaining, 2);
assert.deepEqual(view.files[0], { path: 'src/f0', size: 10 });
assert.equal(view.files[9].path, 'src/f9');
assert.equal(view.changes.added.paths.length, 10);
assert.equal(view.changes.added.total, 12);
assert.equal(view.changes.added.remaining, 2);
assert.deepEqual(view.changes.modified.paths, ['b', 'a']);
assert.equal(view.changes.deleted.total, 0);
assert.equal(view.artifact, 'artifact text');
assert.deepEqual(view.deliverables, ['d1', 'd2']);
"""
        )

    def test_artifact_view_tolerates_aliases_and_empty_step(self) -> None:
        self.run_helpers(
            """
const alias = stepArtifactView({
  files: [{ path: '' }, { path: ' p ', size: -3 }, { path: 'q', size: '9' }],
  changes: { created: ['c'], modified: ['m'], removed: ['r'] },
  deliverables: 'bad',
});
assert.deepEqual(alias.files, [
  { path: 'p', size: 0 }, { path: 'q', size: 9 },
]);
assert.deepEqual(alias.changes.added.paths, ['c']);
assert.deepEqual(alias.changes.modified.paths, ['m']);
assert.deepEqual(alias.changes.deleted.paths, ['r']);
assert.equal(alias.artifact, '');
assert.deepEqual(alias.deliverables, []);
const empty = stepArtifactView(null);
assert.deepEqual(empty.files, []);
assert.equal(empty.filesTotal, 0);
assert.equal(empty.filesRemaining, 0);
assert.deepEqual(empty.changes.added.paths, []);
assert.equal(empty.changes.added.total, 0);
assert.equal(empty.artifact, '');
assert.deepEqual(empty.deliverables, []);
"""
        )


if __name__ == "__main__":
    unittest.main()
