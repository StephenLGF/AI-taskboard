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


def home_source(text: str) -> str:
    return slice_between(text, "    function Home({", "    function Graph(")


def draft_source(text: str) -> str:
    return slice_between(text, "  const HOME_DRAFT_KEY =", "  function encodeFile(")


def composer_source(text: str) -> str:
    return slice_between(text, "  function composerSubmits(", "  // Home drafts live in sessionStorage")


def run_node(program: str) -> subprocess.CompletedProcess[str]:
    process = subprocess.run([NODE, "--eval", program], text=True, capture_output=True, timeout=15, check=False)
    if process.returncode != 0:
        raise AssertionError(process.stderr or process.stdout or "node exited non-zero")
    return process


@unittest.skipUnless(NODE, "Node is required for draft normalization checks")
class HomeDraftNormalizationTests(unittest.TestCase):
    def node(self, body: str) -> None:
        run_node(draft_source(source()) + "\nconst assert = require('node:assert/strict');\n" + body)

    def test_corrupt_and_missing_values_fall_back_to_a_blank_draft(self) -> None:
        self.node(
            """
const blank = blankHomeDraft();
for (const raw of ['{bad json', '[]', 'null', '42', '"text"']) {
  const result = normalizeHomeDraft(raw);
  assert.equal(result.present, false, raw);
  assert.equal(result.corrupt, true, raw);
  assert.deepEqual(result.draft, blank, raw);
}
for (const raw of [null, undefined, {}, {goal: 12, workspace: false, extraWorkspaces: 'nope'}]) {
  const result = normalizeHomeDraft(raw);
  assert.equal(result.corrupt, false);
  assert.equal(result.present, false);
  assert.deepEqual(result.draft, blank);
}
const partial = normalizeHomeDraft({goal: '保留\\n换行', extraDraft: ' /tmp/next '});
assert.equal(partial.corrupt, false);
assert.equal(partial.present, true);
assert.equal(partial.draft.goal, '保留\\n换行');
assert.equal(partial.draft.workspace, '');
assert.equal(partial.draft.extraDraft, ' /tmp/next ');
assert.deepEqual(partial.draft.extraWorkspaces, []);
assert.equal(partial.draft.customWorkspace, false);
assert.equal(partial.draft.customExtra, false);
assert.equal(partial.draft.showExtraInput, false);
assert.equal(partial.draft.attachmentCount, 0);
assert.equal(partial.draft.lostAttachments, 0);
"""
        )

    def test_workspace_fields_and_attachment_counts_are_normalized(self) -> None:
        self.node(
            """
const result = normalizeHomeDraft({
  goal: '目标', workspace: ' /main ',
  customWorkspace: true, extraWorkspaces: ['/extra', ' /main ', '/extra', 42, '', null],
  extraDraft: ' /pending ', customExtra: 'true', showExtraInput: 1,
  attachmentCount: 99, lostAttachments: '3',
});
assert.equal(result.draft.workspace, ' /main ');
assert.deepEqual(result.draft.extraWorkspaces, ['/extra']);
assert.equal(result.draft.customWorkspace, true);
assert.equal(result.draft.customExtra, false);
assert.equal(result.draft.showExtraInput, false);
assert.equal(result.draft.attachmentCount, 8);
assert.equal(result.draft.lostAttachments, 3);
const many = Array.from({length: 12}, (_, i) => ' /repo' + i);
assert.equal(normalizeHomeDraft({extraWorkspaces: many}).draft.extraWorkspaces.length, 7);
assert.equal(normalizeHomeDraft({attachmentCount: -1}).draft.attachmentCount, 0);
assert.equal(normalizeHomeDraft({attachmentCount: 0}).draft.attachmentCount, 0);
assert.equal(normalizeHomeDraft({attachmentCount: 2.9}).draft.attachmentCount, 2);
assert.equal(normalizeHomeDraft({attachmentCount: '2'}).draft.attachmentCount, 2);
assert.equal(normalizeHomeDraft({attachmentCount: NaN}).draft.attachmentCount, 0);
assert.equal(normalizeHomeDraft({attachmentCount: Infinity}).draft.attachmentCount, 0);
assert.equal(normalizeHomeDraft({attachmentCount: 'bad'}).draft.attachmentCount, 0);
assert.equal(normalizeHomeDraft({goal: 'x'.repeat(2000)}).draft.goal.length, 1200);
assert.equal(normalizeHomeDraft({workspace: 'w'.repeat(5000)}).draft.workspace.length, 4096);
assert.equal(normalizeHomeDraft({goal: 'x'.repeat(2000), workspace: 'w'.repeat(5000)}).present, true);
"""
        )

    def test_present_only_counts_text_workspaces_and_unrestored_attachments(self) -> None:
        self.node(
            """
for (const value of ['', '   ', '\\n\\t']) {
  assert.equal(homeDraftHasContent({goal: value, workspace: value, extraDraft: value}), false);
}
assert.equal(homeDraftHasContent(blankHomeDraft()), false);
assert.equal(homeDraftHasContent({goal: '  目标  '}), true);
assert.equal(homeDraftHasContent({workspace: ' /repo '}), true);
assert.equal(homeDraftHasContent({workspace: ' /repo '}, '/repo'), false);
assert.equal(homeDraftHasContent({workspace: ' /repo '}, '/other'), true);
assert.equal(homeDraftHasContent({workspace: ' /repo ', goal: '目标'}, '/repo'), true);
assert.equal(homeDraftHasContent({extraWorkspaces: [' /repo ']}), true);
assert.equal(homeDraftHasContent({extraWorkspaces: ['', '  ']}), false);
assert.equal(homeDraftHasContent({attachmentCount: 1}), true);
assert.equal(homeDraftHasContent({lostAttachments: 1}), true);
assert.equal(homeDraftHasContent(null), false);
"""
        )

    def test_payload_never_serializes_attachment_content(self) -> None:
        self.node(
            """
const payload = homeDraftPayload({
  goal: '目标', workspace: '/repo', extraWorkspaces: ['/extra'], extraDraft: '/next',
  customWorkspace: true, customExtra: true, showExtraInput: true,
  files: [{name: 'secret.png', data: 'data:image/png;base64,c2VjcmV0'}],
  attachments: [{name: 'other.bin', data: 'c2VjcmV0'}],
}, 2, 1);
const keys = Object.keys(payload).sort();
assert.deepEqual(keys, ['attachmentCount', 'customExtra', 'customWorkspace', 'extraDraft', 'extraWorkspaces', 'goal', 'lostAttachments', 'showExtraInput', 'version', 'workspace']);
assert.equal(payload.attachmentCount, 2);
assert.equal(payload.lostAttachments, 1);
assert.equal(payload.version, 1);
const text = JSON.stringify(payload);
assert.equal(text.includes('secret.png'), false);
assert.equal(text.includes('c2VjcmV0'), false);
assert.equal(text.includes('data:'), false);
assert.equal(text.includes('files'), false);
assert.equal(homeDraftHasContent(payload), true);
assert.equal(homeDraftHasContent(homeDraftPayload({goal: '   '}, 0, 0)), false);
const dirty = homeDraftPayload({goal: 'g', workspace: '/w'}, 0, 0);
assert.equal(homeDraftPayload({goal: 'g'}, 1, 0).attachmentCount, 1);
assert.equal(homeDraftHasContent(dirty), true);
"""
        )


