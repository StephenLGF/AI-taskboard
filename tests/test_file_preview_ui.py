from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "dsh-plugin" / "client.js"


def source() -> str:
    return CLIENT.read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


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


@unittest.skipUnless(NODE, "Node is required for file preview helper checks")
class FilePreviewHelperTests(unittest.TestCase):
    def run_js(self, assertions: str) -> None:
        text = source()
        helpers = between(text, "    function humanSize(", "    function FilePreview(")
        url_builder = between(text, "  function consoleApiPath(", "  async function request(")
        subprocess.run(
            [NODE, "--eval", helpers + url_builder
             + "\nconst assert = require('node:assert/strict');\n" + assertions],
            check=True,
            timeout=15,
        )

    def test_json_is_pretty_printed_while_unparseable_or_plain_text_is_verbatim(self) -> None:
        self.run_js(
            """
assert.equal(previewText({content: '{"rows":[{"code":"H-031","verdict":"完整覆盖"}]}'}),
  '{\\n  "rows": [\\n    {\\n      "code": "H-031",\\n      "verdict": "完整覆盖"\\n    }\\n  ]\\n}');
const plain = '# Report\\n- verdict: PASS\\n';
assert.equal(previewText({content: plain}), plain);
const truncated = '{"rows":[';
assert.equal(previewText({content: truncated}), truncated);
assert.equal(previewText({content: null}), '');
assert.equal(humanSize(0), '0 B');
assert.equal(humanSize(1024), '1.0 KB');
assert.equal(humanSize(256 * 1024), '256.0 KB');
assert.equal(humanSize('no-size'), '0 B');
"""
        )

    def test_file_query_preserves_workspace_relative_path(self) -> None:
        self.run_js(
            """
const url = new URL(consoleApiPath('file', undefined, 'tb-report', {
  path: 'reports/PR #5915 coverage.json',
}), 'http://tb.local');
assert.equal(url.pathname, '/api/tb-console');
assert.equal(url.searchParams.get('action'), 'file');
assert.equal(url.searchParams.get('id'), 'tb-report');
assert.equal(url.searchParams.get('path'), 'reports/PR #5915 coverage.json');
"""
        )


class FilePreviewMarkupTests(unittest.TestCase):
    def test_preview_has_loading_error_binary_and_truncation_states(self) -> None:
        block = between(source(), "    function FilePreview(", "    function ChangeBadge(")
        for marker in (
            'request("file", { id: taskId, params, signal: controller.signal })',
            '{ path: filePath, host_artifact: true }',
            '[taskId, filePath, hostArtifact]',
            "return () => controller.abort()",
            'role: "dialog"',
            '"aria-labelledby": "tbc-filepreview-title"',
            'h("pre", { className: "tbc-filepreviewbody" }',
            "正在读取文件…",
            "二进制文件，无法以文本预览。",
            "仅显示前 256 KB",
            "useModalFocus(panel, true",
            "重启或重载 DSH",
        ):
            self.assertIn(marker, block)

    def test_conversation_resolves_files_against_the_correct_pipeline_task(self) -> None:
        block = (
            between(source(), "    function ExternalLinks(", "    function PlanTimeline(")
            + between(source(), "    function PlanTimeline(", "    const HOME_PLAN_KEY")
        )
        for marker in (
            'h("strong", null, "本步交付")',
            "tbc-stepdelivery",
            "taskForStep",
            "find((step) => step.id === stepId)?.task_id",
            "item.step_id === stepId",
            "item.pipeline_id === plan.pipeline_id",
            "setPreview({ taskId: owner.id, path, ...(hostArtifact ? { hostArtifact: true } : {}) })",
            "hostArtifact: preview.hostArtifact",
            "humanSize(file.size)",
            'className: "tbc-convofilepath"',
            "preview && h(FilePreview, {",
            "taskId: preview.taskId",
            "useEffect(() => { setPreview(null); }, [plan.task_id]);",
        ):
            self.assertIn(marker, block)

    def test_task_details_use_actual_task_id_and_reset_preview_on_selection(self) -> None:
        block = between(source(), "    function TaskDetail(", "    function ManualTask(")
        for marker in (
            'h("span", null, "交付物")',
            "h(FileLink, { path: file.path, onClick: () => setPreviewPath(file.path) })",
            "previewPath && h(FilePreview, {",
            "taskId,",
            "path: previewPath,",
            "close: () => setPreviewPath(\"\")",
            "useEffect(() => { setPreviewPath(\"\"); }, [taskId]);",
        ):
            self.assertIn(marker, block)

    def test_pipeline_step_drawer_uses_the_global_file_preview(self) -> None:
        block = between(source(), "    function StepDrawer(", "        function ImportPipeline(")
        for marker in (
            'h("span", null, "交付物")',
            'h("span", null, "已核对文件")',
            "previewFileButton(file.path",
            "openFile({ taskId: step.task_id, path })",
        ):
            self.assertIn(marker, block)
        self.assertNotIn("previewPath", block)
        self.assertNotIn("setPreviewPath", block)
        self.assertNotIn("h(FilePreview", block)

    def test_preview_styles_are_bounded(self) -> None:
        text = source()
        for marker in (
            ".tbc-filelink",
            ".tbc-filelinks",
            ".tbc-filepreview",
            "max-height: 66vh",
            "overflow-wrap: anywhere",
        ):
            self.assertIn(marker, text)


if __name__ == "__main__":
    unittest.main()
