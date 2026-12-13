from __future__ import annotations
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from tb.config import DEFAULT_CONFIG, load_config, save_config
ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / 'orchestration' / 'plugin-contract.json').read_text(encoding='utf-8'))

def node_executable() -> str | None:
    node = shutil.which('node')
    if not node:
        return None
    try:
        return subprocess.check_output([node, '--eval', 'process.stdout.write(process.execPath)'], text=True, timeout=10).strip()
    except (OSError, subprocess.SubprocessError):
        return node
NODE = node_executable()

def host_action_set(source: str, name: str) -> set[str]:
    match = re.search(f'const {name} = new Set\\(\\[(.*?)\\]\\);', source, re.DOTALL)
    if not match:
        raise AssertionError(f'missing Host action set: {name}')
    return set(re.findall('["\\\']([a-z][a-z0-9_]*)["\\\']', match.group(1)))

def python_string_assignment(name: str) -> tuple[str, ...]:
    tree = ast.parse((ROOT / 'tb' / 'plugin_api.py').read_text(encoding='utf-8'))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any((isinstance(target, ast.Name) and target.id == name for target in node.targets)):
            value = ast.literal_eval(node.value)
            return tuple(value)
    raise AssertionError(f'missing Python assignment: {name}')

def cli_actions() -> set[str]:
    tree = ast.parse((ROOT / 'tb' / 'plugin_api.py').read_text(encoding='utf-8'))
    actions = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare) or len(node.ops) != 1:
            continue
        if not isinstance(node.left, ast.Name) or node.left.id != 'action':
            continue
        if isinstance(node.ops[0], ast.Eq) and isinstance(node.comparators[0], ast.Constant):
            actions.add(node.comparators[0].value)
    return actions

