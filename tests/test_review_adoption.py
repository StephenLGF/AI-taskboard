from __future__ import annotations
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from tb.pipeline import apply_step_review, find_step, load_pipeline, on_task_settled, reconcile_state, submit_pipeline
from tb.review import request_step_review
from tb.store import TaskStateConflict, claim_next, find_task, finish_task, iter_tasks

class ReviewAdoptionTests(unittest.TestCase):
    """Exercise adoption against real queue files, without starting workers."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / 'tb-data'
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.autostart = mock.patch('tb.pipeline._autostart', lambda *_args: None)
        self.autostart.start()
        self.addCleanup(self.autostart.stop)

    def rejected_pipeline(self) -> dict:
        pipeline = submit_pipeline({'title': 'review adoption', 'workspace': str(self.workspace), 'steps': [{'id': 'verify', 'title': 'Verify', 'prompt': 'Return the required phrase.', 'accept': {'type': 'contains', 'values': ['required phrase']}}, {'id': 'after', 'title': 'After', 'prompt': 'Continue after verification.', 'needs': ['verify']}]}, self.data_dir)
        task = claim_next('mid', 'step-worker', self.data_dir)
        assert task is not None
        finish_task(task['id'], 'not the expected answer', self.data_dir, attempt_id=task['attempt_id'])
        on_task_settled(task['id'], self.data_dir)
        saved = load_pipeline(pipeline['id'], self.data_dir)
        step = find_step(saved, 'verify')
        assert step is not None
        self.assertEqual(step['status'], 'rejected')
        self.assertEqual(step['error'], '结果缺少: required phrase')
        return saved

    def complete_review(self, pipeline_id: str, conclusion: str='pass') -> dict:
        with mock.patch('tb.worker.maybe_autostart', lambda *_args: None):
            reviewed = request_step_review(pipeline_id, 'verify', self.data_dir)
        step = find_step(reviewed, 'verify')
        assert step is not None
        entry = step['reviews'][-1]
        task = claim_next('high', 'review-worker', self.data_dir)
        assert task is not None
        self.assertEqual(task['id'], entry['task_id'])
        finish_task(task['id'], json.dumps({'结论': conclusion, '摘要': '复核结论', '证据': ['result:1 verified']}, ensure_ascii=False), self.data_dir, attempt_id=task['attempt_id'])
        on_task_settled(task['id'], self.data_dir)
        saved = find_step(load_pipeline(pipeline_id, self.data_dir), 'verify')
        assert saved is not None
        self.assertEqual(saved['reviews'][-1]['status'], 'done')
        self.assertEqual(saved['reviews'][-1]['conclusion'], conclusion)
        return saved['reviews'][-1]

    def test_adopt_latest_matching_pass_preserves_error_and_queues_downstream_once(self) -> None:
        pipeline = self.rejected_pipeline()
        original = find_step(pipeline, 'verify')
        assert original is not None
        original_task_id = original['task_id']
        original_attempt_id = find_task(original_task_id, self.data_dir)['attempt_id']
        first = self.complete_review(pipeline['id'], 'fail')
        latest = self.complete_review(pipeline['id'], 'pass')
        self.assertEqual(latest['reviewed_task_id'], original_task_id)
        self.assertEqual(latest['reviewed_attempt_id'], original_attempt_id)
        adopted = load_pipeline(pipeline['id'], self.data_dir)
        step = find_step(adopted, 'verify')
        downstream = find_step(adopted, 'after')
        assert step is not None and downstream is not None
        self.assertEqual(step['status'], 'done')
        self.assertIsNone(step['error'])
        self.assertEqual(step['task_id'], original_task_id)
        self.assertEqual({key: value for (key, value) in step['review_adoption'].items() if key != 'adopted_at'}, {'review_task_id': latest['task_id'], 'task_id': original_task_id, 'attempt_id': original_attempt_id, 'original_error': '结果缺少: required phrase'})
        self.assertEqual(downstream['status'], 'queued')
        downstream_task_id = downstream['task_id']
        self.assertIsNotNone(downstream_task_id)
        downstream_task = find_task(downstream_task_id, self.data_dir)
        assert downstream_task is not None
        self.assertEqual(downstream_task['status'], 'pending')
        self.assertEqual(downstream_task['step_id'], 'after')
        self.assertEqual(len(list(iter_tasks(self.data_dir, status='pending'))), 1)
        before = (self.data_dir / 'pipelines' / f"{pipeline['id']}.json").read_bytes()
        apply_step_review(pipeline['id'], 'verify', latest['task_id'], data_dir=self.data_dir)
        self.assertEqual((self.data_dir / 'pipelines' / f"{pipeline['id']}.json").read_bytes(), before)
        repeated = load_pipeline(pipeline['id'], self.data_dir)
        self.assertEqual(find_step(repeated, 'after')['task_id'], downstream_task_id)
        self.assertEqual(len(list(iter_tasks(self.data_dir, status='pending'))), 1)
        self.assertEqual(len(find_step(repeated, 'verify')['reviews']), 2)
        self.assertEqual(first['conclusion'], 'fail')

    def test_wrong_ids_and_stale_attempt_cannot_change_pipeline(self) -> None:
        pipeline = self.rejected_pipeline()
        with mock.patch('tb.pipeline._apply_step_review_locked', return_value=False):
            review = self.complete_review(pipeline['id'])
        original = find_step(pipeline, 'verify')
        assert original is not None
        original_task_id = original['task_id']
        path = self.data_dir / 'pipelines' / f"{pipeline['id']}.json"
        before = path.read_bytes()
        pending_before = [task['id'] for task in iter_tasks(self.data_dir, status='pending')]

        def assert_unchanged() -> None:
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual([task['id'] for task in iter_tasks(self.data_dir, status='pending')], pending_before)
            saved = load_pipeline(pipeline['id'], self.data_dir)
            step = find_step(saved, 'verify')
            downstream = find_step(saved, 'after')
            assert step is not None and downstream is not None
            self.assertEqual(step['status'], 'rejected')
            self.assertEqual(step['error'], '结果缺少: required phrase')
            self.assertNotIn('review_adoption', step)
            self.assertEqual(downstream['status'], 'waiting')
            self.assertIsNone(downstream['task_id'])
        with self.assertRaises(FileNotFoundError):
            apply_step_review('missing-pipeline', 'verify', review['task_id'], data_dir=self.data_dir)
        assert_unchanged()
        with self.assertRaises(FileNotFoundError):
            apply_step_review(pipeline['id'], 'missing-step', review['task_id'], data_dir=self.data_dir)
        assert_unchanged()
        with self.assertRaises(TaskStateConflict):
            apply_step_review(pipeline['id'], 'verify', 'tb-not-a-review', data_dir=self.data_dir)
        assert_unchanged()
        with self.assertRaises(TaskStateConflict):
            apply_step_review(pipeline['id'], 'verify', original_task_id, data_dir=self.data_dir)
        assert_unchanged()
        stored = find_task(review['task_id'], self.data_dir)
        assert stored is not None
        tampered = dict(stored)
        tampered['review_of'] = dict(stored['review_of'], attempt_id='stale-attempt')
        Path(stored['_path']).write_text(json.dumps(tampered, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        with self.assertRaises((TaskStateConflict, ValueError)):
            apply_step_review(pipeline['id'], 'verify', review['task_id'], data_dir=self.data_dir)
        assert_unchanged()

    def test_reconcile_applies_a_pass_saved_by_an_older_worker(self) -> None:
        pipeline = self.rejected_pipeline()
        with mock.patch('tb.pipeline._apply_step_review_locked', return_value=False):
            review = self.complete_review(pipeline['id'])
        self.assertEqual(find_step(load_pipeline(pipeline['id'], self.data_dir), 'verify')['status'], 'rejected')
        reconcile_state(self.data_dir, autostart=False)
        adopted = load_pipeline(pipeline['id'], self.data_dir)
        self.assertEqual(find_step(adopted, 'verify')['review_adoption']['review_task_id'], review['task_id'])
        downstream = find_step(adopted, 'after')
        self.assertEqual(downstream['status'], 'queued')
        reconcile_state(self.data_dir, autostart=False)
        self.assertEqual(find_step(load_pipeline(pipeline['id'], self.data_dir), 'after')['task_id'], downstream['task_id'])
if __name__ == '__main__':
    unittest.main()

# xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx