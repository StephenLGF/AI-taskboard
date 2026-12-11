from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

from tb.changes import snapshot
from tb.config import DEFAULT_CONFIG, save_config
from tb.dsh import ExecutionResult
from tb.pipeline import check_accept, load_pipeline, on_task_settled, retry_pipeline, submit_pipeline
from tb.store import cancel_task, claim_next, enqueue_task, find_task, finish_task, requeue_task
from tb.task_policy import build_execution_prompt
from tb.worker import run_worker_loop


class AcceptanceHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-accept-hardening-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg["auto_start_workers"] = False
        cfg["idle_timeout_seconds"] = 0.01
        cfg["poll_interval_seconds"] = 0.01
        save_config(cfg, self.data_dir / "config.yaml")

    def test_command_accept_error_keeps_tail_traceback_and_disables_pycache(self) -> None:
        mod = self.workspace / "helper_mod.py"
        mod.write_text("VALUE = 42\n", encoding="utf-8")
        script = (
            "import helper_mod, sys\n"
            "for i in range(40): print(f'test_case_{i:02d} ... ok')\n"
            "print('AssertionError: ACTUAL_ROOT_CAUSE_TAIL', file=sys.stderr)\n"
            "raise SystemExit(1)\n"
        )
        error = check_accept(
            {"type": "command", "argv": [sys.executable, "-c", script]},
            "",
            default_cwd=self.workspace,
        )
        self.assertIsNotNone(error)
        self.assertIn("验收命令退出码 1", error or "")
        self.assertIn("ACTUAL_ROOT_CAUSE_TAIL", error or "")
        self.assertFalse((self.workspace / "__pycache__").exists())

    def test_snapshot_ignores_pytest_cache_and_pyc_files(self) -> None:
        (self.workspace / "app.py").write_text("x = 1\n", encoding="utf-8")
        (self.workspace / "app.pyc").write_bytes(b"bytecode")
        cache = self.workspace / ".pytest_cache"
        cache.mkdir()
        (cache / "README.md").write_text("cache", encoding="utf-8")
        snap = snapshot(self.workspace)
        self.assertEqual(list(snap.keys()), ["app.py"])

    def test_extract_json_handles_fenced_block_with_trailing_braces_and_multiple_objects(self) -> None:
        response = (
            '先排查 {not valid json} 的上下文。\n'
            '```json\n'
            '{"summary": "修复完成", "files": ["tb/pipeline.py"]}\n'
            '```\n'
            '补充说明：不要改动 {config} 占位符。\n'
        )
        self.assertIsNone(
            check_accept({"type": "fields", "fields": ["summary", "files"]}, response)
        )

        multi = '中间状态：{"note": "partial"}\n最终结果：{"summary": "完成", "verdict": "ok"}'
        self.assertIsNone(
            check_accept({"type": "fields", "fields": ["summary", "verdict"]}, multi)
        )

    def test_fields_prompt_avoids_file_summary_conflict_and_includes_retry_feedback(self) -> None:
        task = {
            "id": "tb-fields",
            "title": "Return JSON",
            "prompt": "Analyze one file.",
            "accept": {"type": "fields", "fields": ["summary"]},
            "retry_feedback": {
                "attempt": 1,
                "previous_status": "rejected",
                "reason": "缺少字段: summary",
            },
        }
        prompt = build_execution_prompt(task)
        self.assertNotIn("return their paths and a concise summary", prompt)
        self.assertIn("single valid JSON object", prompt)
        self.assertIn("Previous attempt failed acceptance (retry #1):", prompt)
        self.assertIn("缺少字段: summary", prompt)

    def test_manual_requeue_and_pipeline_retry_preserve_previous_error_feedback(self) -> None:
        pipeline = submit_pipeline(
            {
                "title": "Retry feedback",
                "workspace": str(self.workspace),
                "steps": [
                    {
                        "id": "check",
                        "title": "Check",
                        "tier": "mid",
                        "prompt": "Return JSON with summary.",
                        "accept": {"type": "fields", "fields": ["summary"]},
                    }
                ],
            },
            self.data_dir,
        )
        claimed = claim_next("mid", "worker", self.data_dir)
        assert claimed is not None
        finish_task(claimed["id"], "not json", self.data_dir, attempt_id=claimed["attempt_id"])
        on_task_settled(claimed["id"], self.data_dir)
        self.assertEqual(load_pipeline(pipeline["id"], self.data_dir)["steps"][0]["status"], "rejected")

        # Retrying the rejected task directly via requeue_task captures step["error"].
        requeued = requeue_task(claimed["id"], self.data_dir, tier="mid")
        self.assertEqual(requeued["retry_feedback"]["attempt"], 1)
        self.assertIn("结果不是 JSON 对象", requeued["retry_feedback"]["reason"])
        self.assertIn("结果不是 JSON 对象", build_execution_prompt(requeued))

        # Fail it again and test retry_pipeline also preserves error feedback.
        claimed2 = claim_next("mid", "worker", self.data_dir)
        assert claimed2 is not None
        finish_task(claimed2["id"], "{}", self.data_dir, attempt_id=claimed2["attempt_id"])
        on_task_settled(claimed2["id"], self.data_dir)
        retry_pipeline(pipeline["id"], self.data_dir)
        reloaded = find_task(claimed2["id"], self.data_dir)
        assert reloaded is not None
        self.assertEqual(reloaded["retry_feedback"]["attempt"], 2)
        self.assertIn("缺少字段: summary", reloaded["retry_feedback"]["reason"])


class AutoFixOnRejectTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-fix-on-reject-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.env = mock.patch.dict(
            os.environ,
            {"TB_DATA_DIR": str(self.data_dir), "HOME": str(self.home)},
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg["auto_start_workers"] = False
        cfg["idle_timeout_seconds"] = 0.01
        cfg["poll_interval_seconds"] = 0.01
        cfg["accept_retry_limit"] = 1
        save_config(cfg, self.data_dir / "config.yaml")

    def test_standalone_task_auto_retries_once_with_error_and_succeeds(self) -> None:
        target = self.workspace / "answer.txt"
        task = enqueue_task(
            "mid",
            "Write answer",
            "Create answer.txt with ok",
            self.data_dir,
            meta={
                "workspace": str(self.workspace),
                "accept": {
                    "type": "command",
                    "argv": [
                        sys.executable,
                        "-c",
                        "from pathlib import Path; assert Path('answer.txt').read_text() == 'ok', 'BAD_ANSWER'",
                    ],
                },
            },
        )
        seen_prompts: list[str] = []

        def fake_execute(current_task, _cfg, _data_dir):
            seen_prompts.append(build_execution_prompt(current_task))
            if len(seen_prompts) == 1:
                target.write_text("wrong", encoding="utf-8")
                return ExecutionResult(text="first try", executor="stub")
            target.write_text("ok", encoding="utf-8")
            return ExecutionResult(text="fixed try", executor="stub")

        with mock.patch("tb.worker.execute_task", side_effect=fake_execute), mock.patch(
            "tb.worker.signal.signal"
        ):
            self.assertEqual(run_worker_loop(self.data_dir), 0)

        self.assertEqual(len(seen_prompts), 2)
        self.assertIn("BAD_ANSWER", seen_prompts[1])
        stored = find_task(task["id"], self.data_dir)
        assert stored is not None
        self.assertEqual(stored["status"], "done")
        self.assertEqual(stored["result"], "fixed try")
        self.assertEqual(stored["execution"]["accept_retries"], 1)

    def test_pipeline_step_auto_retries_once_and_unblocks_downstream(self) -> None:
        pipeline = submit_pipeline(
            {
                "title": "Auto fix step",
                "workspace": str(self.workspace),
                "steps": [
                    {
                        "id": "produce",
                        "title": "Produce JSON",
                        "tier": "mid",
                        "prompt": "Return JSON with summary",
                        "accept": {"type": "fields", "fields": ["summary"]},
                    },
                    {
                        "id": "consume",
                        "title": "Consume",
                        "tier": "low",
                        "prompt": "Finish up",
                        "needs": ["produce"],
                        "accept": {"type": "text"},
                    },
                ],
            },
            self.data_dir,
        )
        calls: list[tuple[str, str]] = []

        def fake_execute(current_task, _cfg, _data_dir):
            prompt = build_execution_prompt(current_task)
            step_id = str(current_task.get("step_id") or "")
            calls.append((step_id, prompt))
            if step_id == "produce" and sum(1 for sid, _ in calls if sid == "produce") == 1:
                return ExecutionResult(text="oops no json", executor="stub")
            if step_id == "produce":
                return ExecutionResult(text='{"summary": "fixed"}', executor="stub")
            return ExecutionResult(text="consumed", executor="stub")

        with mock.patch("tb.worker.execute_task", side_effect=fake_execute), mock.patch(
            "tb.worker.signal.signal"
        ):
            self.assertEqual(run_worker_loop(self.data_dir), 0)

        produce_prompts = [p for sid, p in calls if sid == "produce"]
        self.assertEqual(len(produce_prompts), 2)
        self.assertIn("结果不是 JSON 对象", produce_prompts[1])
        final = load_pipeline(pipeline["id"], self.data_dir)
        self.assertEqual(final["status"], "done")
        self.assertEqual([step["status"] for step in final["steps"]], ["done", "done"])

    def test_pipeline_step_stops_after_retry_limit_and_respects_zero_limit(self) -> None:
        pipeline = submit_pipeline(
            {
                "title": "Exhaust retries",
                "workspace": str(self.workspace),
                "steps": [
                    {
                        "id": "always_bad",
                        "title": "Always bad",
                        "tier": "mid",
                        "prompt": "Return JSON",
                        "accept": {"type": "fields", "fields": ["summary"]},
                    }
                ],
            },
            self.data_dir,
        )
        count = {"n": 0}

        def fake_execute(_task, _cfg, _data_dir):
            count["n"] += 1
            return ExecutionResult(text="still not json", executor="stub")

        with mock.patch("tb.worker.execute_task", side_effect=fake_execute), mock.patch(
            "tb.worker.signal.signal"
        ):
            self.assertEqual(run_worker_loop(self.data_dir), 0)

        self.assertEqual(count["n"], 2)  # 1 initial + 1 automatic retry
        final = load_pipeline(pipeline["id"], self.data_dir)
        self.assertEqual(final["steps"][0]["status"], "rejected")

    def test_canceled_task_aborts_before_accept_retry(self) -> None:
        task = enqueue_task(
            "mid",
            "Cancel before retry",
            "Return JSON",
            self.data_dir,
            meta={
                "workspace": str(self.workspace),
                "accept": {"type": "fields", "fields": ["summary"]},
            },
        )
        count = {"n": 0}

        def fake_execute(current_task, _cfg, data_dir):
            count["n"] += 1
            cancel_task(current_task["id"], data_dir)
            return ExecutionResult(text="bad output", executor="stub")

        with mock.patch("tb.worker.execute_task", side_effect=fake_execute), mock.patch(
            "tb.worker.signal.signal"
        ):
            self.assertEqual(run_worker_loop(self.data_dir), 0)

        self.assertEqual(count["n"], 1)
        stored = find_task(task["id"], self.data_dir)
        assert stored is not None
        self.assertEqual(stored["status"], "canceled")


if __name__ == "__main__":
    unittest.main()