class ContractAlignmentTests(unittest.TestCase):

    def test_contract_host_client_and_cli_action_names_align(self) -> None:
        host = (ROOT / 'dsh-plugin' / 'index.js').read_text(encoding='utf-8')
        client = (ROOT / 'dsh-plugin' / 'client.js').read_text(encoding='utf-8')
        expected_get = set(CONTRACT['http']['get'])
        expected_post = set(CONTRACT['http']['post'])
        self.assertEqual(host_action_set(host, 'GET_ACTIONS'), expected_get)
        self.assertEqual(host_action_set(host, 'POST_ACTIONS'), expected_post)
        direct = set(re.findall('\\brequest\\(\\s*["\\\']([a-z][a-z0-9_]*)["\\\']', client))
        mutations = set(re.findall('\\bmutate\\(\\s*[^,\\n]+,\\s*["\\\']([a-z][a-z0-9_]*)["\\\']', client))
        workers = set(re.findall('\\bworkerAction\\(\\s*[^,\\n]+,\\s*["\\\']([a-z][a-z0-9_]*)["\\\']', client))
        self.assertEqual(direct | mutations | workers, expected_get | expected_post)
        self.assertEqual(cli_actions(), (expected_get | expected_post) - {'models'})

    def test_contract_setup_and_task_summary_fields_align(self) -> None:
        client = (ROOT / 'dsh-plugin' / 'client.js').read_text(encoding='utf-8')
        worker_form = client.split('function workerForm', 1)[1].split('function allWorkerForms', 1)[0]
        setup_save = client.split('function save(event)', 1)[1].split('const noModels', 1)[0]
        for field in python_string_assignment('SETUP_FIELDS'):
            self.assertIn(field, worker_form)
        self.assertIn('workerForm(forms[tier])', setup_save)
        self.assertIn('单队列任务', client)
        self.assertNotIn('tasks_by_queue', client)
        self.assertIn('困难任务、评审', client)
        self.assertIn('request("save_setup", { body })', setup_save)
        self.assertEqual(set(python_string_assignment('TASK_SUMMARY_FIELDS')), set(CONTRACT['task_summary']))
        self.assertEqual(CONTRACT['setup']['tiers'], ['high', 'mid', 'low'])
        self.assertEqual(CONTRACT['setup']['default'], {'provider': 'dsh', 'model': '', 'dsh_provider': ''})

    def test_rejected_step_review_and_task_timings_are_exposed(self) -> None:
        client = (ROOT / 'dsh-plugin' / 'client.js').read_text(encoding='utf-8')
        for marker in ('发起 AI 验收', 'AI 复核', '原验收记录', '复核未通过', '查看复核任务', '复核通过后自动继续流水线', '执行时长', 'taskDuration', 'tbc-duration', 'tbc-node-time', 'task_duration', 'step.reviews'):
            self.assertIn(marker, client)
        host = (ROOT / 'dsh-plugin' / 'index.js').read_text(encoding='utf-8')
        self.assertIn('"step_review"', host)
        api = (ROOT / 'tb' / 'plugin_api.py').read_text(encoding='utf-8')
        self.assertIn('started_at', api)
        self.assertIn('finished_at', api)
        self.assertIn('"reviews"', (ROOT / 'tb' / 'review.py').read_text(encoding='utf-8'))

    def test_native_sidebar_and_main_panel_contract(self) -> None:
        client = (ROOT / 'dsh-plugin' / 'client.js').read_text(encoding='utf-8')
        manifest = json.loads((ROOT / 'dsh-plugin' / 'package.json').read_text(encoding='utf-8'))
        self.assertIn('ctx.slots.inject("sidebar.panellist"', client)
        self.assertIn('ctx.slots.inject("main"', client)
        self.assertIn('key: "tb-console"', client)
        self.assertIn('id: "tb-console"', client)
        self.assertNotIn('"sidebar.item"', client)
        self.assertIn('slots', manifest['dsh']['client']['inject'])
        self.assertIn('embedded: true', client)

    def test_pipeline_flow_exposes_progress_plain_statuses_and_guided_example(self) -> None:
        client = (ROOT / 'dsh-plugin' / 'client.js').read_text(encoding='utf-8')
        for marker in ('function Progress', 'function pipelineStats', '整体进度', '点击节点查看详情', '等待前置', '校准状态', '全部关联任务', 'tbc-danger', '填入分叉示例', 'const EXAMPLE', 'tbc-wires', 'aria-pressed', 'tbc-drawer', 'needs_input: "等待回答"', 'input_blocked: "输入阻塞"', 'waiting_input: "等待回答"'):
            self.assertIn(marker, client)
        self.assertIn('page === "queue" && h(Queue', client)
        self.assertIn('page === "pipeline" && h(Pipeline', client)
        self.assertNotIn('RESUME / 恢复', client)
        self.assertNotIn('从左至右按依赖层级', client)

    @unittest.skipUnless(NODE, 'Node is required for progress state checks')
    def test_pipeline_progress_colours_match_execution_state(self) -> None:
        client = (ROOT / 'dsh-plugin' / 'client.js').read_text(encoding='utf-8')
        helpers = client[client.index('  function allowedStepFailed('):client.index('  function stepScope(')]
        progress = client[client.index('    function Progress('):client.index('    function GateLine(')]
        program = helpers + progress + """
const h = (type, props, ...children) => ({ type, props: props || {}, children });
const assert = require('node:assert/strict');
const running = Progress({ pipeline: { status: 'running', steps: [{ status: 'done' }, { status: 'running' }] } });
assert.equal(running.props['data-state'], 'running');
assert.equal(running.children[0].props.value, 1);
assert.equal(running.children[0].props.max, 2);
const done = Progress({ pipeline: { status: 'done', steps: [{ status: 'done' }] } });
assert.equal(done.props['data-state'], 'done');
assert.equal(done.children[0].props.value, 1);
assert.equal(done.children[0].props.max, 1);
"""
        subprocess.run([NODE, '--eval', program], check=True, timeout=10)
        for state, colour in (('running', '--tb-color-info'), ('done', '--tb-color-success')):
            for browser in ('::-webkit-progress-value', '::-moz-progress-bar'):
                selector = f'.tbc-progress[data-state={state}] progress{browser}'
                self.assertIn(selector + ' { background: var(' + colour + '); }', client)

    @unittest.skipUnless(NODE, 'Node is required for composer key checks')
    def test_home_composer_enter_sends_and_empty_click_is_explained(self) -> None:
        source = (ROOT / 'dsh-plugin' / 'client.js').read_text(encoding='utf-8')
        self.assertIn('请先填写任务目标。', source)
        self.assertIn('正在创建流水线…', source)
        self.assertIn('Enter 发送，Shift+Enter 换行', source)
        self.assertNotIn('disabled: action.pending || !ready', source)
        start = source.index('  function composerSubmits(')
        helper = source[start:source.index('  function encodeFile(')]
        program = helper + "\nconst assert = require('node:assert/strict');\nconst enter = { key: 'Enter', shiftKey: false, altKey: false, ctrlKey: false, metaKey: false, repeat: false, isComposing: false, keyCode: 13 };\nassert.equal(composerSubmits(enter), true);\nassert.equal(composerSubmits({ ...enter, shiftKey: true }), false);\nassert.equal(composerSubmits({ ...enter, metaKey: true }), false);\nassert.equal(composerSubmits({ ...enter, isComposing: true }), false);\nassert.equal(composerSubmits({ ...enter, keyCode: 229 }), false);\nassert.equal(composerSubmits({ ...enter, nativeEvent: { isComposing: true, keyCode: 13 } }), false);\nassert.equal(composerSubmits({ ...enter, key: 'a' }), false);\n"
        subprocess.run([NODE, '--eval', program], check=True, timeout=10)

    @unittest.skipUnless(NODE, 'Node is required for API path checks')
    def test_plan_submit_always_uses_the_extended_body_limit(self) -> None:
        source = (ROOT / 'dsh-plugin' / 'client.js').read_text(encoding='utf-8')
        start = source.index('  function consoleApiPath(')
        helper = source[start:source.index('  async function request(')]
        program = helper + "\nconst assert = require('node:assert/strict');\nassert.equal(consoleApiPath('overview'), '/api/tb-console?action=overview');\nassert.equal(consoleApiPath('task', undefined, 'tb-1'), '/api/tb-console?action=task&id=tb-1');\nassert.equal(consoleApiPath('save_setup', { workers: {} }), '/api/tb-console');\nassert.match(consoleApiPath('plan_submit', { goal: 'a', workspace: '', attachments: [] }), /[?&]action=plan_submit/);\nassert.match(consoleApiPath('plan_submit', { goal: 'a', attachments: [{ name: 'a', data: 'qq==' }] }), /action=plan_submit/);\n"
        subprocess.run([NODE, '--eval', program], check=True, timeout=10)

    @unittest.skipUnless(NODE, 'Node is required for DAG geometry checks')
    def test_pipeline_dag_routes_forks_joins_and_cross_stage_dependencies(self) -> None:
        source = (ROOT / 'dsh-plugin' / 'client.js').read_text(encoding='utf-8')
        geometry = source[source.index('  function stepId('):source.index('  function applyPlugin(')]
        program = "\nconst assert = require('node:assert/strict');\nconst stringValue = v => String(v ?? '');\n" + geometry + "\nconst step = (id, ...depends_on) => ({id, depends_on});\nconst graph = layoutDag(buildDag([step('done', 'left', 'right', 'start'),\n  step('right', 'start'), step('start'), step('left', 'start')]));\nassert.deepEqual(graph.lanes.map(l => l.count), [1, 2, 1]);\nassert.equal(graph.edges.length, 5);\nconst edges = new Map(graph.edges.map(e => [`${e.source.id}:${e.target.id}`, e]));\nfor (const k of ['start:left', 'start:right', 'left:done', 'right:done']) {\n  assert.match(edges.get(k).path, / C/);\n}\nconst skip = edges.get('start:done');\nconst gutter = Number(skip.path.match(/ V(\\d+)/)[1]);\nassert(gutter > Math.max(...graph.nodes.map(n => n.y + graph.nodeHeight)));\nassert(gutter < graph.height);\nconst sparse = layoutDag(buildDag([step('one'), step('two', 'absent')]));\nassert.equal(sparse.edges.length, 0);\nconst cyclic = layoutDag(buildDag([step('a', 'b'), step('b', 'a')]));\nassert(cyclic.cyclic);\nassert.equal(cyclic.edges.length, 0);\n"
        subprocess.run([NODE, '--eval', program], check=True, timeout=10)

