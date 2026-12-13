import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from tb import supplements
from tb.config import DEFAULT_CONFIG, save_config
from tb.pipeline import (
    load_pipeline,
    on_task_settled,
    pause_pipeline,
    resume_pipeline,
    submit_pipeline,
)
from tb.plan_revision import revise_pipeline
from tb.store import claim_next, find_task, finish_task


def step(step_id, needs=None):
    return {
        "id": step_id,
        "title": step_id,
        "prompt": f"只读任务；不要修改文件或外部状态。{step_id}",
        "queue": "low",
        "needs": needs or [],
        "mode": "read",
        "accept": {"type": "fields", "fields": ["summary"]},
        "scope": [],
        "deliverables": [],
    }


class PipelinePauseTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="tb-pause-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg["auto_start_workers"] = False
        save_config(cfg, self.data / "config.yaml")

    def submit(self):
        return submit_pipeline(
            {
                "title": "Pause and revise",
                "workspace": str(self.workspace),
                "steps": [step("a"), step("b", ["a"]), step("c", ["b"])],
            },
            self.data,
        )

    def test_pause_cancels_unclaimed_work_and_revision_stays_paused(self):
        pipeline = self.submit()
        first_task = pipeline["steps"][0]["task_id"]
        paused = pause_pipeline(pipeline["id"], self.data, note="补充 PR 证据")
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["pause"]["note"], "补充 PR 证据")
        self.assertEqual(paused["steps"][0]["status"], "waiting")
        self.assertIsNone(paused["steps"][0]["task_id"])
        self.assertEqual(find_task(first_task, self.data)["status"], "canceled")

        supplements.append(
            self.data / "supplements" / pipeline["id"],
            pipeline["id"],
            step_id=None,
            kind="note",
            content="只审确有 PR 的记录，并从 181 条缩小到 36 条。",
            status="answered",
            id="note-scope",
        )
        candidate = {
            "reason": "补充证据后收敛范围",
            "base_revision": 0,
            "steps": [
                {"id": "a"},
                {"id": "b", "title": "读取 PR 记录", "prompt": "只读任务；读取本步声明的 PR 记录。", "items": [f"record-{i}" for i in range(8)]},
                {"id": "c"},
            ],
        }
        revision = revise_pipeline(pipeline["id"], candidate, self.data, apply=True)
        self.assertTrue(revision["applied"])
        revised = load_pipeline(pipeline["id"], self.data)
        self.assertEqual(revised["status"], "paused")
        self.assertEqual(revised["revision"], 1)
        self.assertIn("（共 8 项）", revised["title"])
        self.assertEqual(len(revised["steps"][1]["items"]), 8)
        self.assertIn("（8 项）", revised["steps"][1]["title"])

        resumed = resume_pipeline(pipeline["id"], self.data)
        self.assertNotIn("pause", resumed)
        self.assertEqual(resumed["status"], "running")
        self.assertEqual(resumed["pause_history"][0]["note"], "补充 PR 证据")
        self.assertIsNotNone(resumed["steps"][0]["task_id"])
        self.assertNotEqual(resumed["steps"][0]["task_id"], first_task)

    def test_pause_waits_for_running_attempt_then_stops_downstream(self):
        pipeline = self.submit()
        claimed = claim_next("low", "test-worker", self.data)
        paused = pause_pipeline(pipeline["id"], self.data)
        self.assertEqual(paused["status"], "pausing")
        self.assertEqual(paused["steps"][0]["status"], "queued")

        finish_task(claimed["id"], '{"summary":"done"}', self.data, attempt_id=claimed["attempt_id"])
        on_task_settled(claimed["id"], self.data)
        settled = load_pipeline(pipeline["id"], self.data)
        self.assertEqual(settled["status"], "paused")
        self.assertEqual(settled["steps"][0]["status"], "done")
        self.assertEqual(settled["steps"][1]["status"], "waiting")
        self.assertIsNone(settled["steps"][1]["task_id"])

        resumed = resume_pipeline(pipeline["id"], self.data)
        self.assertEqual(resumed["status"], "running")
        self.assertEqual(resumed["steps"][1]["status"], "queued")
        self.assertIsNotNone(resumed["steps"][1]["task_id"])


if __name__ == "__main__":
    unittest.main()
