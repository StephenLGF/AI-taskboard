from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

from tb.config import DEFAULT_CONFIG, load_config, save_config, worker_config
from tb.dsh import _model_patch, discover_models
from tb.setup import _configure_one, run_setup
from tb.worker import execute_task


TIERS = ("high", "mid", "low")


class SetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cfg = deepcopy(DEFAULT_CONFIG)
        self.cfg['workers']['mid'].update(
            provider='dsh', dsh_profile='tb-agent', dsh_provider='moark',
            dsh_home=str(self.root / 'existing-home'), dsh_timeout_seconds=1800,
        )
        self.config_path = self.root / 'config.yaml'
        save_config(self.cfg, self.config_path)
        self.cfg = load_config(self.config_path)

    def route(self, tier: str) -> dict:
        return load_config(self.config_path)['workers'][tier]

    def test_default_config_has_three_model_tiers_not_queue_workers(self):
        self.assertEqual(set(DEFAULT_CONFIG['workers']), set(TIERS))
        for tier in TIERS:
            route = worker_config(self.cfg, tier)
            self.assertEqual(route['tier'], tier)
            self.assertNotIn('queue', route)
            self.assertNotIn('worker', route)

    @mock.patch('tb.setup.confirm', return_value=True)
    @mock.patch('tb.setup.choose', return_value='default')
    @mock.patch('tb.setup.ask', side_effect=lambda _title, default: default)
    def test_keep_existing_profile_and_follow_default(self, ask, _choose, _confirm):
        self.assertTrue(_configure_one('mid', self.cfg, self.root))
        setup_worker = self.route('mid')
        self.assertEqual(setup_worker['dsh_profile'], 'tb-agent')
        self.assertEqual(setup_worker['dsh_home'], str(self.root / 'existing-home'))
        self.assertEqual(setup_worker['dsh_timeout_seconds'], 1800)
        self.assertEqual(setup_worker['provider'], 'dsh')
        self.assertEqual(setup_worker['model'], '')
        self.assertNotIn('queue', setup_worker)
        self.assertIsNone(_model_patch(self.root, setup_worker))
        self.assertEqual(ask.call_count, 2)  # no base URL or key prompt

    @mock.patch('tb.setup.confirm', return_value=True)
    @mock.patch('tb.setup.choose', return_value='default')
    @mock.patch('tb.setup.ask', side_effect=lambda _title, default: default)
    def test_consecutive_saves_configure_all_three_tiers_without_derived_fields(self, _ask, _choose, _confirm):
        for tier in TIERS:
            self.assertTrue(_configure_one(tier, self.cfg, self.root))
        saved = load_config(self.config_path)
        self.assertEqual(self.cfg['config_revision'], saved['config_revision'])
        self.assertEqual(set(saved['workers']), set(TIERS))
        for tier in TIERS:
            raw = saved['workers'][tier]
            self.assertEqual(raw['provider'], 'dsh')
            self.assertNotIn('queue', raw)
            self.assertNotIn('priority', raw)
            self.assertNotIn('profile', raw)
            self.assertNotIn('resources', raw)
            self.assertNotIn('retry', raw)
            self.assertEqual(worker_config(saved, tier)['tier'], tier)

    @mock.patch('tb.setup.confirm', return_value=True)
    @mock.patch('tb.setup.discover_models', return_value={'chatgpt-siwc': ['gpt-6.2-sol']})
    @mock.patch('tb.setup.choose', side_effect=['discover', 'chatgpt-siwc', 'gpt-6.2-sol'])
    @mock.patch('tb.setup.ask', side_effect=lambda _title, default: default)
    def test_subscription_model_override(self, _ask, _choose, discover, _confirm):
        self.assertTrue(_configure_one('mid', self.cfg, self.root))
        self.assertEqual(discover.call_args.args[0]['dsh_profile'], 'tb-agent')
        worker = self.route('mid')
        patch = _model_patch(self.root, worker)
        self.assertEqual(json.loads(patch.read_text())[0]['config'], {
            'provider': 'chatgpt-siwc', 'model': 'gpt-6.2-sol',
        })
        self.assertFalse(worker['api_key_env'])

    @mock.patch('tb.setup.confirm', return_value=True)
    @mock.patch('tb.setup.discover_models', return_value={})
    @mock.patch('tb.setup.choose', return_value='discover')
    @mock.patch('tb.setup.ask')
    def test_manual_fallback_when_catalog_unavailable(self, ask, _choose, _discover, _confirm):
        ask.side_effect = [str(self.root), 'tb-agent', 'chatgpt-siwc', 'gpt-6.2-sol']
        self.assertTrue(_configure_one('mid', self.cfg, self.root))
        worker = self.route('mid')
        self.assertEqual((worker['dsh_provider'], worker['model']), ('chatgpt-siwc', 'gpt-6.2-sol'))

    @mock.patch('tb.setup.confirm', return_value=False)
    @mock.patch('tb.setup.choose', return_value='default')
    @mock.patch('tb.setup.ask', side_effect=lambda _title, default: default)
    def test_decline_does_not_persist_or_mutate_legacy_route(self, _ask, _choose, _confirm):
        self.cfg['workers']['mid'].update(provider='openai_compatible', model='legacy', base_url='https://example.test/v1')
        save_config(self.cfg, self.config_path)
        self.cfg = load_config(self.config_path)
        old_cfg = deepcopy(self.cfg)
        old_file = self.config_path.read_text()
        self.assertFalse(_configure_one('mid', self.cfg, self.root))
        self.assertEqual(self.cfg, old_cfg)
        self.assertEqual(self.config_path.read_text(), old_file)

    @mock.patch('tb.setup.confirm', return_value=True)
    @mock.patch('tb.setup.choose', return_value='default')
    @mock.patch('tb.setup.ask', side_effect=lambda _title, default: default)
    def test_setup_configures_all_three_model_tiers_on_fresh_data(self, _ask, _choose, _confirm):
        self.assertEqual(run_setup(self.root / 'fresh-data'), 0)
        saved = load_config(self.root / 'fresh-data' / 'config.yaml')
        self.assertEqual(set(saved['workers']), set(TIERS))
        for tier in TIERS:
            route = saved['workers'][tier]
            self.assertEqual(route['provider'], 'dsh')
            self.assertEqual(route['model'], '')
            self.assertEqual(route['dsh_provider'], '')
            self.assertNotIn('queue', route)
            self.assertNotIn('priority', route)

    @mock.patch('tb.dsh.subprocess.run')
    def test_catalog_disables_headless_inference_and_parses_registered_ids(self, run):
        def simulate(argv, **options):
            self.assertEqual(argv[:-1], ['fake-dsh', '--profile', 'tb-agent', '--patch'])
            self.assertEqual(options['env']['DSH_HOME'], str(self.root / 'existing-home'))
            self.assertEqual(options['stdin'], subprocess.DEVNULL)
            patch = json.loads(Path(argv[-1]).read_text())
            self.assertIn({'id': 'headless-runner', 'disabled': True}, patch)
            self.assertTrue(Path(patch[-1]['insert'][0]['name']).is_file())
            return subprocess.CompletedProcess(argv, 0, 'log\nTB_DSH_CATALOG {"chatgpt-siwc":["gpt-6.2-sol","gpt-6.2-sol"],"empty":[]}\n', '')

        run.side_effect = simulate
        worker = dict(self.cfg['workers']['mid'], dsh_command='fake-dsh')
        self.assertEqual(discover_models(worker, self.root), {'chatgpt-siwc': ['gpt-6.2-sol']})
        run.side_effect = subprocess.TimeoutExpired(['fake-dsh'], 15)
        self.assertEqual(discover_models(worker, self.root), {})

    @mock.patch('tb.worker.resolve_api_key', return_value='mock-key')
    @mock.patch('tb.worker.urllib.request.urlopen')
    def test_legacy_openai_executor_still_uses_task_tier(self, urlopen, _key):
        urlopen.return_value.__enter__.return_value.read.return_value = b'{"choices":[{"message":{"content":"legacy works"}}]}'
        worker = dict(provider='openai_compatible', model='legacy', base_url='https://example.test/v1')
        result = execute_task(dict(tier='low', title='Legacy test', prompt='Example'), worker, self.root)
        self.assertEqual(result.text, 'legacy works')
        self.assertEqual(urlopen.call_args.args[0].full_url, 'https://example.test/v1/chat/completions')


if __name__ == '__main__':
    unittest.main()