class CliIntegrationTests(unittest.TestCase):

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix='tb-plugin-integration-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.data_dir = self.root / 'data'
        self.dsh_home = self.root / 'dsh-home'
        self.secret = 'integration-fixture-secret-not-a-real-credential'
        config = deepcopy(DEFAULT_CONFIG)
        config['auto_start_workers'] = False
        config['future_top_level'] = {'preserve': [1, 2, 3]}
        config['workers']['mid'].update(provider='dsh', model='', dsh_provider='', dsh_profile='tb-agent', dsh_home=str(self.dsh_home), dsh_timeout_seconds=1800, future_worker_field='preserve-me', api_key=self.secret)
        save_config(config, self.data_dir / 'config.yaml')
        self.worker_may_be_running = False
        self.addCleanup(self.stop_worker_after_test)

    def environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env['HOME'] = str(self.home)
        env['TB_DATA_DIR'] = str(self.data_dir)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        old_pythonpath = env.get('PYTHONPATH')
        env['PYTHONPATH'] = str(ROOT) + (os.pathsep + old_pythonpath if old_pythonpath else '')
        return env

    def api_raw(self, request: dict) -> tuple[dict, str]:
        process = subprocess.run([str(ROOT / 'bin' / 'tb'), 'api'], cwd=self.workspace, env=self.environment(), input=json.dumps(request, ensure_ascii=False), text=True, capture_output=True, timeout=20, check=False)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, '')
        self.assertEqual(len(process.stdout.splitlines()), 1, process.stdout)
        response = json.loads(process.stdout)
        self.assertIsInstance(response, dict)
        self.assertIsInstance(response.get('ok'), bool)
        return (response, process.stdout)

    def api(self, action: str, **payload) -> dict:
        (response, _) = self.api_raw({'action': action, **payload})
        self.assertTrue(response['ok'], response)
        self.assertIn('data', response)
        return response['data']

    def stop_worker_after_test(self) -> None:
        if not self.worker_may_be_running:
            return
        subprocess.run([str(ROOT / 'bin' / 'tb'), 'api'], cwd=self.workspace, env=self.environment(), input='{"action":"worker_stop"}', text=True, capture_output=True, timeout=20, check=False)
        self.worker_may_be_running = False

    def test_real_bin_tb_api_full_smoke_uses_only_temp_files(self) -> None:
        (initial, initial_raw) = self.api_raw({'action': 'overview'})
        self.assertTrue(initial['ok'], initial)
        self.assertEqual(set(initial['data']), {'worker', 'tiers', 'config', 'workspaces', 'tasks', 'pipelines', 'plans', 'counts'})
        self.assertEqual(initial['data']['tasks'], [])
        self.assertEqual(initial['data']['pipelines'], [])
        self.assertEqual(initial['data']['plans'], [])
        for tier in ('high', 'mid', 'low'):
            tier_cfg = initial['data']['tiers'][tier]
            self.assertEqual(tier_cfg['provider'], 'dsh')
            self.assertEqual(tier_cfg['model'], '')
            self.assertEqual(tier_cfg['dsh_provider'], '')
        self.assertEqual(initial['data']['tiers']['mid']['dsh_profile'], 'tb-agent')
        self.assertEqual(initial['data']['tiers']['mid']['dsh_home'], str(self.dsh_home))
        self.assertNotIn(self.secret, initial_raw)
        self.worker_may_be_running = True
        started = self.api('worker_start')
        self.assertTrue(started['running'], started)
        stopped = self.api('worker_stop')
        self.assertFalse(stopped['running'], stopped)
        self.worker_may_be_running = False
        (setup, setup_raw) = self.api_raw({'action': 'save_setup', 'tiers': {'mid': {'provider': 'dsh', 'model': '', 'dsh_provider': 'stale-route-must-be-cleared', 'dsh_profile': 'tb-agent', 'dsh_home': str(self.dsh_home), 'dsh_timeout_seconds': 1800}}})
        self.assertTrue(setup['ok'], setup)
        saved_worker = setup['data']['tiers']['mid']
        self.assertEqual(saved_worker['model'], '')
        self.assertEqual(saved_worker['dsh_provider'], '')
        self.assertEqual(saved_worker['dsh_profile'], 'tb-agent')
        self.assertEqual(saved_worker['dsh_home'], str(self.dsh_home))
        self.assertNotIn(self.secret, setup_raw)
        self.assertNotIn('api_key', setup_raw)
        task = self.api('enqueue', tier='mid', title='Real CLI manual Task', prompt='Read the temporary workspace only', workspace=str(self.workspace), manual=True, accept_command=f"{sys.executable} -c 'pass'")
        task_id = task['id']
        pending_path = self.data_dir / 'tasks' / 'pending' / f'{task_id}.json'
        self.assertTrue(pending_path.is_file(), pending_path)
        self.assertEqual(json.loads(pending_path.read_text(encoding='utf-8'))['prompt'], task['prompt'])
        detail = self.api('task', id=task_id)
        self.assertEqual(detail['workspace'], str(self.workspace))
        self.assertEqual(detail['accept']['type'], 'command')
        canceled = self.api('cancel', id=task_id)
        self.assertEqual(canceled['status'], 'canceled')
        canceled_path = self.data_dir / 'tasks' / 'canceled' / f'{task_id}.json'
        self.assertTrue(canceled_path.is_file(), canceled_path)
        self.assertFalse(pending_path.exists())
        self.assertEqual(self.api('task', id=task_id)['status'], 'canceled')
        document = {'title': 'Real CLI two-step Pipeline', 'workspace': str(self.workspace), 'steps': [{'id': 'first', 'title': 'First real file step', 'queue': 'low', 'prompt': 'Produce a temporary artifact', 'accept': {'type': 'text'}}, {'id': 'second', 'title': 'Dependent real file step', 'queue': 'mid', 'prompt': 'Consume the first artifact', 'needs': ['first']}]}
        pipeline = self.api('pipeline_submit', document=document)
        pipeline_id = pipeline['id']
        self.assertEqual([step['status'] for step in pipeline['steps']], ['queued', 'waiting'])
        pipeline_path = self.data_dir / 'pipelines' / f'{pipeline_id}.json'
        self.assertTrue(pipeline_path.is_file(), pipeline_path)
        on_disk = json.loads(pipeline_path.read_text(encoding='utf-8'))
        self.assertEqual(on_disk['title'], document['title'])
        self.assertEqual(len(on_disk['steps']), 2)
        pipeline_task_id = on_disk['steps'][0]['task_id']
        pipeline_task_path = self.data_dir / 'tasks' / 'pending' / f'{pipeline_task_id}.json'
        self.assertTrue(pipeline_task_path.is_file(), pipeline_task_path)
        public_steps = [{key: value for key, value in step.items() if key != 'baseline'} for step in on_disk['steps']]
        self.assertEqual(self.api('pipeline', id=pipeline_id)['steps'], public_steps)
        self.assertEqual(self.api('pipeline_resume', id=pipeline_id)['id'], pipeline_id)
        final = self.api('overview')
        self.assertEqual(final['counts']['by_tier']['low']['pending'], 1)
        self.assertEqual(final['counts']['by_tier']['mid']['canceled'], 1)
        self.assertEqual(final['pipelines'][0]['id'], pipeline_id)
        self.assertIn('steps', final['pipelines'][0])
        self.assertFalse((self.home / '.tb').exists())
        saved = load_config(self.data_dir / 'config.yaml')
        mid = saved['workers']['mid']
        self.assertEqual(mid['model'], '')
        self.assertEqual(mid['dsh_provider'], '')
        self.assertEqual(mid['dsh_profile'], 'tb-agent')
        self.assertEqual(mid['dsh_home'], str(self.dsh_home))
        self.assertEqual(mid['future_worker_field'], 'preserve-me')
        self.assertEqual(mid['api_key'], self.secret)
        self.assertEqual(saved['future_top_level'], {'preserve': [1, 2, 3]})
        self.assertFalse(saved['auto_start_workers'])
        deleted = self.api('pipeline_delete', id=pipeline_id)
        self.assertEqual(deleted, {'id': pipeline_id, 'deleted_tasks': 1})
        self.assertFalse(pipeline_path.exists())
        self.assertFalse(pipeline_task_path.exists())
        after_delete = self.api('overview')
        self.assertEqual(after_delete['pipelines'], [])
        self.assertEqual(after_delete['counts']['by_tier']['low']['pending'], 0)
        self.assertEqual(after_delete['counts']['by_tier']['mid']['canceled'], 1)