@unittest.skipUnless(NODE, "Node is required for draft storage checks")
class HomeDraftStorageTests(unittest.TestCase):
    def node(self, body: str) -> None:
        run_node(draft_source(source()) + "\nconst assert = require('node:assert/strict');\n" + body)

    def test_round_trip_and_clear_only_on_explicit_cleanup(self) -> None:
        self.node(
            """
const storage = new Map();
const store = {
  getItem(key) { return storage.has(key) ? storage.get(key) : null; },
  setItem(key, value) { storage.set(key, value); },
  removeItem(key) { storage.delete(key); },
};
assert.equal(HOME_DRAFT_KEY, 'tb-console-home-draft-v1');
assert.equal(readHomeDraft(store).present, false);
assert.equal(writeHomeDraft(store, {goal: '第一行\\n第二行', workspace: '/repo', extraWorkspaces: ['/extra']}, 2, 0), true);
const saved = readHomeDraft(store, '/repo');
assert.equal(saved.present, true);
assert.equal(saved.corrupt, false);
assert.equal(saved.draft.goal, '第一行\\n第二行');
assert.equal(saved.draft.workspace, '/repo');
assert.deepEqual(saved.draft.extraWorkspaces, ['/extra']);
assert.equal(saved.draft.attachmentCount, 2);
assert.equal(clearHomeDraft(store), true);
assert.equal(readHomeDraft(store).present, false);
assert.equal(clearHomeDraft(store), true);
"""
        )

    def test_empty_state_clears_a_previous_draft_without_touching_other_keys(self) -> None:
        self.node(
            """
const storage = new Map();
const store = {
  getItem(key) { return storage.has(key) ? storage.get(key) : null; },
  setItem(key, value) { storage.set(key, value); },
  removeItem(key) { storage.delete(key); },
};
storage.set('unrelated', 'keep-me');
assert.equal(writeHomeDraft(store, {goal: 'draft', workspace: '/repo'}, 0, 0), true);
assert.equal(writeHomeDraft(store, {goal: '   ', workspace: '', extraWorkspaces: []}, 0, 0), true);
assert.equal(store.getItem(HOME_DRAFT_KEY), null);
assert.equal(store.getItem('unrelated'), 'keep-me');
// The remembered default workspace alone is prefilled by a blank composer,
// so it is not user content and must not be restored as a draft.
assert.equal(writeHomeDraft(store, {workspace: '/default'}, 0, 0, '/default'), true);
assert.equal(store.getItem(HOME_DRAFT_KEY), null);
assert.equal(writeHomeDraft(store, {workspace: '/different'}, 0, 0, '/default'), true);
assert.equal(readHomeDraft(store, '/default').present, true);
assert.equal(readHomeDraft(store, '/different').present, false);
"""
        )

    def test_storage_errors_and_corruption_fall_back_safely(self) -> None:
        self.node(
            """
const broken = {
  getItem() { throw new Error('blocked'); },
  setItem() { throw new Error('blocked'); },
  removeItem() { throw new Error('blocked'); },
};
const unavailable = readHomeDraft(broken);
assert.equal(unavailable.unavailable, true);
assert.equal(unavailable.present, false);
assert.deepEqual(unavailable.draft, blankHomeDraft());
assert.equal(writeHomeDraft(broken, {goal: 'x'}, 0, 0), false);
assert.equal(clearHomeDraft(broken), false);
for (const storage of [null, undefined, {}, {getItem: 'nope'}]) {
  const result = readHomeDraft(storage);
  assert.equal(result.unavailable, true);
  assert.equal(result.present, false);
  assert.equal(writeHomeDraft(storage, {goal: 'x'}, 0, 0), false);
}
const storage = new Map([[HOME_DRAFT_KEY, '{not json']]);
const corrupt = readHomeDraft({getItem(key) { return storage.get(key) || null; }, setItem(key, value) { storage.set(key, value); }, removeItem(key) { storage.delete(key); }});
assert.equal(corrupt.corrupt, true);
assert.equal(corrupt.present, false);
assert.deepEqual(corrupt.draft, blankHomeDraft());
storage.set(HOME_DRAFT_KEY, JSON.stringify({goal: 'ok', workspace: 7, extraWorkspaces: 'bad'}));
const partial = readHomeDraft({getItem(key) { return storage.get(key) || null; }});
assert.equal(partial.corrupt, false);
assert.equal(partial.present, true);
assert.equal(partial.draft.workspace, '');
assert.deepEqual(partial.draft.extraWorkspaces, []);
"""
        )


