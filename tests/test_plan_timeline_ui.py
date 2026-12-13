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
    return slice_between(text, "    function planOutputChanges(", "    function ExternalLinks(")


def delivery_source(text: str) -> str:
    return slice_between(text, "    function ExternalLinks(", "    function PlanTimeline(")


def goal_source(text: str) -> str:
    return slice_between(
        text,
        'hasPipeline && h("section", { className: "tbc-convogoalcheck"',
        "            plan.fallback?.to",
    )


class PlanTimelineMarkupTests(unittest.TestCase):
    def test_each_step_owns_its_result_and_file_list(self) -> None:
        timeline = timeline_source(source())
        delivery = delivery_source(source())
        shown = delivery + timeline
        helpers = helper_source(source())
        for marker in (
            "tbc-stepdelivery",
            "本步交付",
            "tbc-convofiles",
            "tbc-convofilepath",
            "tbc-convofilesize",
            "humanSize(file.size)",
            "renderStepDelivery(stepOutputById.get(stage.key))",
            "tbc-node-delta",
            "tbc-delta-add",
            "tbc-delta-mod",
            "tbc-delta-del",
        ):
            self.assertIn(marker, shown)
        self.assertIn("function planStepOutputs(pipeline, progress)", helpers)
        self.assertIn("planStepOutputs(pipeline, progress)", timeline)
        self.assertNotIn('className: "tbc-convoutputs"', shown)
        self.assertNotIn('item.artifact && h("p"', shown)
        self.assertNotIn("outputView", shown)
        self.assertNotIn("FileReader", shown)
        self.assertNotIn("readFile", shown)

    def test_final_result_is_a_separate_reply_without_duplicating_files(self) -> None:
        timeline = timeline_source(source())
        shown = delivery_source(source()) + timeline
        for marker in (
            "finalView.visible",
            'className: "tbc-reply tbc-finalreply"',
            'className: "tbc-convofinal"',
            "最终成果",
            "最终回执",
            "tbc-convofinalmeta",
            "tbc-convofinalsummary",
            "view.gateLabel",
            "view.allowedFailures",
            "交付文件已分列在上方对应步骤下",
        ):
            self.assertIn(marker, shown)
        self.assertNotIn('"aria-live"', shown)
        self.assertLess(
            timeline.index("renderStepDelivery(stepOutputById.get(stage.key))"),
            timeline.index("finalView.visible &&"),
        )
        final_reply = timeline[timeline.index("finalView.visible &&"):]
        self.assertIn("h(FinalOutcomeCard", final_reply)
        self.assertNotIn("FileLink", final_reply)
        self.assertNotIn("tbc-convofiles", final_reply)

    def test_external_links_are_explicit_safe_anchors_not_synthetic_records(self) -> None:
        helpers = helper_source(source())
        delivery = delivery_source(source())
        self.assertIn("function planOutputLinks(item)", helpers)
        self.assertIn('["http:", "https:"].includes(url.protocol)', helpers)
        self.assertIn("url.username || url.password", helpers)
        self.assertIn("Never synthesize a Feishu record URL", helpers)
        for marker in (
            'target: "_blank"',
            'rel: "noopener noreferrer"',
            "新标签页打开",
            "相关链接",
            'className: "tbc-outputlink"',
            "h(ExternalLinks, { links: view.links })",
        ):
            self.assertIn(marker, delivery)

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
        self.assertIn('hasPipeline && h("section", { className: "tbc-convogoalcheck"', timeline)
        self.assertIn("planStepOutputs(pipeline, progress)", timeline)
        self.assertIn("planFinalView(pipeline, stepOutputs)", timeline)


