from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

from tb.config import DEFAULT_CONFIG, load_config, save_config
from tb.pipeline import on_task_settled
from tb.store import _move_task, claim_next, enqueue_task, find_task, finish_task


ROOT = Path(__file__).resolve().parents[1]
SUMMARY_FIELDS = {
    "id",
    "tier",
    "executor",
    "title",
    "status",
    "created_at",
    "updated_at",
    "started_at",
    "finished_at",
    "worker",
    "attempt_id",
    "manual",
    "artifact",
    "error",
    "pipeline_id",
    "step_id",
}


class PluginApiTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-plugin-api-")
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

    def api_raw(self, raw: str) -> tuple[dict, str]:
        process = subprocess.run(
            [sys.executable, "-m", "tb", "api"],
            cwd=ROOT,
            env=self.environment(),
            input=raw,
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, "")
        self.assertEqual(len(process.stdout.splitlines()), 1, process.stdout)
        response = json.loads(process.stdout)
        self.assertIsInstance(response, dict)
        self.assertIn("ok", response)
        return response, process.stdout

    def api(self, action: str, **payload) -> dict:
        response, _ = self.api_raw(json.dumps({"action": action, **payload}, ensure_ascii=False))
        self.assertTrue(response.get("ok"), response)
        self.assertIn("data", response)
        return response["data"]

    def test_overview_counts_all_queue_statuses_including_waiting_input(self) -> None:
        waiting = enqueue_task(
            "mid", "Waiting for an answer", "prompt", self.data_dir, meta={"workspace": str(self.root)}
        )
        blocked = enqueue_task(
            "high", "Blocked on input", "prompt", self.data_dir, meta={"workspace": str(self.root)}
        )
        for task, status in ((waiting, "needs_input"), (blocked, "input_blocked")):
            stored = find_task(task["id"], self.data_dir)
            self.assertIsNotNone(stored)
            _move_task(stored, status, self.data_dir)

        data = self.api("overview")
        self.assertEqual(data["counts"]["by_tier"]["mid"]["needs_input"], 1)
        self.assertEqual(data["counts"]["by_tier"]["high"]["input_blocked"], 1)
        self.assertEqual(data["counts"]["task_status"]["needs_input"], 1)
        self.assertEqual(data["counts"]["task_status"]["input_blocked"], 1)

    def test_overview_uses_temp_data_and_secret_free_task_summaries(self) -> None:
        secret = "overview-must-not-contain-this-secret"
        task = enqueue_task(
            "high",
            "Temporary overview task",
            f"prompt containing {secret}",
            self.data_dir,
            meta={"workspace": str(self.root), "manual": True, "api_key": secret},
        )
        response, raw = self.api_raw('{"action":"overview"}')
        self.assertTrue(response["ok"], response)
        data = response["data"]
        self.assertEqual(set(data), {"worker", "tiers", "config", "workspaces", "tasks", "pipelines", "counts", "plans"})
        self.assertNotIn("workers", data)
        self.assertNotIn("tasks_by_queue", data)
        self.assertEqual(data["plans"], [])
        self.assertEqual(data["counts"]["by_tier"]["high"]["pending"], 1)
        self.assertEqual(data["counts"]["task_status"]["pending"], 1)
        self.assertEqual(data["pipelines"], [])
        self.assertEqual(set(data["tiers"]), {"high", "mid", "low"})
        self.assertEqual(data["tiers"]["mid"]["provider"], "dsh")
        self.assertEqual(data["tiers"]["mid"]["model"], "")
        self.assertEqual(data["tiers"]["mid"]["dsh_provider"], "")
        self.assertFalse(data["worker"]["running"])
        self.assertEqual(len(data["tasks"]), 1)
        summary = data["tasks"][0]
        self.assertEqual(summary["id"], task["id"])
        self.assertEqual(summary["tier"], "high")
        self.assertEqual(set(summary), SUMMARY_FIELDS)
        self.assertNotIn("prompt", summary)
        self.assertNotIn("workspace", summary)
        self.assertNotIn(secret, raw)
        self.assertFalse((self.home / ".tb").exists())

    def test_overview_recovers_a_stored_legacy_agy_step_with_dsh(self) -> None:
        from tb.pipeline import load_pipeline, submit_pipeline

        with mock.patch("tb.pipeline._autostart", lambda *_args, **_kwargs: None):
            pipeline = submit_pipeline({
                "title": "legacy executor recovery",
                "workspace": str(self.root),
                "steps": [
                    {"id": "first", "title": "first", "prompt": "Return the first result."},
                    {
                        "id": "legacy", "title": "legacy", "prompt": "Return the legacy result.",
                        "needs": ["first"], "executor": "dsh",
                    },
                ],
            }, self.data_dir)
        # Simulate a pipeline saved before agy_cli was removed. New submissions
        # still go through the strict task_executor validation in _compile().
        path = self.data_dir / "pipelines" / f"{pipeline['id']}.json"
        stored = json.loads(path.read_text(encoding="utf-8"))
        stored["steps"][1]["executor"] = "agy_cli"
        path.write_text(json.dumps(stored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        first = claim_next(None, "test-worker", self.data_dir)
        assert first is not None
        finish_task(first["id"], "first done", self.data_dir, attempt_id=first["attempt_id"])

        data = self.api("overview")
        recovered = load_pipeline(pipeline["id"], self.data_dir)
        legacy = next(step for step in recovered["steps"] if step["id"] == "legacy")
        self.assertEqual(legacy["status"], "queued")
        queued = find_task(legacy["task_id"], self.data_dir)
        assert queued is not None
        self.assertEqual(queued["executor"], "dsh")
        self.assertTrue(any(item["id"] == pipeline["id"] for item in data["pipelines"]))

        rejected, _ = self.api_raw(json.dumps({
            "action": "enqueue", "executor": "agy_cli", "tier": "mid", "manual": True,
            "title": "must reject new AGY", "prompt": "p", "workspace": str(self.root),
        }))
        self.assertFalse(rejected["ok"], rejected)
        self.assertIn("executor 必须是 dsh 或 claude_cli", json.dumps(rejected, ensure_ascii=False))

    def test_claude_configuration_and_routing_are_independent_of_dsh(self) -> None:
        dsh = self.api("overview")["tiers"]["mid"]
        saved = self.api(
            "config_save", executor="claude_cli",
            tiers={"mid": {"model": "claude-sonnet-example", "reasoning_effort": "medium"}},
        )
        self.assertEqual(saved["claude_cli"]["mid"]["model"], "claude-sonnet-example")
        self.assertEqual(saved["claude_cli"]["low"]["model"], "haiku")
        self.assertEqual(saved["claude_cli"]["high"]["model"], "opus")
        self.api("save_setup", tiers={"mid": {"model": "", "dsh_profile": "other-profile"}})
        overview = self.api("overview")
        self.assertEqual(overview["config"], saved)
        self.assertEqual(overview["tiers"]["mid"]["dsh_profile"], "other-profile")
        self.assertEqual(overview["tiers"]["mid"]["model"], dsh["model"])
        task = self.api(
            "enqueue", executor="claude_cli", tier="mid", manual=True, title="Fix fixture",
            prompt="Fix only the fixture.", workspace=str(self.root),
        )
        self.assertEqual(self.api("task", id=task["id"])["executor"], "claude_cli")

    def test_queue_history_is_independent_of_global_history_limit(self) -> None:
        from tb.plugin_api import dispatch

        low = {"id": "old-low", "tier": "low", "status": "done", "updated_at": "2026-01-01"}
        active = {"id": "old-active", "tier": "high", "status": "running", "updated_at": "2026-01-01"}
        busy = [
            {"id": str(index), "tier": "high", "status": "done", "updated_at": "2026-01-02"}
            for index in range(105)
        ]
        with mock.patch("tb.plugin_api.iter_tasks", return_value=iter([low, active, *busy])):
            overview = dispatch({"action": "overview"}, self.data_dir)
        self.assertEqual(len(overview["tasks"]), 100)
        self.assertNotIn("tasks_by_queue", overview)
        self.assertTrue(all("tier" in item for item in overview["tasks"]))

    def test_save_setup_empty_model_preserves_unknown_fields_and_secrets(self) -> None:
        secret = "existing-secret-must-stay-on-disk-only"
        config = load_config(self.data_dir / "config.yaml")
        config["future_top_level"] = {"keep": [1, 2, 3]}
        config["workers"]["mid"].update(
            provider="dsh",
            model="old-model",
            dsh_provider="old-provider",
            dsh_profile="old-profile",
            future_worker_field="keep-me",
            api_key=secret,
        )
        save_config(config, self.data_dir / "config.yaml")

        response, raw = self.api_raw(json.dumps({
            "action": "save_setup",
            "workers": {
                "mid": {
                    "provider": "dsh",
                    "model": "",
                    "dsh_provider": "",
                    "dsh_profile": "tb-agent",
                    "dsh_home": str(self.root / "dsh-home"),
                    "dsh_timeout_seconds": 1800,
                }
            },
        }))
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["data"]["workers"]["mid"]["model"], "")
        self.assertEqual(response["data"]["workers"]["mid"]["dsh_provider"], "")
        self.assertNotIn(secret, raw)
        self.assertNotIn("api_key", raw)

        saved = load_config(self.data_dir / "config.yaml")
        worker = saved["workers"]["mid"]
        self.assertEqual(worker["model"], "")
        self.assertEqual(worker["dsh_provider"], "")
        self.assertEqual(worker["dsh_profile"], "tb-agent")
        self.assertEqual(worker["dsh_timeout_seconds"], 1800)
        self.assertEqual(worker["future_worker_field"], "keep-me")
        self.assertEqual(worker["api_key"], secret)
        self.assertEqual(saved["future_top_level"], {"keep": [1, 2, 3]})
        self.assertFalse(saved["auto_start_workers"])

    def test_enqueue_over_prompt_budget_is_a_bad_request_without_a_task(self) -> None:
        response, _ = self.api_raw(json.dumps({
            "action": "enqueue",
            "queue": "mid",
            "title": "Oversized task",
            "prompt": "x" * 4001,
            "workspace": str(self.root),
            "manual": True,
        }))
        self.assertFalse(response["ok"], response)
        self.assertEqual(response["error"]["code"], "BAD_REQUEST")
        self.assertIn("请先拆成多个单一产物的小任务", response["error"]["message"])
        overview = self.api("overview")
        self.assertEqual(overview["counts"]["by_tier"]["mid"]["pending"], 0)

    def test_manual_enqueue_cancel_and_task_detail(self) -> None:
        task = self.api(
            "enqueue",
            queue="mid",
            title="Manual handoff",
            prompt="Wait for an external agent",
            workspace=str(self.root),
            manual=True,
            accept_command="python3 -c 'pass'",
        )
        self.assertEqual(task["status"], "pending")
        self.assertTrue(task["manual"])
        self.assertEqual(task["accept"]["type"], "command")
        self.assertIsNone(task["attempt_id"])

        detail = self.api("task", id=task["id"])
        self.assertEqual(detail["id"], task["id"])
        self.assertEqual(detail["prompt"], "Wait for an external agent")
        self.assertEqual(detail["workspace"], str(self.root))
        self.assertNotIn("_path", detail)

        canceled = self.api("cancel", id=task["id"])
        self.assertEqual(canceled["status"], "canceled")
        self.assertIsNotNone(canceled["finished_at"])
        missing = self.api("task", id=task["id"])
        self.assertEqual(missing["status"], "canceled")
        retried = self.api("task_retry", id=task["id"], tier="low")
        self.assertEqual(retried["status"], "pending")
        self.assertEqual(retried["tier"], "low")
        self.assertIsNone(retried["error"])

    def test_pipeline_submit_resume_and_detail(self) -> None:
        document = {
            "title": "Temporary two-step graph",
            "workspace": str(self.root),
            "steps": [
                {
                    "id": "first",
                    "title": "First",
                    "queue": "low",
                    "prompt": "Produce an artifact",
                    "accept": {"type": "text"},
                },
                {
                    "id": "second",
                    "title": "Second",
                    "queue": "mid",
                    "prompt": "Consume the artifact",
                    "needs": ["first"],
                },
            ],
        }
        pipeline = self.api("pipeline_submit", document=document)
        self.assertTrue(pipeline["id"].startswith("pl-"))
        self.assertEqual(pipeline["status"], "running")
        self.assertEqual([step["status"] for step in pipeline["steps"]], ["queued", "waiting"])
        self.assertIsNotNone(pipeline["steps"][0]["task_id"])
        self.assertIsNone(pipeline["steps"][1]["task_id"])

        resumed = self.api("pipeline_resume", id=pipeline["id"])
        self.assertEqual(resumed["id"], pipeline["id"])
        self.assertEqual(len(resumed["steps"]), 2)
        detail = self.api("pipeline", id=pipeline["id"])
        self.assertEqual(detail["title"], document["title"])
        overview = self.api("overview")
        self.assertEqual(overview["pipelines"][0]["id"], pipeline["id"])
        self.assertIn("steps", overview["pipelines"][0])
        self.assertEqual(overview["counts"]["by_tier"]["low"]["pending"], 1)

    def test_pipeline_pause_and_resume(self) -> None:
        pipeline = self.api("pipeline_submit", document={
            "title": "Pause API",
            "workspace": str(self.root),
            "steps": [
                {"id": "first", "title": "First", "prompt": "Return first.", "accept": {"type": "fields", "fields": ["summary"]}},
                {"id": "second", "title": "Second", "prompt": "Return second.", "needs": ["first"], "accept": {"type": "fields", "fields": ["summary"]}},
            ],
        })
        first_task = pipeline["steps"][0]["task_id"]
        paused = self.api("pipeline_pause", id=pipeline["id"], note="补充证据")
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["pause"]["note"], "补充证据")
        self.assertEqual(paused["steps"][0]["status"], "waiting")
        self.assertIsNone(paused["steps"][0]["task_id"])
        self.assertEqual(find_task(first_task, self.data_dir)["status"], "canceled")
        resumed = self.api("pipeline_resume", id=pipeline["id"])
        self.assertNotIn("pause", resumed)
        self.assertEqual(resumed["steps"][0]["status"], "queued")
        self.assertIsNotNone(resumed["steps"][0]["task_id"])

    def test_completed_pipeline_task_detail_includes_rejected_acceptance_and_result(self) -> None:
        pipeline = self.api("pipeline_submit", document={
            "title": "Pipeline acceptance",
            "workspace": str(self.root),
            "steps": [{
                "id": "verify",
                "title": "Verify",
                "prompt": "Return a result.",
                "accept": {"type": "contains", "values": ["required phrase"]},
            }],
        })
        task = claim_next(None, "test-worker", self.data_dir)
        assert task is not None
        self.assertEqual(task["id"], pipeline["steps"][0]["task_id"])
        finish_task(task["id"], "Generated artifact", self.data_dir, attempt_id=task["attempt_id"])
        self.assertNotIn("acceptance", self.api("task", id=task["id"]))
        on_task_settled(task["id"], self.data_dir)

        detail = self.api("task", id=task["id"])
        self.assertEqual(detail["status"], "done")
        self.assertEqual(detail["result"], "Generated artifact")
        self.assertIsNone(detail["error"])
        self.assertEqual(detail["acceptance"], {
            "attempt_id": task["attempt_id"],
            "status": "rejected",
            "error": "结果缺少: required phrase",
        })

    def _rejected_pipeline(self) -> dict:
        pipeline = self.api("pipeline_submit", document={
            "title": "Review rejected step",
            "workspace": str(self.root),
            "steps": [{
                "id": "verify",
                "title": "Verify",
                "prompt": "Return a result.",
                "accept": {"type": "contains", "values": ["required phrase"]},
            }],
        })
        task = claim_next(None, "test-worker", self.data_dir)
        assert task is not None
        finish_task(task["id"], "Generated artifact", self.data_dir, attempt_id=task["attempt_id"])
        on_task_settled(task["id"], self.data_dir)
        detail = self.api("pipeline", id=pipeline["id"])
        self.assertEqual(detail["steps"][0]["status"], "rejected")
        return detail

    def test_step_review_adds_high_tier_task_without_changing_the_rejected_step(self) -> None:
        pipeline = self._rejected_pipeline()
        step = pipeline["steps"][0]

        reviewed = self.api("step_review", id=pipeline["id"], step="verify")

        reviewed_step = reviewed["steps"][0]
        self.assertEqual(reviewed_step["status"], "rejected")
        self.assertEqual(reviewed_step["error"], step["error"])
        self.assertEqual(reviewed_step["artifact"], step["artifact"])
        self.assertEqual(len(reviewed_step["reviews"]), 1)
        review = reviewed_step["reviews"][0]
        self.assertEqual(review["status"], "pending")
        self.assertEqual(review["tier"], "high")
        self.assertEqual(review["reviewed_task_id"], step["task_id"])
        task = self.api("task", id=review["task_id"])
        self.assertEqual(task["tier"], "high")
        self.assertIn("复核", task["title"])
        self.assertEqual(task["review_of"], {
            "pipeline_id": pipeline["id"],
            "step_id": "verify",
            "task_id": step["task_id"],
            "attempt_id": self.api("task", id=step["task_id"])["attempt_id"],
        })
        self.assertEqual(task["accept"], {"type": "fields", "fields": ["结论", "证据"]})

        conflict, _ = self.api_raw(json.dumps({"action": "step_review", "id": pipeline["id"], "step": "verify"}))
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["error"]["code"], "STATE_CONFLICT")

    def test_step_review_verdict_evidence_and_its_own_timing_are_stored(self) -> None:
        pipeline = self._rejected_pipeline()
        review = self.api("step_review", id=pipeline["id"], step="verify")["steps"][0]["reviews"][0]

        task = claim_next("high", "review-worker", self.data_dir)
        self.assertEqual(task["id"], review["task_id"])
        finish_task(
            task["id"],
            json.dumps({"结论": "pass", "摘要": "产物包含 required phrase", "证据": ["verify.txt:3 required phrase"]}, ensure_ascii=False),
            self.data_dir,
            attempt_id=task["attempt_id"],
            execution={"executor": "dsh", "fallback_from": "chatgpt-siwc/gpt-6.2-sol", "fallback_to": "wanxiang/kimi-k3.1-pro"},
        )
        on_task_settled(task["id"], self.data_dir)

        step = self.api("pipeline", id=pipeline["id"])["steps"][0]
        self.assertEqual(step["status"], "done")
        self.assertIsNone(step["error"])
        self.assertEqual(step["review_adoption"]["original_error"], "结果缺少: required phrase")
        entry = step["reviews"][0]
        self.assertEqual(entry["status"], "done")
        self.assertEqual(entry["conclusion"], "pass")
        self.assertEqual(entry["summary"], "产物包含 required phrase")
        self.assertEqual(entry["evidence"], ["verify.txt:3 required phrase"])
        self.assertEqual(entry["fallback"], {"from": "chatgpt-siwc/gpt-6.2-sol", "to": "wanxiang/kimi-k3.1-pro"})
        self.assertTrue(entry["started_at"])
        self.assertTrue(entry["finished_at"])
        self.assertIsInstance(entry["duration_seconds"], float)

    def test_step_review_can_run_on_a_lower_tier_when_high_has_no_quota(self) -> None:
        pipeline = self._rejected_pipeline()

        reviewed = self.api("step_review", id=pipeline["id"], step="verify", queue="mid")

        review = reviewed["steps"][0]["reviews"][0]
        self.assertEqual(review["tier"], "mid")
        self.assertEqual(review["fallback"], None)
        self.assertEqual(self.api("task", id=review["task_id"])["tier"], "mid")
        claimed = claim_next("mid", "review-worker", self.data_dir)
        self.assertEqual(claimed["id"], review["task_id"])

        untouched = self._rejected_pipeline()
        refused, _ = self.api_raw(json.dumps({
            "action": "step_review", "id": untouched["id"], "step": "verify", "queue": "urgent",
        }))
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["error"]["code"], "BAD_REQUEST")
        self.assertIsNone(self.api("pipeline", id=untouched["id"])["steps"][0].get("reviews"))

    def test_step_review_refuses_steps_that_were_not_rejected(self) -> None:
        pipeline = self.api("pipeline_submit", document={
            "title": "Not rejected yet",
            "workspace": str(self.root),
            "steps": [{"id": "ok", "title": "OK", "queue": "low", "prompt": "do it"}],
        })
        refused, _ = self.api_raw(json.dumps({"action": "step_review", "id": pipeline["id"], "step": "ok"}))
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["error"]["code"], "BAD_REQUEST")
        missing, _ = self.api_raw(json.dumps({"action": "step_review", "id": pipeline["id"], "step": "nope"}))
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error"]["code"], "NOT_FOUND")

    def test_pipeline_delete_removes_its_review_tasks(self) -> None:
        pipeline = self._rejected_pipeline()
        review_id = self.api("step_review", id=pipeline["id"], step="verify")["steps"][0]["reviews"][0]["task_id"]

        deleted = self.api("pipeline_delete", id=pipeline["id"])

        self.assertEqual(deleted, {"id": pipeline["id"], "deleted_tasks": 2})
        missing, _ = self.api_raw(json.dumps({"action": "task", "id": review_id}))
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error"]["code"], "NOT_FOUND")

    def test_pipeline_delete_removes_its_tasks_without_touching_unrelated_work(self) -> None:
        pipeline = self.api("pipeline_submit", document={
            "title": "Delete through API",
            "workspace": str(self.root),
            "steps": [{"id": "only", "title": "Only", "queue": "low", "prompt": "do it"}],
        })
        task_id = pipeline["steps"][0]["task_id"]
        unrelated = self.api(
            "enqueue", queue="mid", title="Keep", prompt="unrelated",
            workspace=str(self.root), manual=True,
        )

        deleted = self.api("pipeline_delete", id=pipeline["id"])

        self.assertEqual(deleted, {"id": pipeline["id"], "deleted_tasks": 1})
        overview = self.api("overview")
        self.assertEqual(overview["pipelines"], [])
        self.assertEqual(overview["counts"]["by_tier"]["low"]["pending"], 0)
        self.assertEqual([task["id"] for task in overview["tasks"]], [unrelated["id"]])
        missing, _ = self.api_raw(json.dumps({"action": "task", "id": task_id}))
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error"]["code"], "NOT_FOUND")

    def test_worker_actions_delegate_to_existing_worker_primitives(self) -> None:
        from tb import plugin_api

        running = {"pid": 123, "running": True, "api_key": "hidden"}
        stopped = {"pid": None, "running": False}
        with mock.patch.object(plugin_api, "start_worker", return_value=running) as start:
            response = plugin_api.handle_request({"action": "worker_start"}, self.data_dir)
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["data"]["pid"], 123)
        self.assertNotIn("api_key", response["data"])
        start.assert_called_once_with(self.data_dir)

        with mock.patch.object(plugin_api, "stop_worker", return_value=True) as stop, mock.patch.object(
            plugin_api, "worker_status", return_value=stopped
        ):
            response = plugin_api.handle_request({"action": "worker_stop"}, self.data_dir)
        self.assertTrue(response["ok"], response)
        self.assertFalse(response["data"]["running"])
        stop.assert_called_once_with(self.data_dir)

    def test_errors_are_single_contract_json_responses(self) -> None:
        invalid, raw = self.api_raw("{not-json")
        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["error"]["code"], "INVALID_JSON")
        self.assertIsInstance(invalid["error"]["message"], str)
        self.assertEqual(len(raw.splitlines()), 1)

        unknown, _ = self.api_raw('{"action":"not_an_action"}')
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["error"]["code"], "UNKNOWN_ACTION")

        missing, _ = self.api_raw('{"action":"task","id":"tb-missing"}')
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error"]["code"], "NOT_FOUND")

        too_large, _ = self.api_raw(" " * (1024 * 1024 + 1))
        self.assertFalse(too_large["ok"])
        self.assertEqual(too_large["error"]["code"], "PAYLOAD_TOO_LARGE")


if __name__ == "__main__":
    unittest.main()