class HomeDraftWiringTests(unittest.TestCase):
    def test_restore_is_automatic_and_cleanup_is_only_after_success_or_discard(self) -> None:
        text = source()
        home = home_source(text)
        start_new = slice_between(home, "      function startNew() {", "      function addFiles(")
        discard = slice_between(home, "      function discardDraft() {", "      useEffect(() => {")
        success = slice_between(home, "        }, null, (next) => {", "      function onComposerKeyDown(")
        self.assertIn("readHomeDraft(homeDraftStorage(), rememberedWorkspace())", slice_between(home, "      useEffect(() => {", "      const action = useAction(refresh);"))
        self.assertIn("已恢复未提交草稿", home)
        self.assertIn("setDraftDecision(true)", start_new)
        self.assertNotIn("clearHomeDraft", start_new)
        self.assertIn("clearHomeDraft(homeDraftStorage())", discard)
        self.assertIn("clearHomeDraft(homeDraftStorage())", success)
        self.assertLess(success.index("setSubmitted(next);"), success.index("clearHomeDraft(homeDraftStorage())"))
        self.assertIn("setGoal(\"\")", success)
        self.assertIn("setFiles([])", success)

    def test_start_new_exposes_explicit_restore_and_discard_paths(self) -> None:
        home = home_source(source())
        for marker in ("tbc-draftbar", "draftDecision", "keepDraft", "discardDraft", "继续编辑草稿", "放弃草稿"):
            self.assertIn(marker, home)
        self.assertIn('role: draftDecision ? "alert" : "status"', home)
        self.assertIn("已恢复未提交草稿，可继续编辑。", home)

    def test_attachment_loses_are_reported_and_never_serialized(self) -> None:
        text = source()
        home = home_source(text)
        draft = draft_source(text)
        self.assertIn("个附件未随草稿保存，请重新添加", home)
        self.assertIn("setFiles([])", slice_between(home, "      function applyDraft(saved) {", "      function resetDraftFields()"))
        self.assertIn("attachmentCount", draft)
        self.assertIn("lostAttachments", draft)
        for forbidden in ("FileReader", "readAsDataURL", "localStorage", ".name", ".size"):
            self.assertNotIn(forbidden, draft)
        self.assertIn("function homeDraftStorage()", draft)
        self.assertIn("sessionStorage", draft)

    def test_home_stays_mounted_and_composer_keys_are_unchanged(self) -> None:
        text = source()
        self.assertIn('hidden: page !== "home"', text)
        home = home_source(text)
        self.assertIn("value: goal", home)
        self.assertIn("onKeyDown: onComposerKeyDown", home)
        self.assertIn("submit(event)", slice_between(home, "      function onComposerKeyDown(event) {", "      const useCustomPrimary"))
        self.assertIn("if (!composerSubmits(event)) return;", home)


