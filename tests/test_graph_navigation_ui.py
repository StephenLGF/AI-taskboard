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


def geometry_source(text: str) -> str:
    return slice_between(text, "  function stepId(", "  const ATTENTION_STATES")


def graph_source(text: str) -> str:
    return slice_between(text, "    function Graph(", "    function StepDrawer(")


def style_source(text: str) -> str:
    return slice_between(text, "  const STYLES = `", "`;\n  const DONE")


def run_node(program: str) -> subprocess.CompletedProcess[str]:
    process = subprocess.run([NODE, "--eval", program], text=True, capture_output=True, timeout=15, check=False)
    if process.returncode != 0:
        raise AssertionError(process.stderr or process.stdout or "node exited non-zero")
    return process


@unittest.skipUnless(NODE, "Node is required for graph navigation checks")
class GraphPureFunctionTests(unittest.TestCase):
    def node(self, body: str) -> None:
        run_node(
            "const stringValue = (value) => String(value ?? '');\n"
            "const CHANGE_PREVIEW = 20;\n"
            + geometry_source(source())
            + "\nconst assert = require('node:assert/strict');\n"
            + body
        )

    def test_directional_selection_follows_layout_and_stops_at_boundaries(self) -> None:
        self.node(
            """
const step = (id, ...depends_on) => ({ id, depends_on });
const graph = layoutDag(buildDag([
  step('join', 'up', 'down'), step('up', 'start'), step('down', 'start'), step('start'),
]));
const ids = graph.nodes.map((node) => node.id);
assert.deepEqual(ids, ['start', 'up', 'down', 'join']);
assert.equal(graphDirectionalNeighbor(graph, 'start', 'ArrowRight'), 'up');
assert.equal(graphDirectionalNeighbor(graph, 'up', 'ArrowRight'), 'join');
assert.equal(graphDirectionalNeighbor(graph, 'down', 'ArrowRight'), 'join');
assert.equal(graphDirectionalNeighbor(graph, 'join', 'ArrowLeft'), 'up');
assert.equal(graphDirectionalNeighbor(graph, 'start', 'ArrowDown'), 'down');
assert.equal(graphDirectionalNeighbor(graph, 'down', 'ArrowUp'), 'up');
assert.equal(graphDirectionalNeighbor(graph, 'up', 'ArrowLeft'), 'start');
assert.equal(graphDirectionalNeighbor(graph, 'down', 'ArrowLeft'), 'start');
assert.equal(graphDirectionalNeighbor(graph, 'join', 'ArrowRight'), 'join');
assert.equal(graphDirectionalNeighbor(graph, 'start', 'ArrowLeft'), 'start');
assert.equal(graphDirectionalNeighbor(graph, 'up', 'ArrowUp'), 'up');
assert.equal(graphDirectionalNeighbor(graph, 'down', 'ArrowDown'), 'down');
assert.equal(graphDirectionalNeighbor(graph, 'missing', 'ArrowRight'), 'start');
assert.equal(graphDirectionalNeighbor(graph, 'missing', 'ArrowLeft'), 'start');
"""
        )

    def test_vertical_movement_prefers_the_same_lane(self) -> None:
        self.node(
            """
const step = (id, ...depends_on) => ({ id, depends_on });
const graph = layoutDag(buildDag([
  step('a'), step('b'), step('c'), step('x', 'a'),
]));
assert.deepEqual(graph.lanes.map((lane) => lane.count), [3, 1]);
const sameLane = graph.nodes.filter((node) => node.x === graph.nodes[0].x).map((node) => node.id);
assert.deepEqual(sameLane, ['a', 'b', 'c']);
assert.equal(graphDirectionalNeighbor(graph, 'a', 'ArrowDown'), 'b');
assert.equal(graphDirectionalNeighbor(graph, 'b', 'ArrowDown'), 'c');
assert.equal(graphDirectionalNeighbor(graph, 'c', 'ArrowUp'), 'b');
assert.equal(graphDirectionalNeighbor(graph, 'b', 'ArrowUp'), 'a');
assert.equal(graphDirectionalNeighbor(graph, 'c', 'ArrowDown'), 'c');
assert.equal(graphDirectionalNeighbor(graph, 'a', 'ArrowUp'), 'a');
// The lone node in the next lane is still reachable horizontally.
assert.equal(graphDirectionalNeighbor(graph, 'b', 'ArrowRight'), 'x');
assert.equal(graphDirectionalNeighbor(graph, 'x', 'ArrowLeft'), 'b');
"""
        )

    def test_empty_and_cyclic_graphs_never_throw_or_invent_nodes(self) -> None:
        self.node(
            """
const empty = layoutDag(buildDag([]));
assert.deepEqual(empty.nodes, []);
assert.equal(graphNodeEntryId(empty, 'anything'), '');
assert.equal(graphDirectionalNeighbor(empty, '', 'ArrowRight'), '');
assert.equal(graphKeyAction({ key: 'Enter', target: { tagName: 'BUTTON' } }, empty, '', false).action, 'none');
assert.equal(graphKeyAction({ key: 'Escape', target: { tagName: 'BUTTON' } }, empty, '', true).action, 'close');
const step = (id, ...depends_on) => ({ id, depends_on });
const cyclic = layoutDag(buildDag([step('a', 'b'), step('b', 'a')]));
assert.equal(cyclic.cyclic, true);
assert.equal(cyclic.nodes.length, 2);
assert.deepEqual(new Set(cyclic.nodes.map((node) => node.id)), new Set(['a', 'b']));
assert.equal(cyclic.edges.length, 0);
assert.equal(graphDirectionalNeighbor(cyclic, 'a', 'ArrowDown'), 'a');
assert.equal(graphDirectionalNeighbor(cyclic, 'b', 'ArrowUp'), 'b');
assert.equal(graphDirectionalNeighbor(cyclic, 'a', 'ArrowRight'), 'a');
assert.equal(graphDirectionalNeighbor(cyclic, 'b', 'ArrowRight'), 'a');
assert.equal(graphNodeEntryId(cyclic, 'gone'), 'b');
"""
        )

    def test_key_actions_open_details_close_and_ignore_form_controls(self) -> None:
        self.node(
            """
const graph = layoutDag(buildDag([
  { id: 'one' }, { id: 'two', depends_on: ['one'] },
]));
const node = { tagName: 'BUTTON' };
assert.deepEqual(graphKeyAction({ key: 'ArrowRight', target: node }, graph, 'one', false), { action: 'move', id: 'two' });
assert.deepEqual(graphKeyAction({ key: 'ArrowLeft', target: node }, graph, 'two', false), { action: 'move', id: 'one' });
assert.deepEqual(graphKeyAction({ key: 'Enter', target: node }, graph, 'two', false), { action: 'open', id: 'two' });
assert.deepEqual(graphKeyAction({ key: 'Enter', target: node }, graph, 'missing', false), { action: 'open', id: 'one' });
assert.deepEqual(graphKeyAction({ key: 'Escape', target: node }, graph, 'one', true), { action: 'close', id: 'one' });
assert.deepEqual(graphKeyAction({ key: 'Escape', target: node }, graph, 'one', false), { action: 'none', id: '' });
assert.deepEqual(graphKeyAction({ key: 'Tab', target: node }, graph, 'one', false), { action: 'ignore', id: '' });
assert.deepEqual(graphKeyAction({ key: 'ArrowRight', target: node, ctrlKey: true }, graph, 'one', false), { action: 'ignore', id: '' });
assert.deepEqual(graphKeyAction({ key: 'ArrowDown', target: node, altKey: true }, graph, 'one', false), { action: 'ignore', id: '' });
assert.deepEqual(graphKeyAction({ key: 'Enter', target: node, metaKey: true }, graph, 'one', false), { action: 'ignore', id: '' });
assert.deepEqual(graphKeyAction({ target: node }, graph, 'one', false), { action: 'ignore', id: '' });
for (const target of [
  { tagName: 'INPUT' }, { tagName: 'SELECT' }, { tagName: 'TEXTAREA' },
  { nodeName: 'input' }, { isContentEditable: true },
]) {
  for (const key of ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Enter', 'Escape']) {
    assert.deepEqual(graphKeyAction({ key, target }, graph, 'one', true), { action: 'ignore', id: '' });
  }
}
"""
        )

    def test_reveal_scroll_keeps_visible_nodes_and_centres_clipped_ones(self) -> None:
        self.node(
            """
assert.deepEqual(
  graphRevealScroll({ scrollLeft: 100, scrollTop: 50, clientWidth: 400, clientHeight: 300,
    left: 140, top: 80, right: 340, bottom: 210, margin: 16 }),
  { left: 100, top: 50, changed: false },
);
assert.deepEqual(
  graphRevealScroll({ scrollLeft: 100, scrollTop: 50, clientWidth: 400, clientHeight: 300,
    left: 80, top: 80, right: 280, bottom: 210, margin: 16 }),
  { left: 64, top: 50, changed: true },
);
assert.deepEqual(
  graphRevealScroll({ scrollLeft: 100, scrollTop: 50, clientWidth: 400, clientHeight: 300,
    left: 400, top: 80, right: 660, bottom: 210, margin: 16 }),
  { left: 276, top: 50, changed: true },
);
// An open detail drawer reserves the overlay width instead of hiding the node.
assert.deepEqual(
  graphRevealScroll({ scrollLeft: 100, scrollTop: 50, clientWidth: 400, clientHeight: 300,
    left: 400, top: 80, right: 660, bottom: 210, margin: 16, rightInset: 200 }),
  { left: 476, top: 50, changed: true },
);
assert.deepEqual(
  graphRevealScroll({ scrollLeft: 100, scrollTop: 50, clientWidth: 400, clientHeight: 300,
    left: 200, top: 20, right: 400, bottom: 100, margin: 16 }),
  { left: 100, top: 4, changed: true },
);
assert.deepEqual(
  graphRevealScroll({ scrollLeft: 100, scrollTop: 50, clientWidth: 400, clientHeight: 300,
    left: 200, top: 220, right: 400, bottom: 340, margin: 16 }),
  { left: 100, top: 56, changed: true },
);
assert.deepEqual(
  graphRevealScroll({ scrollLeft: 0, scrollTop: 0, clientWidth: 0, clientHeight: 0,
    left: -20, top: -20, right: 20, bottom: 20, margin: 16 }),
  { left: 0, top: 0, changed: false },
);
assert.deepEqual(graphRevealScroll(null), { left: 0, top: 0, changed: false });
"""
        )

    def test_zoom_anchor_keeps_the_viewport_centre_stable(self) -> None:
        self.node(
            """
assert.deepEqual(
  graphZoomScroll({ scrollLeft: 200, scrollTop: 100, clientWidth: 400, clientHeight: 300,
    oldZoom: 1, newZoom: 2 }),
  { left: 600, top: 350 },
);
assert.deepEqual(
  graphZoomScroll({ scrollLeft: 600, scrollTop: 350, clientWidth: 400, clientHeight: 300,
    oldZoom: 2, newZoom: 1 }),
  { left: 200, top: 100 },
);
assert.deepEqual(
  graphZoomScroll({ scrollLeft: 0, scrollTop: 0, clientWidth: 0, clientHeight: 0,
    oldZoom: 1, newZoom: 2 }),
  { left: 0, top: 0 },
);
assert.deepEqual(
  graphZoomScroll({ scrollLeft: 10, scrollTop: 10, clientWidth: 100, clientHeight: 100,
    oldZoom: 0, newZoom: NaN }),
  { left: 10, top: 10 },
);
"""
        )

    def test_pointer_drag_ignores_controls_and_needs_a_threshold(self) -> None:
        self.node(
            """
const background = { closest: () => null };
const blocked = { closest: () => ({}) };
assert.equal(graphCanStartDrag({ button: 0, pointerType: 'mouse', target: background }), true);
assert.equal(graphCanStartDrag({ button: 1, pointerType: 'mouse', target: background }), false);
assert.equal(graphCanStartDrag({ button: 0, pointerType: 'touch', target: background }), false);
assert.equal(graphCanStartDrag({ button: 0, pointerType: 'mouse', target: blocked }), false);
assert.equal(graphCanStartDrag({ button: 0, pointerType: 'mouse', target: null }), false);
assert.equal(graphCanStartDrag({ button: 0, pointerType: 'mouse', target: background, defaultPrevented: true }), false);
assert.equal(graphCanStartDrag(null), false);
assert.equal(graphDragExceeded(3, 0), false);
assert.equal(graphDragExceeded(0, 3), false);
assert.equal(graphDragExceeded(4, 0), true);
assert.equal(graphDragExceeded(3, 3), true);
assert.equal(graphDragExceeded(NaN, 0), false);
assert.equal(graphDragExceeded(1, 1, 2), false);
"""
        )


@unittest.skipUnless(NODE, "Node is required for graph wiring checks")
class GraphWiringTests(unittest.TestCase):
    def test_keyboard_focus_has_a_roving_tab_stop_and_open_close_contract(self) -> None:
        graph = graph_source(source())
        for marker in (
            '"aria-label": "流水线步骤画布"',
            'role: "group"',
            "onKeyDown: handleGraphKeys",
            "graphKeyAction(event, graph, focusId || selected, Boolean(selected))",
            "event.preventDefault()",
            "event.stopPropagation()",
            '"data-graph-node": node.id',
            '"data-graph-focus": node.id === focusId',
            "tabIndex: node.id === focusId ? 0 : -1",
            "onFocus: () => setFocusId(node.id)",
            "onClick: () => chooseNode(node.id)",
            "function chooseNode(id)",
            "const result = graphKeyAction(",
            'result.action === "move"',
            'result.action === "open"',
            'result.action === "close"',
            "focusNode(result.id, \"smooth\")",
            "select(result.id)",
            "select(\"\")",
            "focusNode(result.id)",
            "key: node.id",
            "aria-pressed",
        ):
            self.assertIn(marker, graph)
        self.assertGreaterEqual(graph.count("event.preventDefault()"), 2)
        self.assertGreaterEqual(graph.count("event.stopPropagation()"), 2)

    def test_explicit_selection_reveals_the_node_and_restores_focus(self) -> None:
        graph = graph_source(source())
        for marker in (
            "function revealNode(id, behavior",
            "graphRevealScroll({",
            "getBoundingClientRect()",
            "element.scrollTo({ left: target.left, top: target.top, behavior })",
            "if (!target.changed) return;",
            "revealNode(selected, \"smooth\")",
            "rightInset: children ?",
            "revealNode(id, \"smooth\")",
            "function focusNode(id, behavior",
            "element.focus({ preventScroll: true })",
            "previousSelected.current",
            "hadSelection.current",
            "focusNode(previousSelected.current || focusId)",
            "graphNodeEntryId(graph, focusId || selected)",
        ):
            self.assertIn(marker, graph)

    def test_refresh_keeps_zoom_pan_and_focus_without_refitting(self) -> None:
        graph = graph_source(source())
        for marker in (
            "const [zoom, setZoom] = useState(1)",
            "if (fittedId.current === pipeline.id) return;",
            "fittedId.current = pipeline.id;",
            "graphZoomScroll({",
            "zoomAnchor.current =",
            "if (target) element.scrollTo({ left: target.left, top: target.top, behavior: \"auto\" })",
            "setFocusId(next)",
            "next !== focusId",
            "useEffect(() => {\n        if (!selected)",
            "data-refresh-keep",
        ):
            self.assertIn(marker, graph)
        refit_body = slice_between(graph, "        // Background refreshes keep", "      }, [pipeline.id]);")
        self.assertIn("fit(.6, 1.25)", refit_body)
        self.assertNotIn("setFocusId(\"\")", graph)
        self.assertNotIn("scrollTo(0, 0);\n        setFocusId", graph)

    def test_drag_zoom_and_fit_stay_available_with_clear_pointer_feedback(self) -> None:
        graph = graph_source(source())
        for marker in (
            "const [dragging, setDragging] = useState(false)",
            "graphCanStartDrag(event)",
            "graphDragExceeded(dx, dy)",
            "document.getSelection()?.removeAllRanges()",
            "event.preventDefault();",
            "setDragging(true)",
            "setDragging(false)",
            "onPointerDown: grab",
            "onPointerMove: move",
            "onPointerUp: release",
            "onPointerCancel: release",
            "onLostPointerCapture: release",
            "onClickCapture: suppressDragClick",
            "suppressClick.current = true",
            "window.setTimeout(() => { suppressClick.current = false; }, 0)",
            '"data-dragging": dragging',
            "function changeZoom(next)",
            "graphZoomScroll({",
            "changeZoom(zoom - .2)",
            "changeZoom(zoom + .2)",
            "function fit(minimum = .45, maximum = 1.25)",
            "element.scrollTo(0, 0)",
            "window.requestAnimationFrame",
            "graph.edges.map",
            "transform: \"scale(\" + zoom + \")\"",
            "tbc-wires",
            "tbc-graphbody",
        ):
            self.assertIn(marker, graph)
        styles = style_source(source())
        for marker in (
            ".tbc-viewport { flex: 1;",
            "cursor: grab;",
            ".tbc-viewport[data-dragging=true] { cursor: grabbing;",
            ".tbc-graphbody { position: absolute;",
            "user-select: none;",
            "-webkit-user-select: none;",
            ".tbc-node[data-graph-focus=true]",
            ".tbc-node:focus-visible",
            ".tbc-graphhint[data-active=true]",
        ):
            self.assertIn(marker, styles)

    def test_existing_dag_geometry_routing_is_unchanged(self) -> None:
        run_node(
            "const stringValue = (value) => String(value ?? '');\n"
            "const CHANGE_PREVIEW = 20;\n"
            + geometry_source(source())
            + "\nconst assert = require('node:assert/strict');\n"
            + """
const step = (id, ...depends_on) => ({ id, depends_on });
const graph = layoutDag(buildDag([
  step('done', 'left', 'right', 'start'), step('right', 'start'),
  step('start'), step('left', 'start'),
]));
assert.deepEqual(graph.lanes.map((lane) => lane.count), [1, 2, 1]);
assert.equal(graph.edges.length, 5);
const edges = new Map(graph.edges.map((edge) => [edge.source.id + ':' + edge.target.id, edge]));
for (const key of ['start:left', 'start:right', 'left:done', 'right:done']) {
  assert.match(edges.get(key).path, / C/);
}
const skip = edges.get('start:done');
const gutter = Number(skip.path.match(/ V(\\d+)/)[1]);
assert(gutter > Math.max(...graph.nodes.map((node) => node.y + graph.nodeHeight)));
assert(gutter < graph.height);
const sparse = layoutDag(buildDag([step('one'), step('two', 'absent')]));
assert.equal(sparse.edges.length, 0);
"""
        )


if __name__ == "__main__":
    unittest.main()
