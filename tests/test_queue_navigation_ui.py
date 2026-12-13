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


def queue_helper_source(text: str) -> str:
    return slice_between(
        text,
        "  // Queue browsing keeps exactly one active row.",
        "  // Home drafts live in sessionStorage",
    )


def queue_source(text: str) -> str:
    return slice_between(text, "    function Queue({", "    function Config({")


def task_detail_source(text: str) -> str:
    return slice_between(text, "    function TaskDetail(", "    function ManualTask(")


def run_node(program: str) -> subprocess.CompletedProcess[str]:
    process = subprocess.run([NODE, "--eval", program], text=True, capture_output=True, timeout=15, check=False)
    if process.returncode != 0:
        raise AssertionError(process.stderr or process.stdout or "node exited non-zero")
    return process


@unittest.skipUnless(NODE, "Node is required for queue navigation checks")
class QueuePureFunctionTests(unittest.TestCase):
    def node(self, body: str) -> None:
        run_node(
            queue_helper_source(source())
            + "\nconst assert = require('node:assert/strict');\n"
            + body
        )

    def test_view_defaults_and_normalization_never_trust_input(self) -> None:
        self.node(
            """
assert.deepEqual(emptyQueueView(), {
  status: 'all', query: '', limit: 18, anchor: '', scrollTop: 0,
});
const valid = normalizeQueueView(JSON.stringify({
  status: 'done', query: '  build  ', limit: 36, anchor: 'task-2', scrollTop: 420.8,
}));
assert.equal(valid.present, true);
assert.equal(valid.corrupt, false);
assert.deepEqual(valid.view, {
  status: 'done', query: '  build  ', limit: 36, anchor: 'task-2', scrollTop: 420,
});
const junk = normalizeQueueView({
  status: 'bogus', query: 7, limit: 'wide', anchor: ['x'], scrollTop: -3,
});
assert.equal(junk.present, true);
assert.deepEqual(junk.view, {
  status: 'all', query: '', limit: 18, anchor: '', scrollTop: 0,
});
const tooLarge = normalizeQueueView({ limit: 99999, query: 'x'.repeat(260), anchor: 'a'.repeat(200) });
assert.equal(tooLarge.view.limit, 360);
assert.equal(tooLarge.view.query.length, 200);
assert.equal(tooLarge.view.anchor.length, 160);
const corrupt = normalizeQueueView('{not json');
assert.equal(corrupt.corrupt, true);
assert.equal(corrupt.present, false);
assert.deepEqual(corrupt.view, emptyQueueView());
assert.equal(normalizeQueueView('').present, false);
assert.equal(normalizeQueueView(null).present, false);
assert.equal(normalizeQueueView([]).present, false);
assert.equal(normalizeQueueView({ status: 'active' }).view.status, 'active');
"""
        )

    def test_view_storage_round_trip_and_failures_are_safe(self) -> None:
        self.node(
            """
const memory = new Map();
const storage = {
  getItem: (key) => memory.has(key) ? memory.get(key) : null,
  setItem: (key, value) => memory.set(key, String(value)),
};
assert.equal(saveQueueView({
  status: 'failed', query: 'flaky', limit: 54, anchor: 'task-9', scrollTop: 300,
}, storage), true);
const loaded = loadQueueView(storage);
assert.equal(loaded.present, true);
assert.deepEqual(loaded.view, {
  status: 'failed', query: 'flaky', limit: 54, anchor: 'task-9', scrollTop: 300,
});
assert.equal(saveQueueView({ status: 'active', limit: 4, scrollTop: -1 }, storage), true);
assert.equal(loadQueueView(storage).view.limit, 18);
assert.equal(loadQueueView(storage).view.scrollTop, 0);
const broken = {
  getItem: () => { throw new Error('blocked'); },
  setItem: () => { throw new Error('blocked'); },
};
assert.equal(loadQueueView(broken).unavailable, true);
assert.deepEqual(loadQueueView(broken).view, emptyQueueView());
assert.equal(saveQueueView({ status: 'all' }, broken), false);
assert.equal(loadQueueView(null).unavailable, true);
"""
        )

    def test_candidate_movement_stops_at_both_boundaries(self) -> None:
        self.node(
            """
assert.equal(queueCandidateIndex(-1, 1, 3), 0);
assert.equal(queueCandidateIndex(0, 1, 3), 1);
assert.equal(queueCandidateIndex(1, 1, 3), 2);
assert.equal(queueCandidateIndex(2, 1, 3), 2);
assert.equal(queueCandidateIndex(2, -1, 3), 1);
assert.equal(queueCandidateIndex(1, -1, 3), 0);
assert.equal(queueCandidateIndex(0, -1, 3), 0);
assert.equal(queueCandidateIndex(99, -1, 3), 2);
assert.equal(queueCandidateIndex(-7, 1, 3), 0);
assert.equal(queueCandidateIndex(1, 0, 3), 1);
assert.equal(queueCandidateIndex(1, NaN, 3), 1);
assert.equal(queueCandidateIndex(-1, 1, 0), -1);
assert.equal(queueCandidateIndex(0, -1, 0), -1);
assert.equal(queueCandidateIndex(NaN, 1, 2), 0);
assert.equal(queueCandidateIndex(0, 1, NaN), -1);
"""
        )

    def test_filters_search_and_selection_stay_predictable(self) -> None:
        self.node(
            """
const all = [
  { id: 'a', title: 'Alpha', status: 'pending', updated_at: '2026-01-02' },
  { id: 'b', title: 'beta', status: 'done', updated_at: '2026-01-04' },
  { id: 'r', title: 'Review me', status: 'done', updated_at: '2026-01-03' },
  { id: 'c', title: 'Gamma', status: 'failed', updated_at: '2026-01-01' },
];
const statusOf = (task) => task.id === 'r' ? 'reviewing' : task.status;
assert.deepEqual(filterQueueTasks(all, 'all', '', statusOf).map((task) => task.id), ['b', 'r', 'a', 'c']);
assert.deepEqual(filterQueueTasks(all, 'active', '', statusOf).map((task) => task.id), ['r', 'a']);
assert.deepEqual(filterQueueTasks(all, 'reviewing', '', statusOf).map((task) => task.id), ['r']);
assert.deepEqual(filterQueueTasks(all, 'done', '', statusOf).map((task) => task.id), ['b']);
assert.deepEqual(filterQueueTasks(all, 'all', '  GA ', statusOf).map((task) => task.id), ['c']);
assert.deepEqual(filterQueueTasks(all, 'all', 'REVIEW', statusOf).map((task) => task.id), ['r']);
assert.deepEqual(filterQueueTasks(all, 'all', 'b', statusOf).map((task) => task.id), ['b']);
assert.deepEqual(filterQueueTasks(all, 'bogus', '', statusOf).length, 4);
assert.deepEqual(filterQueueTasks(null, 'all', '', statusOf), []);
assert.equal(queueTaskMatches(null, 'all', '', statusOf), false);
assert.deepEqual(reconcileQueueSelection('a', 'b', ['b', 'c']), { selected: '', anchor: 'b' });
assert.deepEqual(reconcileQueueSelection('a', 'b', ['a', 'c']), { selected: 'a', anchor: 'a' });
assert.deepEqual(reconcileQueueSelection('x', 'b', ['c']), { selected: '', anchor: 'c' });
assert.deepEqual(reconcileQueueSelection('x', 'b', []), { selected: '', anchor: '' });
assert.deepEqual(reconcileQueueSelection('a', 'b', null), { selected: '', anchor: '' });
"""
        )

    def test_key_actions_move_open_close_and_ignore_typing_targets(self) -> None:
        self.node(
            """
const row = { tagName: 'BUTTON' };
assert.deepEqual(queueKeyAction({ key: 'ArrowDown', target: row }, 0, 3, false), { action: 'move', index: 1 });
assert.deepEqual(queueKeyAction({ key: 'ArrowUp', target: row }, 1, 3, false), { action: 'move', index: 0 });
assert.deepEqual(queueKeyAction({ key: 'ArrowDown', target: row }, 2, 3, false), { action: 'move', index: 2 });
assert.deepEqual(queueKeyAction({ key: 'ArrowUp', target: row }, 0, 3, false), { action: 'move', index: 0 });
assert.deepEqual(queueKeyAction({ key: 'ArrowDown', target: row }, -1, 3, false), { action: 'move', index: 0 });
assert.deepEqual(queueKeyAction({ key: 'ArrowUp', target: row }, -1, 3, false), { action: 'move', index: 2 });
assert.deepEqual(queueKeyAction({ key: 'Enter', target: row }, 1, 3, false), { action: 'open', index: 1 });
assert.deepEqual(queueKeyAction({ key: 'Enter', target: row }, 99, 3, false), { action: 'open', index: 0 });
assert.deepEqual(queueKeyAction({ key: 'Escape', target: row }, 1, 3, true), { action: 'close', index: 1 });
assert.deepEqual(queueKeyAction({ key: 'Escape', target: row }, 1, 3, false), { action: 'none', index: -1 });
assert.deepEqual(queueKeyAction({ key: 'ArrowDown', target: row }, -1, 0, false), { action: 'none', index: -1 });
assert.deepEqual(queueKeyAction({ key: 'ArrowUp', target: row }, 0, 0, false), { action: 'none', index: -1 });
assert.deepEqual(queueKeyAction({ key: 'Enter', target: row }, -1, 0, false), { action: 'none', index: -1 });
assert.deepEqual(queueKeyAction({ key: 'Escape', target: row }, -1, 0, true), { action: 'close', index: -1 });
for (const target of [{ tagName: 'INPUT' }, { tagName: 'SELECT' }, { tagName: 'TEXTAREA' }, { isContentEditable: true }]) {
  for (const key of ['ArrowDown', 'ArrowUp', 'Enter', 'Escape']) {
    assert.deepEqual(queueKeyAction({ key, target }, 1, 3, true), { action: 'ignore', index: -1 });
  }
}
assert.deepEqual(queueKeyAction({ key: 'ArrowDown', target: row, ctrlKey: true }, 1, 3, false), { action: 'ignore', index: -1 });
assert.deepEqual(queueKeyAction({ key: 'ArrowUp', target: row, altKey: true }, 1, 3, false), { action: 'ignore', index: -1 });
assert.deepEqual(queueKeyAction({ key: 'Enter', target: row, metaKey: true }, 1, 3, false), { action: 'ignore', index: -1 });
assert.deepEqual(queueKeyAction({ key: 'Tab', target: row }, 1, 3, false), { action: 'ignore', index: -1 });
assert.deepEqual(queueKeyAction({ target: row }, 1, 3, false), { action: 'ignore', index: -1 });
assert.equal(queueTypingTarget({ nodeName: 'input' }), true);
assert.equal(queueTypingTarget({ tagName: 'BUTTON' }), false);
assert.equal(queueTypingTarget(null), false);
"""
        )