@unittest.skipUnless(NODE, "Node is required for composer key checks")
class HomeDraftComposerRegressionTests(unittest.TestCase):
    def test_enter_and_ime_composition_behavior_is_preserved(self) -> None:
        helper = composer_source(source())
        program = helper + """
const assert = require('node:assert/strict');
const enter = { key: 'Enter', shiftKey: false, altKey: false, ctrlKey: false, metaKey: false, repeat: false, isComposing: false, keyCode: 13 };
assert.equal(composerSubmits(enter), true);
assert.equal(composerSubmits({ ...enter, shiftKey: true }), false);
assert.equal(composerSubmits({ ...enter, altKey: true }), false);
assert.equal(composerSubmits({ ...enter, ctrlKey: true }), false);
assert.equal(composerSubmits({ ...enter, metaKey: true }), false);
assert.equal(composerSubmits({ ...enter, repeat: true }), false);
assert.equal(composerSubmits({ ...enter, isComposing: true }), false);
assert.equal(composerSubmits({ ...enter, keyCode: 229 }), false);
assert.equal(composerSubmits({ ...enter, nativeEvent: { isComposing: true, keyCode: 13 } }), false);
assert.equal(composerSubmits({ ...enter, nativeEvent: { isComposing: false, keyCode: 229 } }), false);
assert.equal(composerSubmits({ ...enter, key: 'a' }), false);
assert.equal(composerSubmits(null), false);
"""
        run_node(program)


if __name__ == "__main__":
    unittest.main()