@unittest.skipUnless(NODE, "Node is required for plan timeline helper checks")
class PlanTimelineHelperTests(unittest.TestCase):
    def run_helpers(self, assertions: str) -> None:
        program = (
            helper_source(source())
            + "\nconst assert = require('node:assert/strict');\n"
            + assertions
        )
        subprocess.run([NODE, "--eval", program], check=True, timeout=15)

    def test_every_pipeline_step_keeps_its_outputs_without_the_old_six_item_cap(self) -> None:
        self.run_helpers(
            """
const pipeline = { steps: Array.from({ length: 8 }, (_, index) => ({
  id: `s${index + 1}`, title: `步骤 ${index + 1}`, status: 'done',
})) };
pipeline.steps[0] = {
  id: 's1', title: '构建 API', status: 'done', artifact: '  API 已完成  ',
  files: [{ path: 'src/api.py', size: 1200 }, { path: 'README.md', size: 0 }],
  changes: { counts: { added: 3, modified: 1, deleted: 2 } },
};
pipeline.steps[1].files = [];
pipeline.steps[1].changes = { added: ['a', 'b'], modified: [], deleted: ['c'] };
const progress = { outputs: [{ step_id: 's1', artifact: '旧快照', files: [] }] };
const items = planStepOutputs(pipeline, progress);
assert.equal(items.length, 8);
assert.equal(items[0].title, '构建 API');
assert.equal(items[0].artifact, 'API 已完成');
assert.deepEqual(items[0].files, [
  { path: 'src/api.py', size: 1200 }, { path: 'README.md', size: 0 },
]);
assert.deepEqual(items[0].changes, { added: 3, modified: 1, deleted: 2 });
assert.deepEqual(items[1].changes, { added: 2, modified: 0, deleted: 1 });
assert.equal(items[7].key, 's8');
const legacy = planStepOutputs(null, { outputs: Array.from({ length: 8 }, (_, index) => ({
  step_id: `legacy-${index}`, title: `旧步骤 ${index}`, status: 'done', artifact: `结果 ${index}`,
})) });
assert.equal(legacy.length, 8);
assert.equal(legacy[7].artifact, '结果 7');
"""
        )

    def test_output_view_tolerates_partial_or_malformed_progress(self) -> None:
        self.run_helpers(
            """
assert.deepEqual(planStepOutputs(null, null), []);
const junk = planStepOutputs({ steps: [
  null, 'x',
  { title: '   ', files: [
    { path: '' }, { path: ' p ', size: -3 }, { path: 'q', size: '9' },
  ], artifact: { unexpected: true } },
] }, null);
assert.equal(junk.length, 1);
assert.equal(junk[0].title, '未命名步骤');
assert.equal(junk[0].artifact, '');
assert.deepEqual(junk[0].files, [
  { path: 'p', size: 0 }, { path: 'q', size: 0 },
]);
assert.deepEqual(junk[0].changes, { added: 0, modified: 0, deleted: 0 });
const legacy = planStepOutputs(null, { outputs: [
  { step_id: 'old', title: '旧步骤', artifact: ' 已归档 ', files: [{ path: ' old.txt ', size: 5 }] },
] });
assert.equal(legacy[0].status, 'done');
assert.equal(legacy[0].artifact, '已归档');
assert.deepEqual(legacy[0].files, [{ path: 'old.txt', size: 5 }]);
"""
        )

    def test_final_view_requires_real_completion_and_distinguishes_missing_gate(self) -> None:
        self.run_helpers(
            """
const items = [
  { key: 'a', title: '构建', status: 'done', artifact: '构建完成', files: [{ path: 'a.txt' }] },
  { key: 'b', title: '报告', status: 'done', artifact: '报告完成', files: [{ path: 'b.txt' }, { path: 'c.txt' }] },
];
for (const pipeline of [
  null, {}, { status: 'running' }, { status: 'blocked' },
  { status: 'done', gate: { status: 'failed' } },
  { status: 'done', gate: { status: 'running' } },
  { status: 'done', accept: { type: 'command' }, gate: null },
  { status: 'done', steps: [{ id: 'a', status: 'running' }] },
]) {
  assert.equal(planFinalView(pipeline, items).visible, false);
}
const noGate = planFinalView({
  status: 'done', updated_at: '2026-01-01T00:02:00Z',
  steps: [{ id: 'a', status: 'done' }, { id: 'b', status: 'done' }],
}, items);
assert.equal(noGate.visible, true);
assert.equal(noGate.gatePassed, false);
assert.equal(noGate.gateLabel, '未配置收尾验收');
assert.equal(noGate.done, 2);
assert.equal(noGate.total, 2);
assert.equal(noGate.fileCount, 3);
assert.equal(noGate.summary, '报告完成');
assert.equal(noGate.summaryTitle, '报告');
const passed = planFinalView({
  status: 'done', gate: { status: 'passed', at: '2026-01-01T00:03:00Z' },
  steps: [
    { id: 'a', status: 'done' }, { id: 'b', status: 'done' },
    { id: 'optional', status: 'failed', allow_failure: true },
  ],
}, items);
assert.equal(passed.visible, true);
assert.equal(passed.gatePassed, true);
assert.equal(passed.gateLabel, '收尾验收通过');
assert.equal(passed.done, 2);
assert.equal(passed.total, 3);
assert.equal(passed.allowedFailures, 1);
assert.equal(passed.finishedAt, '2026-01-01T00:03:00Z');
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


    def test_explicit_links_are_deduplicated_sanitized_and_labeled(self) -> None:
        program = helper_source(source()) + r"""
const assert = require('node:assert/strict');
const feishu = 'https://tenant.feishu.cn/base/app?table=tbl';
const links = planOutputLinks({
  artifact: `已更新 ${feishu}。报告 https://example.com/report, javascript:alert(1)`,
  prompt: `重复 ${feishu}；凭据 URL https://user:pass@example.com/private；ftp://example.com/file`,
  external_links: [{ url: 'https://example.com/report,' }],
  result: { links: ['https://docs.larksuite.com/docx/abc）'] },
});
assert.deepEqual(links.map((link) => link.url).sort(), [
  feishu,
  'https://example.com/report',
  'https://docs.larksuite.com/docx/abc',
].sort());
const feishuLink = links.find((link) => link.url === feishu);
const larkLink = links.find((link) => link.url.includes('docs.larksuite.com'));
assert.equal(feishuLink.kind, 'feishu');
assert.equal(feishuLink.label, '打开飞书 · tenant.feishu.cn');
assert.equal(larkLink.kind, 'feishu');
assert.equal(links.some((link) => link.url.includes('user:pass')), false);
assert.equal(planOutputLinks({ artifact: 'https://' }).length, 0);
assert.equal(planOutputLinks({ artifact: 'javascript:alert(1)' }).length, 0);
assert.deepEqual(planOutputLinks(null), []);
"""
        subprocess.run([NODE, "--eval", program], check=True, timeout=15)


@unittest.skipUnless(NODE, "Node is required for plan timeline render checks")
class PlanTimelineRenderTests(unittest.TestCase):
    def test_step_files_and_final_reply_have_the_expected_structure(self) -> None:
        program = helper_source(source()) + "\n" + delivery_source(source()) + "\n" + timeline_source(source()) + r"""
const assert = require('node:assert/strict');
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
const FilePreview = (props) => h('div', { 'data-preview': props.path });
const PipelineStatus = () => null;
const Progress = () => null;
const Status = () => null;
const Data = () => null;
const Notice = ({ children }) => h('div', null, children);
let state = [];
function useState(initial) {
  const index = state.length;
  state.push(initial);
  return [initial, (value) => {
    state[index] = typeof value === 'function' ? value(state[index]) : value;
  }];
}
const useEffect = () => {};
const useAction = () => ({ pending: false, error: '', run: () => {} });
const LABELS = { done: '已完成', running: '执行中' };
const DONE = new Set(['done']);
function planStages(_plan, pipeline) {
  return pipeline.steps.map((step) => ({
    key: step.id, label: step.title, state: step.status, detail: step.id,
  }));
}
const planWorkspaceSummary = () => '/tmp/workspace';
const taskDuration = () => '';
const conversationElapsed = () => '2 分钟';
const formatDate = (value) => value || '';
const humanSize = (size) => size >= 1024 ? (size / 1024).toFixed(1) + ' KB' : size + ' B';
const request = async () => { throw new Error('initial render must not call the API'); };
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
const plan = {
  task_id: 'plan-main', pipeline_id: 'pl-main', goal: '整理交付', status: 'dispatched',
  task_status: 'done', created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:02:00Z', attachments: [],
  progress: {
    state: 'done', done: 2, total: 2, finished_at: '2026-01-01T00:02:00Z',
    updated_at: '2026-01-01T00:02:00Z', outputs: [], attention: [],
  },
};
const pipeline = {
  id: 'pl-main', title: '整理交付', status: 'done',
  updated_at: '2026-01-01T00:02:00Z',
  gate: { status: 'passed', at: '2026-01-01T00:02:00Z' },
  steps: [
    {
      id: 'collect', title: '收集', status: 'done', task_id: 'task-collect',
      artifact: '已收集 2 条记录', files: [{ path: 'data/records.json', size: 1200 }],
      changes: { counts: { added: 1, modified: 0, deleted: 0 } },
    },
    {
      id: 'report', title: '汇总', status: 'done', task_id: 'task-report',
      artifact: '报告已生成，飞书已更新 https://example.feishu.cn/base/app?table=tbl。',
      prompt: '回写 https://example.feishu.cn/base/app?table=tbl',
      files: [{ path: 'reports/final.md', size: 2048 }],
      changes: { counts: { added: 0, modified: 0, deleted: 0 } },
    },
  ],
};
const data = { tasks: [
  { id: 'wrong-task', step_id: 'collect', pipeline_id: 'pl-other' },
  { id: 'task-collect', step_id: 'collect', pipeline_id: 'pl-main' },
  { id: 'task-report', step_id: 'report', pipeline_id: 'pl-main' },
] };
state = [];
const tree = PlanTimeline({
  plan, pipeline, data, openPipeline: () => {}, refresh: () => {},
});
const cards = findAll(tree, (node) => hasClass(node, 'tbc-stepdelivery'));
assert.equal(cards.length, 2);
assert.doesNotMatch(textOf(cards[0]), /已收集 2 条记录/);
assert.match(textOf(cards[0]), /data\/records\.json/);
assert.doesNotMatch(textOf(cards[0]), /reports\/final\.md/);
assert.doesNotMatch(textOf(cards[1]), /报告已生成/);
assert.match(textOf(cards[1]), /reports\/final\.md/);
assert.equal(findAll(tree, (node) => hasClass(node, 'tbc-convoutputs')).length, 0);
const judgment = StepDelivery({ item: {
  key: 'judge', title: '修复完整性判断', status: 'done',
  artifact: '两条均成立，可修复', files: [],
} });
assert.match(textOf(judgment), /两条均成立，可修复/);
assert.doesNotMatch(textOf(judgment), /本步没有单独交付文件/);
const artifactPath = '/Users/example/.tb/artifacts/pl-20261211-180001-4fe6b3/assess-pr-fixes.txt';
const persisted = planStepOutputs({ steps: [{
  id: 'persisted', title: 'PR 判断', status: 'done', deliverables: [],
  artifact: artifactPath + '（完整上游产物已落盘；按需读取，不要把全文复制到下游 prompt）',
}] }, null)[0];
assert.equal(persisted.files.length, 1);
assert.equal(persisted.files[0].path, artifactPath);
assert.equal(persisted.files[0].artifact_ref, true);
let hostPreview = null;
const persistedCard = StepDelivery({
  item: persisted, taskId: 'task-persisted',
  onPreview: (path, hostArtifact) => { hostPreview = { path, hostArtifact }; },
});
assert.match(textOf(persistedCard), /assess-pr-fixes\.txt/);
assert.match(textOf(persistedCard), /Host 落盘产物/);
assert.doesNotMatch(textOf(persistedCard), /完整上游产物已落盘/);
const hostFileButtons = findAll(persistedCard, (node) => hasClass(node, 'tbc-filelink'));
assert.equal(hostFileButtons.length, 1);
hostFileButtons[0].props.onClick();
assert.deepEqual(hostPreview, { path: artifactPath, hostArtifact: true });
const fileButtons = findAll(tree, (node) => hasClass(node, 'tbc-filelink'));
assert.equal(fileButtons.length, 2);
const externalLinks = findAll(tree, (node) => hasClass(node, 'tbc-outputlink'));
assert.equal(externalLinks.length, 2); // The step and final card each expose the same explicit URL.
assert.equal(new Set(externalLinks.map((link) => link.props.href)).size, 1);
assert.equal(externalLinks[0].props.href, 'https://example.feishu.cn/base/app?table=tbl');
assert.equal(externalLinks[0].props.target, '_blank');
assert.equal(externalLinks[0].props.rel, 'noopener noreferrer');
assert.equal(externalLinks[0].props.onClick, undefined);
fileButtons[0].props.onClick();
assert.deepEqual(state[1], { taskId: 'task-collect', path: 'data/records.json' });
fileButtons[1].props.onClick();
assert.deepEqual(state[1], { taskId: 'task-report', path: 'reports/final.md' });
const replies = findAll(tree, (node) => hasClass(node, 'tbc-reply'));
assert.equal(replies.length, 2);
assert.equal(hasClass(replies[1], 'tbc-finalreply'), true);
assert.match(textOf(replies[1]), /最终成果/);
assert.match(textOf(replies[1]), /收尾验收通过/);
assert.match(textOf(replies[1]), /报告已生成/);
assert.match(textOf(replies[1]), /2 个/);
assert.equal(findAll(replies[1], (node) => hasClass(node, 'tbc-convofiles')).length, 0);
const directReplies = tree.children.filter((node) => hasClass(node, 'tbc-reply'));
assert.equal(directReplies.length, 2);
assert.equal(hasClass(directReplies[1], 'tbc-finalreply'), true);
state = [];
const running = PlanTimeline({
  plan: { ...plan, progress: { ...plan.progress, state: 'running' } },
  pipeline: { ...pipeline, status: 'running', gate: null },
  data, openPipeline: () => {}, refresh: () => {},
});
assert.equal(findAll(running, (node) => hasClass(node, 'tbc-finalreply')).length, 0);
"""
        subprocess.run([NODE, "--eval", program], check=True, timeout=15)


if __name__ == "__main__":
    unittest.main()
