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


def refresh_helper_source(text: str) -> str:
    return slice_between(
        text,
        "  // Refresh requests are sequenced",
        "  // Home drafts live in sessionStorage",
    )


def app_source(text: str) -> str:
    return slice_between(text, "    function App({ initial", "    function ConsolePanel() {")


def refresh_source(text: str) -> str:
    app = app_source(text)
    return slice_between(
        app,
        "      const refresh = useCallback",
        "      useEffect(() => {\n        refresh(REFRESH_MODES.background);",
    )


def graph_source(text: str) -> str:
    return slice_between(text, "    function Graph(", "    function StepDrawer(")


def run_node(program: str) -> subprocess.CompletedProcess[str]:
    process = subprocess.run([NODE, "--eval", program], text=True, capture_output=True, timeout=15, check=False)
    if process.returncode != 0:
        raise AssertionError(process.stderr or process.stdout or "node exited non-zero")
    return process


@unittest.skipUnless(NODE, "Node is required for refresh sequencing checks")
class RefreshPureFunctionTests(unittest.TestCase):
    def node(self, body: str) -> None:
        run_node(
            refresh_helper_source(source())
            + "\nconst assert = require('node:assert/strict');\n"
            + body
        )

    def test_modes_and_ticket_sequences_are_normalized(self) -> None:
        self.node(
            """
assert.equal(normalizeRefreshMode('manual'), 'manual');
assert.equal(normalizeRefreshMode('background'), 'background');
for (const value of [undefined, null, '', 'poll', 'MANUAL', ' manual', 1, {}, []]) {
  assert.equal(normalizeRefreshMode(value), 'background');
}
assert.deepEqual(nextRefreshTicket(0, 'manual'), { seq: 1, mode: 'manual' });
assert.deepEqual(nextRefreshTicket(4.9, 'background'), { seq: 5, mode: 'background' });
assert.deepEqual(nextRefreshTicket(-3, 'manual'), { seq: 1, mode: 'manual' });
for (const value of [NaN, Infinity, -Infinity, '4', null, undefined, {}]) {
  assert.deepEqual(nextRefreshTicket(value, 'manual'), { seq: 1, mode: 'manual' });
}
assert.equal(refreshTicketIsCurrent(2, { seq: 2 }), true);
assert.equal(refreshTicketIsCurrent(3, { seq: 2 }), false);
assert.equal(refreshTicketIsCurrent(2, { seq: '2' }), false);
assert.equal(refreshTicketIsCurrent(2, null), false);
assert.equal(refreshTicketIsCurrent(2, {}), false);
"""
        )

    def test_out_of_order_responses_are_stale_and_failures_stay_retryable(self) -> None:
        self.node(
            """
const background = nextRefreshTicket(0, 'background');
const manual = nextRefreshTicket(background.seq, 'manual');
assert.equal(background.seq, 1);
assert.equal(manual.seq, 2);
// The background response arrives after the manual request started.
assert.equal(refreshOutcome(manual.seq, background, false), 'stale');
assert.equal(refreshOutcome(manual.seq, manual, false), 'fresh');
// A stale failure must not replace the visible banner state either.
assert.equal(refreshOutcome(manual.seq, background, true), 'stale');
assert.equal(refreshOutcome(manual.seq, manual, true), 'failed');
assert.notEqual(refreshOutcome(manual.seq, manual, true), 'fresh');
const third = nextRefreshTicket(manual.seq, 'background');
assert.equal(refreshOutcome(third.seq, manual, false), 'stale');
assert.equal(refreshOutcome(third.seq, third, false), 'fresh');
"""
        )

    def test_manual_feedback_is_short_and_background_feedback_is_silent(self) -> None:
        self.node(
            """
const manual = { seq: 3, mode: 'manual' };
assert.equal(refreshFeedback(manual, 'pending'), '正在刷新…');
assert.equal(refreshFeedback(manual, 'success', '09:05:07'), '已刷新 · 09:05:07');
assert.equal(refreshFeedback(manual, 'success'), '已刷新');
assert.equal(refreshFeedback(manual, 'failure'), '刷新失败 · 已保留现有内容');
assert.equal(refreshFeedback({ seq: 3, mode: 'background' }, 'pending'), '');
assert.equal(refreshFeedback({ seq: 3, mode: 'background' }, 'failure'), '');
assert.equal(refreshFeedback(null, 'failure'), '');
assert.equal(refreshFeedback({ seq: 3 }, 'pending'), '');
assert.equal(refreshClock(new Date(2026, 0, 2, 3, 4, 5)), '03:04:05');
assert.equal(refreshClock(new Date(2026, 0, 2, 3, 4, 5).getTime()), '03:04:05');
assert.equal(refreshClock(undefined), '');
assert.equal(refreshClock('not-a-date'), '');
"""
        )

    def test_scroll_offsets_are_normalized_for_snapshots(self) -> None:
        self.node(
            """
assert.deepEqual(refreshScrollOffset({ scrollTop: 10, scrollLeft: 2 }), { top: 10, left: 2 });
assert.deepEqual(refreshScrollOffset({ scrollTop: '8', scrollLeft: -3 }), { top: 8, left: -3 });
assert.deepEqual(refreshScrollOffset({ scrollTop: NaN, scrollLeft: undefined }), { top: 0, left: 0 });
assert.deepEqual(refreshScrollOffset({ scrollTop: Infinity, scrollLeft: 'x' }), { top: 0, left: 0 });
assert.deepEqual(refreshScrollOffset({}), { top: 0, left: 0 });
assert.deepEqual(refreshScrollOffset(null), { top: 0, left: 0 });
"""
        )


class RefreshWiringTests(unittest.TestCase):
    def test_background_refresh_keeps_visible_data_and_never_shows_full_page_loading(self) -> None:
        app = app_source(source())
        refresh = refresh_source(source())
        self.assertIn("if (requestMode === REFRESH_MODES.background && inFlight.current) return;", refresh)
        self.assertIn("if (requestMode === REFRESH_MODES.manual && inFlight.current?.mode === REFRESH_MODES.manual) return;", refresh)
        self.assertIn("if (inFlight.current) inFlight.current.controller.abort();", refresh)
        self.assertEqual(refresh.count("setLoading(true)"), 1)
        manual_branch = slice_between(refresh, "        if (requestMode === REFRESH_MODES.manual) {", "        try {")
        self.assertIn("setLoading(true)", manual_branch)
        # New data is published only after the latest-ticket guard; failure
        # paths keep the old screen and never clear it.
        self.assertLess(
            refresh.index('refreshOutcome(latest.current, ticket, false) !== "fresh"'),
            refresh.index("setData(next);"),
        )
        catch = slice_between(refresh, "        } catch (failure) {", "        } finally {")
        self.assertNotIn("setData", catch)
        self.assertNotIn("setData(null)", refresh)
        self.assertIn("!data && !error && h(Empty", app)
        self.assertNotIn("loading && h(Empty", app)
        self.assertIn('h("div", { hidden: page !== "home", className: "tbc-homehost" }', app)

    def test_manual_refresh_has_visible_but_unobtrusive_feedback_and_retry(self) -> None:
        app = app_source(source())
        refresh = refresh_source(source())
        tools = slice_between(app, 'h("div", { className: "tbc-tools" }', 'h("div", { className: "tbc-content"')
        for marker in ("tbc-refreshstate", 'role: "status"', '"aria-live": "polite"', '"aria-atomic": "true"'):
            self.assertIn(marker, tools)
        self.assertIn('"aria-busy": loading || undefined', tools)
        self.assertIn('disabled: loading', tools)
        self.assertIn('onClick: () => refresh(REFRESH_MODES.manual)', tools)
        banner = slice_between(app, 'error && h("div", { className: "tbc-banner" }', '!data && !error')
        self.assertIn('"重试"', banner)
        self.assertIn('refresh(REFRESH_MODES.manual)', banner)
        self.assertIn('manualNote(ticket, "pending")', refresh)
        self.assertIn('manualNote(ticket, "success", refreshClock(new Date()))', refresh)
        self.assertIn('manualNote(ticket, "failure")', refresh)
        self.assertIn('window.setTimeout(() => setRefreshNote({ phase: "idle", text: "" }), 3200)', refresh)

    def test_context_is_captured_before_the_request_and_restored_after_commit(self) -> None:
        text = source()
        app = app_source(text)
        refresh = refresh_source(text)
        self.assertIn("const snapshot = captureViewContext();", refresh)
        self.assertLess(refresh.index("const snapshot = captureViewContext();"), refresh.index('await request("overview"'))
        self.assertIn("restoreAfterCommit(snapshot)", refresh)
        self.assertLess(refresh.index("setData(next);"), refresh.index("restoreAfterCommit(snapshot);"))
        self.assertIn('querySelectorAll("[data-refresh-keep]")', app)
        self.assertIn("snapshot.touched", app)
        self.assertIn("removeEventListener(type, listener)", app)
        self.assertIn("document.activeElement !== focus.element", app)
        self.assertIn("elsewhere", app)
        self.assertIn("changed", app)
        self.assertIn("focus({ preventScroll: true })", app)
        self.assertIn("setSelectionRange(focus.start, focus.end, focus.direction)", app)
        self.assertIn("window.requestAnimationFrame(apply)", app)
        self.assertIn('"data-refresh-keep": true', slice_between(text, "h(\"div\", { className: \"tbc-stream\"", "plan ? h(PlanTimeline"))
        self.assertIn('"data-refresh-keep": true', graph_source(text))
        self.assertIn('"data-refresh-keep": true', slice_between(text, 'h("div", { className: "tbc-pipeline-list"', 'filtered.length'))
        self.assertIn('"data-refresh-keep": true', slice_between(text, 'h("div", { className: "tbc-drawerbody"', 'originalError'))

    def test_graph_zoom_pan_and_page_selections_survive_data_updates(self) -> None:
        text = source()
        graph = graph_source(text)
        self.assertIn("const fittedId = useRef(\"\")", graph)
        self.assertIn("if (fittedId.current === pipeline.id) return;", graph)
        self.assertIn("}, [pipeline.id]);", graph)
        self.assertNotIn("}, [pipeline.id, graph.width]);", graph)
        self.assertIn('"data-refresh-keep": true', graph)
        self.assertIn("function fit(minimum = .45, maximum = 1.25)", graph)
        # Selection lives in the page component and is not reset by a refresh.
        pipeline = slice_between(text, "    function Pipeline({", "    function RetryPipeline(")
        queue = slice_between(text, "    function Queue({", "    function Config({")
        for page in (pipeline, queue):
            self.assertIn("const [selected, setSelected] = useState", page)
        self.assertNotIn("setSelected", refresh_source(text))
        self.assertIn('h("div", { hidden: page !== "home"', app_source(text))

    def test_one_dedicated_live_status_keeps_the_timeline_out_of_live_regions(self) -> None:
        text = source()
        self.assertEqual(text.count('"aria-live"'), 1)
        stream = slice_between(text, 'h("div", { className: "tbc-stream"', "plan ? h(PlanTimeline")
        self.assertNotIn("aria-live", stream)
        self.assertIn('"data-refresh-keep": true', stream)
        status = slice_between(text, 'refreshNote.text && h("span"', 'h(Button, { "aria-label": "刷新控制台"')
        self.assertIn("tbc-refreshstate", status)
        self.assertIn('role: "status"', status)
        self.assertIn('"aria-atomic": "true"', status)
        self.assertIn('"aria-live": "polite"', status)

    def test_overview_request_and_sse_contract_are_untouched(self) -> None:
        text = source()
        self.assertIn('await request("overview", { signal: controller.signal })', refresh_source(text))
        self.assertNotIn('request("overview", { body', text)
        self.assertIn('new EventSource("/api/tb-console/events")', app_source(text))


if __name__ == "__main__":
    unittest.main()