class QueueWiringTests(unittest.TestCase):
    def test_list_rows_use_roving_focus_and_one_key_handler(self) -> None:
        queue = queue_source(source())
        for marker in (
            'role: "listbox"',
            '"aria-label": "任务列表"',
            "onKeyDown: handleListKeys",
            "tabIndex: shown.length ? -1 : 0",
            'tabIndex: task.id === activeId ? 0 : -1',
            '"data-task-id": task.id',
            '"data-active": task.id === activeId',
            '"aria-selected": task.id === activeId',
            "queueKeyAction(event, ids.indexOf(targetId), ids.length, !!selected)",
            'result.action === "move"',
            'result.action === "open"',
            'result.action === "close"',
            "event.preventDefault()",
            "event.stopPropagation()",
            "focusRow(id)",
            "if (result.action === \"ignore\" || result.action === \"none\") return;",
        ):
            self.assertIn(marker, queue)
        self.assertGreaterEqual(queue.count("event.preventDefault()"), 3)

    def test_enter_opens_detail_and_escape_returns_focus_to_the_same_row(self) -> None:
        text = source()
        queue = queue_source(text)
        close_body = slice_between(queue, "      function closeDetail() {", "      function handleListKeys(")
        self.assertIn("const id = selected || anchor;", close_body)
        self.assertIn('setSelected("")', close_body)
        self.assertIn("setAnchor(id)", close_body)
        self.assertIn("setTimeout(() => focusRow(id), 0)", close_body)
        self.assertIn("openDetail(ids[result.index], true)", queue)
        self.assertIn('panel?.querySelector(".tbc-sectionhead button")', queue)
        self.assertIn("panelRef: detail", queue)
        self.assertIn("close: closeDetail", queue)
        detail = task_detail_source(text)
        for marker in (
            "panelRef",
            "ref: panelRef",
            "tabIndex: -1",
            "queueTypingTarget(event.target)",
            'if (event.key !== "Escape"',
            "event.stopPropagation()",
            "close();",
            '"aria-label": "任务详情"',
            '"aria-label": "关闭任务详情"',
            "执行情况",
            "中间产物",
        ):
            self.assertIn(marker, detail)
        self.assertIn('h(Button, { onClick: close, "aria-label": "关闭任务详情" }, "关闭")', detail)

    def test_filters_and_search_do_not_force_page_scrolls(self) -> None:
        queue = queue_source(source())
        self.assertNotIn("scrollIntoView", queue)
        apply_body = slice_between(queue, "      function applyFilter(value) {", "      function updateQuery(value) {")
        query_body = slice_between(queue, "      function updateQuery(value) {", "      return h(\"section\"")
        for body in (apply_body, query_body):
            self.assertNotIn("scroll", body)
            self.assertNotIn("root.current", body)
        self.assertIn("setStatus(value)", apply_body)
        self.assertIn("setQuery(value)", query_body)

    def test_session_view_restores_filter_page_anchor_and_scroll(self) -> None:
        queue = queue_source(source())
        for marker in (
            "const [initialView] = useState(() => loadQueueView().view)",
            "requested ? \"all\" : initialView.status",
            "requested ? \"\" : initialView.query",
            "requested || initialView.anchor || \"\"",
            "initialView.limit",
            "initialView.scrollTop",
            "saveQueueView(liveView.current)",
            'scroller.addEventListener("scroll", onScroll, { passive: true })',
            "requested || !initialView.scrollTop",
            "window.requestAnimationFrame",
            "scroller.scrollTop = initialView.scrollTop",
            "const lastFilter = useRef({ status, query })",
            "if (previous.status === status && previous.query === query) return;",
            "setLimit(QUEUE_PAGE)",
        ):
            self.assertIn(marker, queue)
        self.assertIn("openDetail(id, focusPanel)", queue)
        self.assertIn("function updateQuery(value)", queue)
        self.assertIn("function applyFilter(value)", queue)

    def test_existing_queue_capabilities_and_narrow_focus_layout_remain(self) -> None:
        text = source()
        queue = queue_source(text)
        for marker in (
            "filterQueueTasks(all, status, query, statusOf)",
            "tasks.slice(0, limit)",
            "IntersectionObserver",
            "rootMargin: \"200px 0px\"",
            "setLimit((value) => Math.min(value + QUEUE_PAGE, tasks.length))",
            "加载更多",
            "已显示全部",
            "任务状态筛选",
            "WorkerSwitch",
            "ManualTask",
            "TaskDetail",
            "没有符合条件的任务",
            "队列为空。新建手动任务，或从首页创建流水线。",
            "aria-pressed",
        ):
            self.assertIn(marker, queue)
        detail = task_detail_source(text)
        for marker in (
            '"aria-label": "执行情况"',
            '"aria-label": "中间产物"',
            'h(Data, { label: "Agent 结果"',
            "step && h(\"section\"",
            'task.pipeline_id && h(Button',
        ):
            self.assertIn(marker, detail)
        styles = slice_between(text, "  const STYLES = `", "`;\n  const DONE")
        self.assertIn("@container (max-width: 940px)", styles)
        self.assertIn(".tbc-queuegrid { grid-template-columns: minmax(0, 1fr); }", styles)
        self.assertIn("position: fixed; z-index: 950", styles)
        self.assertIn(".tbc :focus-visible", styles)
        self.assertIn(".tbc-taskrow[data-active=true]", styles)
        self.assertNotIn("display: none", slice_between(styles, ".tbc-taskrow[data-active=true]", "}"))


if __name__ == "__main__":
    unittest.main()