@unittest.skipUnless(NODE, 'Node.js is required for Host integration tests')
class TbCommandResolutionTests(unittest.TestCase):

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix='tb-plugin-command-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.empty_path = self.root / 'empty-path'
        self.empty_path.mkdir()
        self.path_bin = self.root / 'path-bin'
        self.path_bin.mkdir()
        package = self.root / 'project' / 'dsh-plugin'
        package.mkdir(parents=True)
        shutil.copy2(ROOT / 'dsh-plugin' / 'index.js', package / 'index.js')
        (package / 'package.json').write_text('{"type":"module"}\n', encoding='utf-8')
        self.module_url = (package / 'index.js').as_uri()
        self.project_command = self.root / 'project' / 'bin' / 'tb'
        self.write_shim(self.project_command, 'project-bin')
        self.path_command = self.path_bin / 'tb'
        self.write_shim(self.path_command, 'path-tb')
        self.override_command = self.root / 'override-tb'
        self.write_shim(self.override_command, 'tb-command')

    def write_shim(self, path: Path, marker: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!{sys.executable}\nimport json, sys\nrequest = json.load(sys.stdin)\nresponse = {{'ok': True, 'data': {{'marker': {marker!r}, 'argv': sys.argv[1:], 'action': request.get('action')}}}}\nsys.stdout.write(json.dumps(response) + '\\n')\n", encoding='utf-8')
        path.chmod(493)

    def environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env.pop('TB_COMMAND', None)
        env['HOME'] = str(self.home)
        env['TB_DATA_DIR'] = str(self.root / 'unused-data')
        env['PATH'] = str(self.empty_path)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        return env

    def invoke(self, env: dict[str, str]) -> dict:
        script = f"const {{ runTbApi }} = await import({json.dumps(self.module_url)});\nconst result = await runTbApi({{action: 'overview'}});\nif (result.status !== 200 || !result.body.ok) throw new Error(JSON.stringify(result));\nprocess.stdout.write(JSON.stringify(result.body.data));\n"
        process = subprocess.run([str(NODE), '--input-type=module', '--eval', script], cwd=self.root, env=env, text=True, capture_output=True, timeout=15, check=False)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, '')
        data = json.loads(process.stdout)
        self.assertEqual(data['argv'], ['api'])
        self.assertEqual(data['action'], 'overview')
        return data

    def test_run_tb_api_prefers_tb_command(self) -> None:
        env = self.environment()
        env['TB_COMMAND'] = str(self.override_command)
        self.assertEqual(self.invoke(env)['marker'], 'tb-command')

    def test_run_tb_api_uses_project_bin_without_path_tb(self) -> None:
        self.assertEqual(self.invoke(self.environment())['marker'], 'project-bin')

    def test_run_tb_api_falls_back_to_path_when_project_bin_not_executable(self) -> None:
        self.project_command.chmod(420)
        env = self.environment()
        env['PATH'] = str(self.path_bin)
        self.assertEqual(self.invoke(env)['marker'], 'path-tb')
if __name__ == '__main__':
    unittest.main()

# xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx