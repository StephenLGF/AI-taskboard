from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from tb.config import DEFAULT_CONFIG, save_config
from tb.store import write_task_file


ROOT = Path(__file__).resolve().parents[1]


class PlanProgressTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-plan-progress-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.data_dir = self.root / "data"
        config = deepcopy(DEFAULT_CONFIG)
        config["auto_start_workers"] = False
        save_config(config, self.data_dir / "config.yaml")

    def environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        env["TB_DATA_DIR"] = str(self.data_dir)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        old_pythonpath = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(ROOT) + (os.pathsep + old_pythonpath if old_pythonpath else "")
        return env

    def overview(self) -> dict:
        process = subprocess.run(
            [sys.executable, "-m", "tb", "api"],
            cwd=ROOT,
            env=self.environment(),
            input='{"action":"overview"}',
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        response = json.loads(process.stdout)
        self.assertTrue(response["ok"], response)
        return response["data"]

    def _write_task(self, task: dict, status: str | None = None) -> None:
        status = status or task["status"]
        write_task_file(self.data_dir / "tasks" / status / f"{task['id']}.json", task)

    def _plan_task(
        self,
        *,
        task_id: str,
        plan_status: str,
        task_status: str = "done",
        pipeline_id: str | None = None,
        created_at: str = "2026-01-01T00:00:00+00:00",
        updated_at: str = "2026-01-01T00:01:00+00:00",
    ) -> None:
        self._write_task(
            {
                "id": task_id,
                "tier": "high",
                "title": "规划：临时目标",
                "prompt": "plan",
                "status": task_status,
                "created_at": created_at,
                "updated_at": updated_at,
                "worker": None,
                "started_at": None,
                "finished_at": None,
                "result": None,
                "error": None,
                "attempt_id": None,
                "plan": {
                    "status": plan_status,
                    "goal": "临时目标",
                    "workspace": str(self.root),
                    "workspaces": [str(self.root)],
                    "pipeline_id": pipeline_id,
                    "error": None,
                    "title": None,
                },
            }
        )

    def _step_task(self, task_id: str, finished_at: str) -> None:
        self._write_task(
            {
                "id": task_id,
                "tier": "mid",
                "title": "step",
                "prompt": "step",
                "status": "done",
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": finished_at,
                "worker": "test",
                "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": finished_at,
                "result": "ok",
                "error": None,
                "attempt_id": "a1",
            }
        )

    def _pipeline(
        self,
        *,
        pipeline_id: str,
        status: str,
        steps: list[dict],
        gate: dict | None = None,
        updated_at: str = "2026-01-01T00:02:00+00:00",
    ) -> None:
        write_task_file(
            self.data_dir / "pipelines" / f"{pipeline_id}.json",
            {
                "id": pipeline_id,
                "title": "临时流水线",
                "workspace": str(self.root),
                "workspaces": [str(self.root)],
                "accept": None,
                "gate": gate,
                "error": None,
                "status": status,
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": updated_at,
                "steps": steps,
            },
        )

    @staticmethod
    def _step(step_id: str, status: str, *, task_id=None, error=None, reviews=None) -> dict:
        return {
            "id": step_id,
            "title": step_id,
            "status": status,
            "task_id": task_id,
            "error": error,
            "reviews": reviews or [],
            "accept": {"type": "text"},
        }

    def _plan(self, data: dict, task_id: str) -> dict:
        plans = {item["task_id"]: item for item in data["plans"]}
        self.assertIn(task_id, plans)
        return plans[task_id]

    def test_plan_without_pipeline_uses_plan_status(self) -> None:
        self._plan_task(task_id="tb-plan-none", plan_status="failed")

        progress = self._plan(self.overview(), "tb-plan-none")["progress"]

        self.assertEqual(progress["state"], "failed")
        self.assertEqual(progress["done"], 0)
        self.assertEqual(progress["total"], 0)
        self.assertEqual(progress["attention"], [])
        self.assertFalse(progress["retryable"])
        self.assertIsNone(progress["review_step"])
        self.assertEqual(progress["started_at"], "2026-01-01T00:00:00+00:00")
        self.assertIsNone(progress["finished_at"])
        self.assertEqual(progress["updated_at"], "2026-01-01T00:01:00+00:00")

    def test_canceled_plan_without_pipeline_reports_canceled(self) -> None:
        self._plan_task(
            task_id="tb-plan-cancel", plan_status="dispatching", task_status="canceled"
        )

        progress = self._plan(self.overview(), "tb-plan-cancel")["progress"]

        self.assertEqual(progress["state"], "canceled")

    def test_running_pipeline_progress(self) -> None:
        self._plan_task(task_id="tb-plan-run", plan_status="dispatched", pipeline_id="pl-run")
        self._pipeline(
            pipeline_id="pl-run",
            status="running",
            updated_at="2026-01-01T00:05:00+00:00",
            steps=[
                self._step("done-step", "done"),
                self._step("running-step", "running"),
                self._step("waiting-step", "waiting"),
            ],
        )

        progress = self._plan(self.overview(), "tb-plan-run")["progress"]

        self.assertEqual(progress["state"], "running")
        self.assertEqual(progress["done"], 1)
        self.assertEqual(progress["total"], 3)
        self.assertEqual(progress["attention"], [])
        self.assertFalse(progress["retryable"])
        self.assertIsNone(progress["review_step"])
        self.assertIsNone(progress["finished_at"])
        self.assertEqual(progress["updated_at"], "2026-01-01T00:05:00+00:00")

    def test_rejected_step_is_retryable_and_reviewable(self) -> None:
        self._plan_task(task_id="tb-plan-reject", plan_status="dispatched", pipeline_id="pl-reject")
        long_error = "验收未通过：" + "x" * 300
        self._pipeline(
            pipeline_id="pl-reject",
            status="blocked",
            steps=[
                self._step("ok", "done"),
                self._step("verify", "rejected", task_id="tb-step-verify", error=long_error),
            ],
        )

        progress = self._plan(self.overview(), "tb-plan-reject")["progress"]

        self.assertEqual(progress["state"], "blocked")
        self.assertEqual(progress["done"], 1)
        self.assertEqual(progress["total"], 2)
        self.assertTrue(progress["retryable"])
        self.assertEqual(progress["review_step"], "verify")
        self.assertEqual(len(progress["attention"]), 1)
        attention = progress["attention"][0]
        self.assertEqual(attention["id"], "verify")
        self.assertEqual(attention["status"], "rejected")
        self.assertEqual(len(attention["error"]), 200)
        self.assertTrue(attention["error"].startswith("验收未通过："))
        self.assertIsNone(progress["finished_at"])

    def test_in_progress_review_leaves_review_step_empty(self) -> None:
        self._plan_task(task_id="tb-plan-review", plan_status="dispatched", pipeline_id="pl-review")
        self._pipeline(
            pipeline_id="pl-review",
            status="blocked",
            steps=[
                self._step(
                    "verify",
                    "rejected",
                    task_id="tb-step-verify",
                    error="验收未通过",
                    reviews=[{"task_id": "tb-review", "status": "pending"}],
                ),
            ],
        )

        progress = self._plan(self.overview(), "tb-plan-review")["progress"]

        self.assertTrue(progress["retryable"])
        self.assertIsNone(progress["review_step"])

    def test_done_pipeline_reports_latest_finish_time(self) -> None:
        self._plan_task(task_id="tb-plan-done", plan_status="dispatched", pipeline_id="pl-done")
        self._step_task("tb-step-a", "2026-01-01T00:10:00+00:00")
        self._step_task("tb-step-b", "2026-01-01T00:12:00+00:00")
        self._pipeline(
            pipeline_id="pl-done",
            status="done",
            gate={"status": "passed", "at": "2026-01-01T00:15:00+00:00", "output": "ok"},
            steps=[
                self._step("a", "done", task_id="tb-step-a"),
                self._step("b", "done", task_id="tb-step-b"),
            ],
        )

        progress = self._plan(self.overview(), "tb-plan-done")["progress"]

        self.assertEqual(progress["state"], "done")
        self.assertEqual(progress["done"], 2)
        self.assertEqual(progress["total"], 2)
        self.assertFalse(progress["retryable"])
        self.assertEqual(progress["finished_at"], "2026-01-01T00:15:00+00:00")

    def test_failed_gate_is_attention_and_retryable_without_finish_time(self) -> None:
        self._plan_task(task_id="tb-plan-gate", plan_status="dispatched", pipeline_id="pl-gate")
        self._step_task("tb-step-only", "2026-01-01T00:10:00+00:00")
        self._pipeline(
            pipeline_id="pl-gate",
            status="blocked",
            gate={
                "status": "failed",
                "at": "2026-01-01T00:15:00+00:00",
                "output": "checking files\nmissing required output",
            },
            steps=[self._step("only", "done", task_id="tb-step-only")],
        )

        progress = self._plan(self.overview(), "tb-plan-gate")["progress"]

        self.assertEqual(progress["state"], "blocked")
        self.assertEqual(progress["done"], 1)
        self.assertEqual(progress["total"], 1)
        self.assertTrue(progress["retryable"])
        self.assertIsNone(progress["review_step"])
        self.assertIsNone(progress["finished_at"])
        gate_items = [item for item in progress["attention"] if item["id"] == "gate"]
        self.assertEqual(len(gate_items), 1)
        self.assertEqual(gate_items[0]["status"], "failed")
        self.assertEqual(gate_items[0]["error"], "missing required output")


if __name__ == "__main__":
    unittest.main()
