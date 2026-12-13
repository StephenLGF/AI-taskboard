from __future__ import annotations
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from tb.config import worker_config
from tb.dsh import apply_model_proxy, cancel_execution, execute_dsh, runtime_path
from tb.pipeline import check_accept, load_pipeline, on_task_settled, submit_pipeline
from tb.worker import _finish_execution, execute_task
from tb.store import TaskStateConflict, cancel_task, claim_next, enqueue_task, find_task, finish_task
FAKE_DSH = Path(__file__).with_name('fake_dsh.py')

class AgentRuntimeTests(unittest.TestCase):

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.data_dir = self.root / 'data'
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.environment = mock.patch.dict(os.environ, {'DSH_HOME': str(self.root / 'dsh-home'), 'FAKE_DSH_MODE': 'success'}, clear=False)
        self.environment.start()

    def tearDown(self) -> None:
        self.environment.stop()
        self.temporary.cleanup()

    def config(self) -> dict:
        return {'provider': 'dsh', 'model': 'deepseek-chat', 'dsh_command': shlex.join([sys.executable, str(FAKE_DSH)]), 'dsh_timeout_seconds': 5, 'api_key_env': 'TB_TEST_API_KEY'}

    def task(self, task_id: str='tb-test') -> dict:
        return {'id': task_id, 'attempt_id': 'attempt-test', 'title': 'Fix the fixture', 'prompt': 'Use tools and return done.', 'workspace': str(self.workspace)}

    def test_model_proxy_enables_node_proxy_and_bypasses_dsh_loopback(self) -> None:
        env = {'https_proxy': 'http://old:8080', 'NO_PROXY': '.gitee.work'}
        with mock.patch('tb.dsh.request.getproxies', return_value={'https': 'http://127.0.0.1:7897'}):
            apply_model_proxy(env, {'use_proxy': True})
        self.assertEqual(env['HTTPS_PROXY'], 'http://127.0.0.1:7897')
        self.assertEqual(env['https_proxy'], env['HTTPS_PROXY'])
        self.assertEqual(env['NODE_USE_ENV_PROXY'], '1')
        self.assertTrue({'.gitee.work', 'localhost', '127.0.0.1'} <= set(env['NO_PROXY'].split(',')))
        unchanged = {'HTTPS_PROXY': 'http://old:8080'}
        apply_model_proxy(unchanged, {'use_proxy': False})
        self.assertEqual(unchanged, {'HTTPS_PROXY': 'http://old:8080'})

    def test_dsh_budget_counts_passthrough_step_events(self) -> None:
        with mock.patch.dict(os.environ, {'FAKE_DSH_MODE': 'budget'}):
            task = self.task('tb-budget')
            task['max_tool_calls'] = 2
            with self.assertRaises(RuntimeError) as caught:
                execute_dsh(task, self.config(), self.data_dir)
        self.assertIn('超出工具调用预算: 3 > 2，已截停', str(caught.exception))

    def test_fresh_child_session_receives_bounded_parent_context(self) -> None:
        parent = enqueue_task(
            'mid', 'Update the export flow',
            'api_key=private-test-key\nKeep the sheet format. ' + 'detail ' * 110 + ' OMITTED_TAIL',
            self.data_dir, meta={'workspace': str(self.workspace)},
        )
        claimed = claim_next('mid', 'test', self.data_dir)
        self.assertEqual(claimed['id'], parent['id'])
        child = enqueue_task(
            'mid', 'Check export output', 'Verify the header row.',
            self.data_dir, meta={
                'workspace': str(self.workspace), 'parent_task_id': parent['id'],
                'parent_context': 'Read the fixture at tests/export.csv. ' + 'x' * 500,
            },
        )
        claimed = claim_next('mid', 'test', self.data_dir)
        self.assertEqual(claimed['id'], child['id'])
        result = execute_dsh(claimed, self.config(), self.data_dir)
        self.assertEqual(result.executor, 'dsh')
        sent = (self.workspace / 'prompt.txt').read_text(encoding='utf-8')
        self.assertIn('Verify the header row.', sent)
        self.assertIn('Parent goal: Update the export flow', sent)
        self.assertIn('Keep the sheet format.', sent)
        self.assertIn('Delegator summary: Read the fixture at tests/export.csv.', sent)
        self.assertNotIn('private-test-key', sent)
        self.assertNotIn('OMITTED_TAIL', sent)
        self.assertLessEqual(len(child['parent_context']), 1000)
        self.assertEqual(child['prompt'], 'Verify the header row.')

    def test_dsh_events_artifacts_and_independent_pipeline_acceptance(self) -> None:
        accept_argv = [sys.executable, '-c', "from pathlib import Path; import sys; assert Path('agent-output.txt').read_text() == 'changed'; assert sys.stdin.read() == 'done'"]
        document = {'title': 'DSH integration', 'workspace': str(self.workspace), 'steps': [{'id': 'fix', 'title': 'Fix fixture', 'prompt': 'Change the output file.', 'accept': {'type': 'command', 'argv': accept_argv, 'timeout_seconds': 2}}]}
        with mock.patch('tb.pipeline._autostart', lambda *_args: None):
            pipeline = submit_pipeline(document, self.data_dir)
        task = claim_next('mid', 'test-worker', self.data_dir)
        assert task is not None
        self.assertEqual(task['workspace'], str(self.workspace))
        self.assertTrue(task['attempt_id'])
        result = execute_task(task, self.config(), self.data_dir)
        finish_task(task['id'], result.text, self.data_dir, attempt_id=task['attempt_id'], execution=result.metadata())
        on_task_settled(task['id'], self.data_dir)
        self.assertEqual(result.text, 'done')
        self.assertEqual(result.session_id, 'session-test-123')
        self.assertEqual(result.tool_calls, 1)
        self.assertEqual((self.workspace / 'agent-output.txt').read_text(), 'changed')
        sent_prompt = (self.workspace / 'prompt.txt').read_text(encoding='utf-8')
        self.assertIn('Do not request or reconstruct prior chat history', sent_prompt)
        self.assertIn('single, independently acceptable deliverable', sent_prompt)
        self.assertIn('Change the output file.', sent_prompt)
        self.assertEqual(load_pipeline(pipeline['id'], self.data_dir)['status'], 'done')
        stored = find_task(task['id'], self.data_dir)
        assert stored is not None
        self.assertEqual(stored['execution']['executor'], 'dsh')
        events = Path(stored['execution']['events_path']).read_text().splitlines()
        self.assertTrue(any((json.loads(line)['type'] == 'tool_call' for line in events)))
        runtime = json.loads(runtime_path(task['id'], self.data_dir).read_text())
        self.assertEqual(runtime['status'], 'finished')
        self.assertIsNone(runtime['pid'])

    def test_passing_high_tier_review_finishes_step_and_queues_downstream(self) -> None:
        from tb.pipeline import find_step
        from tb.review import request_step_review
        document = {'title': 'Review flow', 'workspace': str(self.workspace), 'steps': [{'id': 'verify', 'title': 'Verify', 'queue': 'mid', 'prompt': 'Return a result.', 'accept': {'type': 'contains', 'values': ['required phrase']}}, {'id': 'after', 'title': 'After', 'queue': 'low', 'needs': ['verify'], 'prompt': 'continue'}]}
        with mock.patch('tb.pipeline._autostart', lambda *_args: None):
            pipeline = submit_pipeline(document, self.data_dir)
        step_task = claim_next('mid', 'test-worker', self.data_dir)
        assert step_task is not None
        result = execute_task(step_task, self.config(), self.data_dir)
        finish_task(step_task['id'], result.text, self.data_dir, attempt_id=step_task['attempt_id'], execution=result.metadata())
        on_task_settled(step_task['id'], self.data_dir)
        rejected = find_step(load_pipeline(pipeline['id'], self.data_dir), 'verify')
        self.assertEqual(rejected['status'], 'rejected')
        with mock.patch('tb.worker.maybe_autostart', lambda *_args: None):
            reviewed = request_step_review(pipeline['id'], 'verify', self.data_dir)
        review = find_step(reviewed, 'verify')['reviews'][0]
        self.assertEqual(review['tier'], 'high')
        self.assertEqual(review['status'], 'pending')
        review_task = claim_next('high', 'review-worker', self.data_dir)
        assert review_task is not None
        self.assertEqual(review_task['id'], review['task_id'])
        os.environ['FAKE_DSH_MODE'] = 'review'
        verdict = execute_task(review_task, self.config(), self.data_dir)
        settled = _finish_execution(review_task, verdict, self.data_dir)
        self.assertEqual(settled, 'done')
        on_task_settled(review_task['id'], self.data_dir, autostart=False)
        step = find_step(load_pipeline(pipeline['id'], self.data_dir), 'verify')
        self.assertEqual(step['status'], 'done')
        self.assertIsNone(step['error'])
        self.assertEqual(step['review_adoption']['original_error'], '结果缺少: required phrase')
        review = step['reviews'][0]
        self.assertEqual(review['status'], 'done')
        self.assertEqual(review['conclusion'], 'pass')
        self.assertEqual(review['evidence'], ['agent-output.txt:1 changed', 'prompt.txt 记录了复核要求'])
        self.assertIsInstance(review['duration_seconds'], float)
        review_prompt = (self.workspace / 'prompt.txt').read_text(encoding='utf-8')
        self.assertIn('"结论"', review_prompt)
        self.assertNotIn('single, independently acceptable deliverable', review_prompt)
        downstream = find_step(load_pipeline(pipeline['id'], self.data_dir), 'after')
        self.assertEqual(downstream['status'], 'queued')
        self.assertIsNotNone(downstream['task_id'])

    def test_cancel_terminates_dsh_process(self) -> None:
        os.environ['FAKE_DSH_MODE'] = 'sleep'
        errors: list[BaseException] = []

        def run() -> None:
            try:
                execute_dsh(self.task('tb-cancel'), self.config(), self.data_dir)
            except BaseException as exc:
                errors.append(exc)
        thread = threading.Thread(target=run)
        thread.start()
        path = runtime_path('tb-cancel', self.data_dir)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if path.exists() and json.loads(path.read_text()).get('pid'):
                break
            time.sleep(0.02)
        self.assertTrue(cancel_execution('tb-cancel', self.data_dir, grace_seconds=0.1))
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(errors)
        self.assertIn('DSH 退出码', str(errors[0]))
        self.assertEqual(json.loads(path.read_text())['status'], 'finished')

    def test_claude_success_with_failing_standalone_acceptance_is_rejected(self) -> None:
        cli = self.root / 'fake claude'
        cli.write_text(f"#!{sys.executable}\nimport json, sys\nassert sys.argv[sys.argv.index('--model') + 1] == 'sonnet'\nassert sys.argv[sys.argv.index('--effort') + 1] == 'medium'\nassert 'Fix the fixture' in sys.stdin.read()\nprint(json.dumps({{'type': 'result', 'subtype': 'success', 'result': 'done', 'session_id': 'claude-test'}}))\n")
        cli.chmod(448)
        config = {'workers': {'mid': self.config()}, 'claude_cli': {'mid': {'claude_command': str(cli), 'reasoning_effort': 'medium'}}}
        self.assertEqual(worker_config(config, 'mid')['model'], 'deepseek-chat')
        enqueue_task('mid', 'Fix the fixture', 'Edit one file.', self.data_dir, meta={'workspace': str(self.workspace), 'executor': 'claude_cli', 'accept': {'type': 'command', 'argv': [sys.executable, '-c', 'raise SystemExit(9)']}})
        task = claim_next(None, 'shared-worker', self.data_dir)
        assert task is not None
        result = execute_task(task, worker_config(config, task['tier'], task['executor']), self.data_dir)
        self.assertEqual(_finish_execution(task, result, self.data_dir), 'failed')
        stored = find_task(task['id'], self.data_dir)
        assert stored is not None
        self.assertEqual(stored['result'], 'done')
        self.assertEqual(stored['acceptance']['status'], 'rejected')
        self.assertIn('退出码 9', stored['error'])
        self.assertEqual(stored['execution']['executor'], 'claude_cli')
        self.assertEqual(stored['execution']['session_id'], 'claude-test')

    def test_stored_legacy_agy_task_resumes_with_dsh(self) -> None:
        from tb.worker import resolve_task_config

        task = enqueue_task(
            'mid', 'Stored before executor removal', 'Resume without crashing.',
            self.data_dir, meta={'workspace': str(self.workspace), 'executor': 'agy_cli'},
        )
        claimed = claim_next(None, 'test-worker', self.data_dir)
        assert claimed is not None
        self.assertEqual(claimed['id'], task['id'])
        resolved = resolve_task_config(claimed, {'workers': {'mid': self.config()}})
        self.assertEqual(resolved['executor'], 'dsh')

    def test_late_finish_cannot_resurrect_canceled_task(self) -> None:
        task = enqueue_task('mid', 'cancel', 'prompt', self.data_dir)
        claimed = claim_next('mid', 'test-worker', self.data_dir)
        assert claimed is not None
        cancel_task(task['id'], self.data_dir)
        with self.assertRaises(TaskStateConflict):
            finish_task(task['id'], 'late', self.data_dir, attempt_id=claimed['attempt_id'])
        self.assertEqual(find_task(task['id'], self.data_dir)['status'], 'canceled')

    def test_stale_attempt_cannot_finish_new_attempt(self) -> None:
        task = enqueue_task('mid', 'attempt', 'prompt', self.data_dir)
        claimed = claim_next('mid', 'test-worker', self.data_dir)
        assert claimed is not None
        with self.assertRaises(TaskStateConflict):
            finish_task(task['id'], 'stale', self.data_dir, attempt_id='wrong-attempt')
        self.assertEqual(find_task(task['id'], self.data_dir)['status'], 'running')

    def test_command_acceptance_uses_workspace_and_has_timeout(self) -> None:
        command = [sys.executable, '-c', "from pathlib import Path; assert Path.cwd().name == 'workspace'"]
        self.assertIsNone(check_accept({'type': 'command', 'argv': command}, 'ok', default_cwd=self.workspace))
        error = check_accept({'type': 'command', 'argv': [sys.executable, '-c', 'import time; time.sleep(2)'], 'timeout_seconds': 0.05}, 'ok', default_cwd=self.workspace)
        self.assertIn('超过', error or '')

    def test_dsh_execution_timeout(self) -> None:
        os.environ['FAKE_DSH_MODE'] = 'sleep'
        config = self.config()
        config['dsh_timeout_seconds'] = 0.1
        with self.assertRaisesRegex(TimeoutError, '超过'):
            execute_dsh(self.task('tb-timeout'), config, self.data_dir)
        runtime = json.loads(runtime_path('tb-timeout', self.data_dir).read_text())
        self.assertEqual(runtime['status'], 'finished')
        self.assertIsNone(runtime['pid'])

    def test_dsh_timeout_with_continuous_non_json_output(self) -> None:
        os.environ['FAKE_DSH_MODE'] = 'noise'
        config = self.config()
        config['dsh_timeout_seconds'] = 0.1
        with self.assertRaisesRegex(TimeoutError, '超过'):
            execute_dsh(self.task('tb-noise-timeout'), config, self.data_dir)
        runtime = json.loads(runtime_path('tb-noise-timeout', self.data_dir).read_text())
        self.assertEqual(runtime['status'], 'finished')
        self.assertIsNone(runtime['pid'])

    def test_dsh_final_event_is_not_replaced_by_timeout(self) -> None:
        os.environ['FAKE_DSH_MODE'] = 'final-hang'
        config = self.config()
        config['dsh_timeout_seconds'] = 0.1
        result = execute_dsh(self.task('tb-final-before-timeout'), config, self.data_dir)
        self.assertEqual(result.text, 'done')
        runtime = json.loads(runtime_path('tb-final-before-timeout', self.data_dir).read_text())
        self.assertEqual(runtime['status'], 'finished')
        self.assertIsNone(runtime['pid'])

    def test_accept_retry_shares_the_original_dsh_timeout_budget(self) -> None:
        from tb.dsh import ExecutionResult
        from tb.worker import _execute_with_accept_retry

        task = self.task('tb-shared-timeout')
        task.update(status='running', timeout_seconds=10)
        clock = [0.0]
        calls: list[float] = []

        def fake_execute(attempt, _cfg, _data_dir):
            calls.append(attempt['timeout_seconds'])
            if len(calls) == 1:
                clock[0] = 4.0
                return ExecutionResult(text='first', executor='dsh')
            return ExecutionResult(text='second', executor='dsh')

        with (
            mock.patch('tb.worker.time.monotonic', side_effect=lambda: clock[0]),
            mock.patch('tb.worker.execute_task', side_effect=fake_execute),
            mock.patch('tb.worker.find_task', return_value=task),
            mock.patch('tb.worker._accept_retry_limit', return_value=1),
            mock.patch('tb.worker._preview_acceptance_error', side_effect=['rejected', None]),
        ):
            result, error, retries = _execute_with_accept_retry(task, self.config(), self.data_dir)

        self.assertEqual(calls, [10, 6])
        self.assertEqual(result.text, 'second')
        self.assertIsNone(error)
        self.assertEqual(retries, 1)

    def test_dsh_execution_unlimited_timeout(self) -> None:
        config = self.config()
        config['dsh_timeout_seconds'] = 0
        result = execute_dsh(self.task('tb-no-limit-zero'), config, self.data_dir)
        self.assertEqual(result.text, 'done')
        config.pop('dsh_timeout_seconds', None)
        result = execute_dsh(self.task('tb-no-limit-default'), config, self.data_dir)
        self.assertEqual(result.text, 'done')
        config['dsh_timeout_seconds'] = -1
        with self.assertRaisesRegex(ValueError, '不能小于 0'):
            execute_dsh(self.task('tb-negative-timeout'), config, self.data_dir)

    def test_dsh_requires_final_event(self) -> None:
        os.environ['FAKE_DSH_MODE'] = 'no-final'
        with self.assertRaisesRegex(RuntimeError, 'final'):
            execute_dsh(self.task('tb-no-final'), self.config(), self.data_dir)

    def test_subscription_limit_retries_the_next_tier_once(self) -> None:
        from copy import deepcopy
        from tb.config import DEFAULT_CONFIG, save_config
        from tb.dsh import ExecutionResult
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg['auto_start_workers'] = False
        cfg['workers']['high'].update(provider='dsh', model='gpt-6.2-sol', dsh_provider='chatgpt-siwc')
        cfg['workers']['mid'].update(provider='dsh', model='kimi-k3.1-pro', dsh_provider='wanxiang')
        save_config(cfg, self.data_dir / 'config.yaml')
        calls: list[str] = []

        def fake(_task, wcfg, _data_dir):
            calls.append(wcfg['dsh_provider'])
            if wcfg['dsh_provider'] == 'chatgpt-siwc':
                raise RuntimeError('DSH 退出码 1: Subscription Sharing usage limit')
            return ExecutionResult(text='planned', executor='dsh')
        task = {'id': 'tb-quota', 'tier': 'high', 'title': '规划', 'prompt': 'plan'}
        with mock.patch('tb.worker.execute_dsh', fake):
            result = execute_task(task, cfg['workers']['high'], self.data_dir)
        self.assertEqual(calls, ['chatgpt-siwc', 'wanxiang'])
        self.assertEqual(result.text, 'planned')
        self.assertEqual(result.fallback_from, 'chatgpt-siwc/gpt-6.2-sol')
        self.assertEqual(result.fallback_to, 'wanxiang/kimi-k3.1-pro')
        calls.clear()

        def fail(_task, wcfg, _data_dir):
            calls.append(wcfg['dsh_provider'])
            raise RuntimeError('DSH 退出码 1: workspace missing')
        with mock.patch('tb.worker.execute_dsh', fail):
            with self.assertRaisesRegex(RuntimeError, 'workspace missing'):
                execute_task(task, cfg['workers']['high'], self.data_dir)
        self.assertEqual(calls, ['chatgpt-siwc'])
if __name__ == '__main__':
    unittest.main()

# xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
