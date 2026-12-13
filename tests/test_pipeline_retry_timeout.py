from __future__ import annotations

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

from tb.config import DEFAULT_CONFIG, save_config
from tb.pipeline import load_pipeline, on_task_settled, retry_pipeline, submit_pipeline
from tb.plugin_api import handle_request
from tb.store import cancel_task, claim_next, fail_task, find_task, finish_task


class PipelineRetryTimeoutTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-retry-timeout-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / "queue"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        config = deepcopy(DEFAULT_CONFIG)
        config["auto_start_workers"] = False
        save_config(config, self.data_dir / "config.yaml")

    def submit(self, steps: list[dict]) -> dict:
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            return submit_pipeline(
                {
                    "title": "retry timeout",
                    "workspace": str(self.workspace),
                    "steps": steps,
                },
                self.data_dir,
            )

    def retry(self, pipeline_id: str, **kwargs) -> dict:
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            return retry_pipeline(pipeline_id, self.data_dir, **kwargs)

    def failed_pipeline(self) -> tuple[dict, dict]:
        pipeline = self.submit(
            [
                {
                    "id": "failed",
                    "title": "failed",
                    "prompt": "run the failed step",
                    "timeout_seconds": 500,
                }
            ]
        )
        claimed = claim_next(None, "retry-timeout-test", self.data_dir)
        assert claimed is not None
        fail_task(
            claimed["id"],
            "attempt timed out",
            self.data_dir,
            attempt_id=claimed["attempt_id"],
        )
        on_task_settled(claimed["id"], self.data_dir, autostart=False)
        return load_pipeline(pipeline["id"], self.data_dir), claimed

    def test_retry_updates_reused_task_step_and_new_attempt_only(self) -> None:
        pipeline = self.submit(
            [
                {
                    "id": "done",
                    "title": "done",
                    "prompt": "finish successfully",
                    "tier": "low",
                    "timeout_seconds": 500,
                },
                {
                    "id": "failed",
                    "title": "failed",
                    "prompt": "fail then retry",
                    "tier": "mid",
                    "timeout_seconds": 500,
                },
            ]
        )
        successful = claim_next("low", "retry-timeout-test", self.data_dir)
        assert successful is not None
        finish_task(
            successful["id"],
            "successful result",
            self.data_dir,
            attempt_id=successful["attempt_id"],
        )
        on_task_settled(successful["id"], self.data_dir, autostart=False)
        failed = claim_next("mid", "retry-timeout-test", self.data_dir)
        assert failed is not None
        fail_task(
            failed["id"],
            "need a longer budget",
            self.data_dir,
            attempt_id=failed["attempt_id"],
        )
        on_task_settled(failed["id"], self.data_dir, autostart=False)
        original_attempt = failed["attempt_id"]

        retried = self.retry(pipeline["id"], timeout_seconds=1200)
        done_step, failed_step = retried["steps"]
        self.assertEqual([done_step["status"], failed_step["status"]], ["done", "queued"])
        self.assertEqual(done_step["task_id"], successful["id"])
        self.assertEqual(done_step["timeout_seconds"], 500)
        self.assertEqual(failed_step["task_id"], failed["id"])
        self.assertEqual(failed_step["timeout_seconds"], 1200)

        successful_task = find_task(successful["id"], self.data_dir)
        pending = find_task(failed["id"], self.data_dir)
        assert successful_task is not None and pending is not None
        self.assertEqual(successful_task["result"], "successful result")
        self.assertEqual(successful_task["attempt_id"], successful["attempt_id"])
        self.assertEqual(successful_task["timeout_seconds"], 500)
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(pending["timeout_seconds"], 1200)
        self.assertEqual(pending["retry_feedback"]["reason"], "need a longer budget")

        second_attempt = claim_next(None, "retry-timeout-test", self.data_dir)
        assert second_attempt is not None
        self.assertEqual(second_attempt["id"], failed["id"])
        self.assertNotEqual(second_attempt["attempt_id"], original_attempt)
        self.assertEqual(second_attempt["timeout_seconds"], 1200)
        self.assertIsNone(claim_next(None, "retry-timeout-test", self.data_dir))

    def test_rejected_and_canceled_steps_get_the_new_budget(self) -> None:
        for expected_status in ("rejected", "canceled"):
            with self.subTest(status=expected_status):
                accept = (
                    {"type": "contains", "values": ["required"]}
                    if expected_status == "rejected"
                    else {"type": "text"}
                )
                pipeline = self.submit(
                    [
                        {
                            "id": expected_status,
                            "title": expected_status,
                            "prompt": "exercise retry status",
                            "accept": accept,
                            "timeout_seconds": 500,
                        }
                    ]
                )
                claimed = claim_next(None, "retry-timeout-test", self.data_dir)
                assert claimed is not None
                self.assertEqual(claimed["id"], pipeline["steps"][0]["task_id"])
                original_attempt = claimed["attempt_id"]
                if expected_status == "rejected":
                    finish_task(
                        claimed["id"],
                        "does not satisfy acceptance",
                        self.data_dir,
                        attempt_id=claimed["attempt_id"],
                    )
                    on_task_settled(claimed["id"], self.data_dir, autostart=False)
                else:
                    cancel_task(claimed["id"], self.data_dir)
                failed = load_pipeline(pipeline["id"], self.data_dir)["steps"][0]
                self.assertEqual(failed["status"], expected_status)
                previous_error = failed["error"]

                retried = self.retry(pipeline["id"], timeout_seconds=1200)
                step = retried["steps"][0]
                self.assertEqual(step["task_id"], claimed["id"])
                self.assertEqual(step["timeout_seconds"], 1200)
                pending = find_task(claimed["id"], self.data_dir)
                assert pending is not None
                self.assertEqual(pending["timeout_seconds"], 1200)
                self.assertEqual(pending["retry_feedback"]["reason"], previous_error)

                second_attempt = claim_next(None, "retry-timeout-test", self.data_dir)
                assert second_attempt is not None
                self.assertEqual(second_attempt["id"], claimed["id"])
                self.assertNotEqual(second_attempt["attempt_id"], original_attempt)
                self.assertEqual(second_attempt["timeout_seconds"], 1200)
                finish_task(
                    second_attempt["id"],
                    "required" if expected_status == "rejected" else "done",
                    self.data_dir,
                    attempt_id=second_attempt["attempt_id"],
                )
                on_task_settled(second_attempt["id"], self.data_dir, autostart=False)

    def test_new_child_gets_budget_while_waiting_and_running_are_unchanged(self) -> None:
        pipeline = self.submit(
            [
                {
                    "id": "broken",
                    "title": "broken",
                    "prompt": "retry without its old task record",
                    "tier": "low",
                    "timeout_seconds": 500,
                },
                {
                    "id": "waiting",
                    "title": "waiting",
                    "prompt": "wait for the retry",
                    "needs": ["broken"],
                    "tier": "mid",
                    "timeout_seconds": 700,
                },
                {
                    "id": "running",
                    "title": "running",
                    "prompt": "keep the current attempt",
                    "tier": "high",
                    "timeout_seconds": 900,
                },
            ]
        )
        broken = claim_next("low", "retry-timeout-test", self.data_dir)
        assert broken is not None
        fail_task(
            broken["id"], "old task is gone", self.data_dir, attempt_id=broken["attempt_id"]
        )
        on_task_settled(broken["id"], self.data_dir, autostart=False)
        running = claim_next("high", "retry-timeout-test", self.data_dir)
        assert running is not None
        on_task_settled(running["id"], self.data_dir, autostart=False)
        old_task = find_task(broken["id"], self.data_dir)
        assert old_task is not None
        Path(old_task["_path"]).unlink()

        retried = self.retry(pipeline["id"], timeout_seconds=1200)
        steps = {step["id"]: step for step in retried["steps"]}
        self.assertEqual(steps["broken"]["status"], "queued")
        self.assertNotEqual(steps["broken"]["task_id"], broken["id"])
        self.assertEqual(steps["broken"]["timeout_seconds"], 1200)
        self.assertEqual(steps["waiting"]["status"], "waiting")
        self.assertEqual(steps["waiting"]["timeout_seconds"], 700)
        self.assertIsNone(steps["waiting"]["task_id"])
        self.assertEqual(steps["running"]["status"], "running")
        self.assertEqual(steps["running"]["task_id"], running["id"])
        self.assertEqual(steps["running"]["timeout_seconds"], 900)

        running_task = find_task(running["id"], self.data_dir)
        new_child = find_task(steps["broken"]["task_id"], self.data_dir)
        assert running_task is not None and new_child is not None
        self.assertEqual(running_task["status"], "running")
        self.assertEqual(running_task["attempt_id"], running["attempt_id"])
        self.assertEqual(running_task["timeout_seconds"], 900)
        self.assertEqual(new_child["timeout_seconds"], 1200)
        self.assertEqual(new_child["retry_feedback"]["reason"], "old task is gone")
        claimed = claim_next(None, "retry-timeout-test", self.data_dir)
        assert claimed is not None
        self.assertEqual(claimed["id"], new_child["id"])
        self.assertIsNotNone(claimed["attempt_id"])
        self.assertEqual(claimed["timeout_seconds"], 1200)

    def test_plugin_retry_preserves_legacy_default_and_forwards_timeout(self) -> None:
        pipeline, first_attempt = self.failed_pipeline()
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            legacy = handle_request(
                {"action": "pipeline_retry", "id": pipeline["id"]}, self.data_dir
            )
        self.assertTrue(legacy["ok"], legacy)
        self.assertEqual(legacy["data"]["steps"][0]["timeout_seconds"], 500)
        self.assertEqual(legacy["data"]["steps"][0]["task_id"], first_attempt["id"])
        pending = find_task(first_attempt["id"], self.data_dir)
        assert pending is not None
        self.assertEqual(pending["timeout_seconds"], 500)

        second_attempt = claim_next(None, "retry-timeout-test", self.data_dir)
        assert second_attempt is not None
        fail_task(
            second_attempt["id"],
            "second attempt needs more time",
            self.data_dir,
            attempt_id=second_attempt["attempt_id"],
        )
        on_task_settled(second_attempt["id"], self.data_dir, autostart=False)
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            longer = handle_request(
                {
                    "action": "pipeline_retry",
                    "id": pipeline["id"],
                    "timeout_seconds": 1200,
                },
                self.data_dir,
            )
        self.assertTrue(longer["ok"], longer)
        self.assertEqual(longer["data"]["steps"][0]["timeout_seconds"], 1200)
        pending = find_task(first_attempt["id"], self.data_dir)
        assert pending is not None
        self.assertEqual(pending["timeout_seconds"], 1200)
        self.assertEqual(pending["retry_feedback"]["attempt"], 2)
        self.assertEqual(
            pending["retry_feedback"]["reason"], "second attempt needs more time"
        )

    def test_invalid_budgets_are_rejected_without_queue_changes(self) -> None:
        pipeline, failed = self.failed_pipeline()
        before = load_pipeline(pipeline["id"], self.data_dir)
        invalid_values = ("1200", -1, 0, True, float("inf"), float("-inf"), float("nan"))
        for value in invalid_values:
            with self.subTest(value=repr(value)):
                with self.assertRaisesRegex(ValueError, "大于 0 的有限数值"):
                    self.retry(pipeline["id"], timeout_seconds=value)
                with mock.patch("tb.pipeline._autostart", lambda *_args: None):
                    response = handle_request(
                        {
                            "action": "pipeline_retry",
                            "id": pipeline["id"],
                            "timeout_seconds": value,
                        },
                        self.data_dir,
                    )
                self.assertFalse(response["ok"], response)
                self.assertEqual(response["error"]["code"], "BAD_REQUEST")
                self.assertIn("大于 0 的有限数值", response["error"]["message"])
                self.assertEqual(load_pipeline(pipeline["id"], self.data_dir), before)
                stored = find_task(failed["id"], self.data_dir)
                assert stored is not None
                self.assertEqual(stored["status"], "failed")
                self.assertEqual(stored["attempt_id"], failed["attempt_id"])
                self.assertEqual(stored["timeout_seconds"], 500)


if __name__ == "__main__":
    unittest.main()
