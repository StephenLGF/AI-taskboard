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


def helper_source(text: str) -> str:
    return slice_between(
        text,
        "  // Accessible layers share one focus contract.",
        "  // Queue browsing keeps exactly one active row.",
    )


def focus_hook_source(text: str) -> str:
    return slice_between(text, "    function useModalFocus(", "    // The 940px breakpoint")


def narrow_hook_source(text: str) -> str:
    return slice_between(text, "    const NARROW_LAYER_QUERY", "    function Button(")


def import_source(text: str) -> str:
    return slice_between(text, "        function ImportPipeline(", "    function Pipeline(")


def manual_source(text: str) -> str:
    return slice_between(text, "    function ManualTask(", "    function Queue(")


def drawer_source(text: str) -> str:
    return slice_between(text, "    function StepDrawer(", "        function ImportPipeline(")


def task_detail_source(text: str) -> str:
    return slice_between(text, "    function TaskDetail(", "    function ManualTask(")


def queue_source(text: str) -> str:
    return slice_between(text, "    function Queue({", "    function Config({")


def run_node(program: str) -> subprocess.CompletedProcess[str]:
    process = subprocess.run(
        [NODE, "--eval", program],
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )
    if process.returncode != 0:
        raise AssertionError(process.stderr or process.stdout or "node exited non-zero")
    return process


@unittest.skipUnless(NODE, "Node is required for dialog accessibility checks")
class DialogFocusHelperTests(unittest.TestCase):
    def node(self, body: str) -> None:
        run_node(
            helper_source(source())
            + "\nconst assert = require('node:assert/strict');\n"
            + body
        )

    def test_focusable_filter_drops_disabled_hidden_and_removed_nodes(self) -> None:
        self.node(
            """
function node(overrides = {}) {
  const attrs = overrides.attrs || {};
  const element = {
    name: 'node',
    tagName: 'BUTTON',
    type: '',
    disabled: false,
    hidden: false,
    isConnected: true,
    style: {},
    attrs,
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
    },
    closest() { return null; },
    getClientRects() { return [{}]; },
    focus(options) { this.focused = true; this.focusOptions = options; },
  };
  return Object.assign(element, overrides);
}
const button = node({ name: 'button' });
const link = node({ name: 'link', tagName: 'A', attrs: { href: '/x' } });
const tabbable = node({ name: 'tabbable', attrs: { tabindex: '0' } });
const editable = node({ name: 'editable', attrs: { contenteditable: 'true' } });
const summary = node({ name: 'summary', tagName: 'SUMMARY' });
const result = modalFocusableFilter([
  button,
  node({ name: 'disabled', disabled: true }),
  node({ name: 'hidden', hidden: true }),
  node({ name: 'aria-hidden', attrs: { 'aria-hidden': 'true' } }),
  node({ name: 'aria-disabled', attrs: { 'aria-disabled': 'true' } }),
  node({ name: 'inert-self', attrs: { inert: '' } }),
  node({ name: 'tabindex-minus', attrs: { tabindex: '-1' } }),
  node({ name: 'hidden-input', tagName: 'INPUT', attrs: { type: 'hidden' } }),
  node({ name: 'display-none', style: { display: 'none' } }),
  node({ name: 'invisible', style: { visibility: 'hidden' } }),
  node({ name: 'zero-rect', getClientRects() { return []; } }),
  node({ name: 'inert-ancestor', closest() { return { hidden: true }; } }),
  link, tabbable, editable, summary,
]);
assert.deepEqual(result.map((item) => item.name), [
  'button', 'link', 'tabbable', 'editable', 'summary',
]);
assert.equal(modalFocusableFilter(null).length, 0);
assert.equal(modalFocusableFilter([]).length, 0);
const root = {
  querySelectorAll() {
    return [
      node({ name: 'first' }),
      node({ name: 'off', disabled: true }),
      node({ name: 'second', tagName: 'TEXTAREA' }),
    ];
  },
};
assert.deepEqual(modalFocusableElements(root).map((item) => item.name), ['first', 'second']);
assert.deepEqual(modalFocusableElements(null), []);
assert.deepEqual(modalFocusableElements({}), []);
"""
        )

    def test_tab_order_cycles_both_boundaries_and_pulls_escaped_focus_back(self) -> None:
        self.node(
            """
const a = { name: 'a' };
const b = { name: 'b' };
const c = { name: 'c' };
const outside = { name: 'outside' };
assert.deepEqual(modalTabTarget([a, b, c], a, false), { target: b, index: 1, wrap: false });
assert.deepEqual(modalTabTarget([a, b, c], b, false), { target: c, index: 2, wrap: false });
assert.deepEqual(modalTabTarget([a, b, c], c, false), { target: a, index: 0, wrap: true });
assert.deepEqual(modalTabTarget([a, b, c], a, true), { target: c, index: 2, wrap: true });
assert.deepEqual(modalTabTarget([a, b, c], b, true), { target: a, index: 0, wrap: false });
assert.deepEqual(modalTabTarget([a, b, c], c, true), { target: b, index: 1, wrap: false });
assert.deepEqual(modalTabTarget([a, b, c], outside, false), { target: a, index: 0, wrap: true });
assert.deepEqual(modalTabTarget([a, b, c], outside, true), { target: c, index: 2, wrap: true });
assert.deepEqual(modalTabTarget([a], a, false), { target: a, index: 0, wrap: true });
assert.deepEqual(modalTabTarget([a], a, true), { target: a, index: 0, wrap: true });
assert.deepEqual(modalTabTarget([], a, false), { target: null, index: -1, wrap: true });
assert.deepEqual(modalTabTarget(null, a, true), { target: null, index: -1, wrap: true });
"""
        )

    def test_initial_focus_prefers_a_valid_control_then_the_container(self) -> None:
        self.node(
            """
function node(name, valid = true) {
  return {
    name,
    disabled: !valid,
    hidden: false,
    style: {},
    attrs: {},
    getAttribute() { return null; },
    closest() { return null; },
    getClientRects() { return [{}]; },
    focus() { this.focused = true; },
  };
}
const title = node('title');
const close = node('close');
const root = {
  querySelector(selector) { return selector === 'input[name=title]' ? title : null; },
  querySelectorAll() { return [close]; },
};
assert.equal(modalInitialFocus(root, 'input[name=title]'), title);
assert.equal(modalInitialFocus(root, 'input[name=missing]'), close);
const disabled = node('disabled', false);
const fallbackRoot = {
  querySelector() { return disabled; },
  querySelectorAll() { return []; },
};
assert.equal(modalInitialFocus(fallbackRoot, 'button'), fallbackRoot);
assert.equal(modalInitialFocus(null, 'button'), null);
"""
        )

    def test_restore_skips_disconnected_and_throwing_targets(self) -> None:
        self.node(
            """
let calls = [];
const connected = {
  isConnected: true,
  focus(options) { calls.push(options); },
};
assert.equal(modalRestoreFocus(connected), true);
assert.deepEqual(calls, [{ preventScroll: true }]);
assert.equal(modalRestoreFocus({ isConnected: false, focus() { throw new Error('stale'); } }), false);
assert.equal(modalRestoreFocus({ isConnected: true, focus() { throw new Error('blocked'); } }), false);
assert.equal(modalRestoreFocus(null), false);
assert.equal(modalRestoreFocus({}), false);
assert.equal(modalEscapeAllowed(false), true);
assert.equal(modalEscapeAllowed(undefined), true);
assert.equal(modalEscapeAllowed(true), false);
"""
        )


class DialogMarkupContractTests(unittest.TestCase):
    def test_all_modal_layers_share_title_ref_and_focus_trap(self) -> None:
        text = source()
        hook = focus_hook_source(text)
        narrow = narrow_hook_source(text)
        for marker in (
            "MODAL_LAYERS.push(layer)",
            'document.addEventListener("keydown", handleKey, true)',
            "modalFocusableElements(containerRef.current)",
            "modalTabTarget(focusable, current, Boolean(event.shiftKey))",
            "event.preventDefault()",
            "modalRestoreFocus(next.target)",
            "modalEscapeAllowed(settings.pending)",
            "settings.onClose()",
            'settings.handleEscape === false',
            "modalRestoreFocus(explicit || layer.previous)",
            "current === document.body",
        ):
            self.assertIn(marker, hook)
        self.assertIn("NARROW_LAYER_QUERY = \"(max-width: 940px)\"", narrow)
        self.assertIn("NARROW_LAYER_WIDTH = 940", narrow)
        self.assertIn('panel.closest(".tbc")', narrow)
        self.assertIn("root.clientWidth", narrow)
        self.assertIn("ResizeObserver", narrow)
        self.assertIn("window.addEventListener(\"resize\", measure)", narrow)

    def test_import_and_new_task_are_labeled_modal_dialogs(self) -> None:
        text = source()
        for block, label, title_id, initial in (
            (import_source(text), "导入流水线", "tbc-import-title", 'initialFocus: "textarea"'),
            (manual_source(text), "新建任务", "tbc-newtask-title", 'initialFocus: "input[name=title]"'),
        ):
            self.assertIn('role: "dialog"', block)
            self.assertIn('"aria-modal": true', block)
            self.assertIn('"aria-label": "' + label + '"', block)
            self.assertIn('"aria-labelledby": "' + title_id + '"', block)
            self.assertIn('h("h2", { id: "' + title_id + '" }', block)
            self.assertIn("useRef(null)", block)
            self.assertIn("ref: panel", block)
            self.assertIn("tabIndex: -1", block)
            self.assertIn(initial, block)
            self.assertIn("pending: action.pending", block)
            self.assertIn("useModalFocus(panel, visible", block)
            self.assertIn("onClose: () => setVisible(false)", block)
            # Existing guarded close paths stay in place.
            self.assertIn("e.target === e.currentTarget && !action.pending", block)
            self.assertIn("disabled: action.pending", block)
        self.assertIn("disabled: action.pending }, \"取消\"", import_source(text))
        self.assertIn("disabled: action.pending }, \"取消\"", manual_source(text))

    def test_step_drawer_uses_the_same_modal_contract_and_pending_escape_guard(self) -> None:
        drawer = drawer_source(source())
        self.assertIn('className: "tbc-drawer", role: "dialog"', drawer)
        self.assertIn('"aria-modal": true', drawer)
        self.assertIn('"aria-label": "步骤详情"', drawer)
        self.assertIn('"aria-labelledby": "tbc-stepdrawer-title"', drawer)
        self.assertIn('h("strong", { id: "tbc-stepdrawer-title" }', drawer)
        self.assertIn("useRef(null)", drawer)
        self.assertIn("ref: panel", drawer)
        self.assertIn("useModalFocus(panel, true", drawer)
        self.assertIn("pending: action.pending", drawer)
        self.assertIn('initialFocus: ".tbc-drawerhead button"', drawer)
        self.assertIn('"aria-label": "关闭步骤详情"', drawer)
        self.assertIn("window.confirm", drawer)
        self.assertNotIn('window.addEventListener("keydown"', drawer)
        self.assertNotIn('document.addEventListener("keydown"', drawer)

    def test_task_detail_is_modal_only_on_the_narrow_layout(self) -> None:
        detail = task_detail_source(source())
        queue = queue_source(source())
        self.assertIn("const narrow = useNarrowPanel(panelRef)", detail)
        self.assertIn("useModalFocus(panelRef, narrow", detail)
        self.assertIn('role: narrow ? "dialog" : "region"', detail)
        self.assertIn('"aria-modal": narrow ? true : undefined', detail)
        self.assertIn('"data-modal": narrow ? "true" : "false"', detail)
        self.assertNotIn('"aria-modal": true', detail)
        self.assertIn('"aria-labelledby": "tbc-taskdetail-title"', detail)
        self.assertIn('h("h2", { id: "tbc-taskdetail-title" }', detail)
        self.assertIn("handleEscape: false", detail)
        self.assertIn("queueTypingTarget(event.target)", detail)
        self.assertIn("if (action.pending) return;", detail)
        self.assertIn("close();", detail)
        self.assertIn('"aria-label": "任务详情"', detail)
        self.assertIn('"aria-label": "关闭任务详情"', detail)
        self.assertIn("returnFocus: () => rows.current[selected]", queue)
        self.assertIn("close: closeDetail", queue)
        self.assertIn("setTimeout(() => focusRow(id), 0)", queue)

    def test_focus_ring_and_no_background_lock_are_styled(self) -> None:
        text = source()
        styles = slice_between(text, "  const STYLES = `", "`;\n  const DONE")
        self.assertIn(".tbc-dialog[aria-modal=true] :focus-visible", styles)
        self.assertIn(".tbc-drawer[aria-modal=true] :focus-visible", styles)
        self.assertIn(".tbc-taskdetail[aria-modal=true] :focus-visible", styles)
        self.assertIn(".tbc :focus-visible", styles)
        # Non-modal panels must remain interactive: no inert/focus lock is put
        # on the console content by this layer.
        for block in (import_source(text), manual_source(text), drawer_source(text), task_detail_source(text)):
            self.assertNotIn('inert: true', block)
            self.assertNotIn('"inert": true', block)
        self.assertNotIn('querySelectorAll("[data-tbc-background]")', text)


if __name__ == "__main__":
    unittest.main()
