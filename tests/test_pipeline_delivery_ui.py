from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "dsh-plugin" / "client.js"
NODE = shutil.which("node")


def source() -> str:
    return CLIENT.read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


def shared_source(text: str) -> str:
    return (
        between(text, "    function planOutputChanges(", "    function ExternalLinks(")
        + between(text, "    function ExternalLinks(", "    function PlanTimeline(")
    )


class PipelineDeliveryMarkupTests(unittest.TestCase):
    def test_canvas_stays_large_and_delivery_is_a_separate_hidden_view(self) -> None:
        text = source()
        pipeline = between(text, "    function Pipeline({", "    function RetryPipeline(")
        for marker in (
            'useState("graph")',
            "toggleDeliveries",
            'panelView === "delivery" ? "返回依赖图" : "交付成果"',
            'id: "tbc-canvas-" + pipeline.id',
            'hidden: panelView !== "graph"',
            'className: "tbc-flowdeliveryview"',
            'hidden: panelView !== "delivery"',
            "h(PipelineDeliveries, { pipeline, steps, onPreview: openFile })",
            'useEffect(() => { setPanelView("graph"); openFile(null); }, [currentId]);',
        ):
            self.assertIn(marker, pipeline)
        self.assertNotIn("plan,", pipeline.split("\n", 1)[0])
        self.assertNotIn("tbc-flowcanvas", text)
        self.assertNotIn("preview", pipeline)
        self.assertNotIn("h(FilePreview", pipeline)
        self.assertIn('h(Notice, { error: true }, action.error),\n              h(Graph,', pipeline)
        graph_index = pipeline.index("              h(Graph,")
        self.assertNotIn("h(GateLine", pipeline[:graph_index])
        self.assertNotIn("h(IsolationLine", pipeline[:graph_index])
        delivery = pipeline[pipeline.index('className: "tbc-flowdeliveryview"'):]
        self.assertLess(delivery.index("h(GateLine"), delivery.index("h(PipelineDeliveries"))
        self.assertLess(delivery.index("h(IsolationLine"), delivery.index("h(PipelineDeliveries"))
        self.assertIn(
            ".tbc-flow-main { display: flex; flex-direction: column; min-width: 0; min-height: 0; }",
            text,
        )
        self.assertIn(".tbc-flowpanel { flex: 1; min-height: 0;", text)
        self.assertIn(".tbc-graph[hidden],.tbc-flowdeliveryview[hidden] { display: none; }", text)

    def test_pipeline_and_drawer_files_use_the_app_level_preview(self) -> None:
        text = source()
        app = between(text, "    function App({", "    function ConsolePanel(")
        drawer = between(text, "    function StepDrawer(", "        function ImportPipeline(")
        for marker in (
            "const [filePreview, setFilePreview] = useState(null)",
            "openFile: setFilePreview",
            "filePreview && h(FilePreview, {",
            "taskId: filePreview.taskId",
            "path: filePreview.path",
            "close: () => setFilePreview(null)",
        ):
            self.assertIn(marker, app)
        self.assertGreater(app.index("filePreview && h(FilePreview"), app.index('className: "tbc-content"'))
        self.assertIn("\n        filePreview && h(FilePreview", app) # A root sibling of tbc-content.
        self.assertIn('openFile({ taskId: step.task_id, path })', drawer)
        self.assertNotIn("previewPath", drawer)
        self.assertNotIn("h(FilePreview", drawer)
        graph = between(text, "    function Graph(", "    function StepDrawer(")
        self.assertIn('return h("div", { className: "tbc-graph", hidden, id },', graph)

    def test_canvas_nodes_keep_only_title_and_status(self) -> None:
        text = source()
        graph = between(text, "    function Graph(", "    function StepDrawer(")
        nodes = graph[graph.index("graph.nodes.map"):]
        for marker in ("h(\"strong\", null, node.step.title || node.id)", "h(StepStatus, { step: node.step })"):
            self.assertIn(marker, nodes)
        for removed in ("QUEUES[", "ChangeBadge", "task_duration", "tbc-node-time"):
            self.assertNotIn(removed, nodes)
        self.assertIn('graph.nodes.length + " 步 · 点击查看详情"', graph)
        self.assertIn('title: "点击节点查看详情；方向键定位，Enter 打开"', graph)
        deliveries = between(text, "    function PipelineDeliveries(", "    function Pipeline({")
        for preserved in ("QUEUES[item.tier || item.queue]", "item.task_id", "shown.task_duration"):
            self.assertIn(preserved, deliveries)


class PipelineDeliveryRenderTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "Node.js is required")
    def test_codex_pipeline_renders_step_files_links_and_final_outcome(self) -> None:
        program = shared_source(source()) + "\n" + between(
            source(), "    function PipelineDeliveries(", "    function Pipeline({") + r"""
const assert = require('node:assert/strict');
const React = { Fragment: 'fragment' };
function h(type, props, ...children) {
  const properties = { ...(props || {}) };
  const flattened = children.flat(Infinity).filter((child) => (
    child !== null && child !== undefined && child !== false && child !== true
  ));
  if (flattened.length) properties.children = flattened;
  if (typeof type === 'function') return type(properties);
  return { type, props: properties, children: flattened };
}
const Button = ({ children, ...props }) => h('button', props, children);
const FileLink = (props) => h('button', {
  type: 'button', className: 'tbc-filelink', onClick: props.onClick,
}, props.path);
const Status = ({ state }) => h('span', { className: 'tbc-status' }, state);
const QUEUES = { high: '高档', low: '低档' };
const formatDate = (value) => value || '';
const humanSize = (size) => size >= 1024 ? (size / 1024).toFixed(1) + ' KB' : size + ' B';
function findAll(node, predicate, found = []) {
  if (Array.isArray(node)) {
    node.forEach((child) => findAll(child, predicate, found));
    return found;
  }
  if (!node || typeof node !== 'object') return found;
  if (predicate(node)) found.push(node);
  (node.children || []).forEach((child) => findAll(child, predicate, found));
  return found;
}
function hasClass(node, name) {
  return String(node.props?.className || '').split(/\s+/).includes(name);
}
function textOf(node) {
  if (node === null || node === undefined || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join(' ');
  return textOf(node.children || []);
}
const feishu = 'https://tenant.feishu.cn/base/app?table=tbl';
const pipeline = {
  id: 'pl-codex', title: 'Codex 直接创建的流水线', status: 'done',
  accept: { type: 'command', argv: ['true'] },
  gate: { status: 'passed', at: '2026-01-01T00:02:00Z' },
  steps: [
    {
      id: 'collect', title: '收集', status: 'done', task_id: 'task-collect', tier: 'high',
      artifact: '已收集 2 条记录', files: [{ path: 'data/records.json', size: 1200 }],
      changes: { counts: { added: 1, modified: 0, deleted: 0 } },
    },
    {
      id: 'update', title: '回写飞书', status: 'done', task_id: 'task-feishu', tier: 'low',
      artifact: `飞书已更新 ${feishu}。`, prompt: `回写地址 ${feishu}`,
      files: [{ path: 'reports/final.md', size: 2048 }],
      changes: { counts: { added: 0, modified: 1, deleted: 0 } },
    },
  ],
};
const steps = pipeline.steps.map((step) => ({
  ...step, task_duration: step.id === 'collect' ? '3 秒' : '5 秒',
}));
let preview = null;
const tree = PipelineDeliveries({ pipeline, steps, onPreview: (value) => { preview = value; } });
const cards = findAll(tree, (node) => hasClass(node, 'tbc-stepdelivery'));
assert.equal(cards.length, 2);
assert.doesNotMatch(textOf(cards[0]), /已收集 2 条记录/);
assert.match(textOf(cards[0]), /data\/records\.json/);
assert.doesNotMatch(textOf(cards[0]), /reports\/final\.md/);
assert.doesNotMatch(textOf(cards[1]), /飞书已更新/);
assert.match(textOf(cards[1]), /reports\/final\.md/);
const fileButtons = findAll(tree, (node) => hasClass(node, 'tbc-filelink'));
assert.equal(fileButtons.length, 2);
fileButtons[0].props.onClick();
assert.deepEqual(preview, { taskId: 'task-collect', path: 'data/records.json' });
fileButtons[1].props.onClick();
assert.deepEqual(preview, { taskId: 'task-feishu', path: 'reports/final.md' });
const externalLinks = findAll(tree, (node) => hasClass(node, 'tbc-outputlink'));
assert.equal(externalLinks.length, 2); // The update step and the final card, without URL duplication inside either.
externalLinks.forEach((link) => {
  assert.equal(link.props.href, feishu);
  assert.equal(link.props.target, '_blank');
  assert.equal(link.props.rel, 'noopener noreferrer');
  assert.equal(link.props.onClick, undefined);
});
const finalCards = findAll(tree, (node) => hasClass(node, 'tbc-convofinal'));
assert.equal(finalCards.length, 1);
assert.match(textOf(finalCards[0]), /最终成果/);
assert.match(textOf(finalCards[0]), /2 \/ 2/);
assert.match(textOf(finalCards[0]), /收尾验收通过/);
assert.match(textOf(finalCards[0]), /打开飞书/);
assert.equal(findAll(finalCards[0], (node) => hasClass(node, 'tbc-convofiles')).length, 0);
assert.match(textOf(finalCards[0]), /飞书已更新/);
const deliverySection = findAll(tree, (node) => hasClass(node, 'tbc-flowdeliveries'))[0];
assert.match(textOf(deliverySection), /高档/);
assert.match(textOf(deliverySection), /task-collect/);
assert.match(textOf(deliverySection), /用时 3 秒/);

const running = PipelineDeliveries({
  pipeline: {
    ...pipeline, status: 'running', gate: null,
    steps: [pipeline.steps[0], {
      ...pipeline.steps[1], status: 'running', artifact: '', files: [],
    }],
  },
  steps,
  onPreview: () => {},
});
assert.equal(findAll(running, (node) => hasClass(node, 'tbc-convofinal')).length, 0);
assert.equal(findAll(running, (node) => hasClass(node, 'tbc-stepdelivery')).length, 1);
assert.match(textOf(running), /步骤完成后，相关链接和交付文件会显示在这里/);
"""
        subprocess.run([NODE, "--eval", program], check=True, timeout=15)


if __name__ == "__main__":
    unittest.main()
