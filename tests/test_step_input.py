from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from tb import pipeline, step_input, store, supplements, worker
from tb.dsh import ExecutionResult, execute_dsh
from tb.task_policy import build_execution_prompt

REQUEST = {"field": "label", "question": "要使用哪个标签？", "reason": "产物需要标签", "expected_answer": "一个标签"}


class StepInputTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.workspace = self.data / "ws"
        self.workspace.mkdir()
        (self.data / "config.yaml").write_text("auto_start_workers: false\n")

    def submit(self, *, default=None, independent=False, enabled=True):
        steps = [{"id": "a", "title": "label", "prompt": "生成带标签的结果。", "input_enabled": enabled,
                  "accept": {"type": "contains", "value": "回答后继续"}},
                 {"id": "b", "title": "dependent", "prompt": "读取产物", "needs": ["a"]}]
        if default is not None:
            steps[0]["input_defaults"] = {"label": default}
        if independent:
            steps += [{"id": "c", "title": "independent", "prompt": "独立步骤"},
                      {"id": "d", "title": "independent child", "prompt": "独立后续", "needs": ["c"]}]
        self.plan = pipeline.submit_pipeline({"title": "demo", "workspace": str(self.workspace), "steps": steps}, self.data)["id"]
        self.task = store.claim_next(None, "demo", self.data)
        # Same-second submissions may be sorted by task id. Settle the other
        # independent claim below only after the question has been parked.
        if self.task["step_id"] != "a":
            self.independent = self.task
            self.task = store.claim_next(None, "demo", self.data)
        else:
            self.independent = None
        self.assertEqual(self.task["step_id"], "a")

    def finish(self, task, result):
        state = worker._finish_execution(task, result, self.data)
        pipeline.on_task_settled(task["id"], self.data)
        return state

    def ask(self):
        self.assertEqual(self.finish(self.task, ExecutionResult("", "dsh", input_request=REQUEST)), "needs_input")
        self.wait = store.find_task(self.task["id"], self.data)["input_wait"]
        self.assertEqual(self.wait["attempt_id"], self.task["attempt_id"])
        return self.wait["id"]

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "tb", *args], capture_output=True, text=True,
                              env={**os.environ, "TB_DATA_DIR": str(self.data)})

    def records(self):
        return supplements.list(self.data / "supplements" / self.plan)

    def answer(self, question_id, answer="蓝色"):
        return self.cli("supplement", "answer", self.plan, question_id, answer)

    def fake_dsh(self, *, native=False, both=False):
        path = self.data / "executor.py"
        path.write_text(
            "import json, sys\n"
            "prompt = sys.stdin.read()\n"
            "if 'Step question and answer data' in prompt:\n"
            "    assert '蓝色' in prompt and '要使用哪个标签' in prompt\n"
            "    print(json.dumps({'type': 'final', 'text': '回答后继续：蓝色'}))\n"
            "else:\n"
            f"    request = {REQUEST!r}\n"
            + ("    print(json.dumps({'type': 'input_request', **request}))\n" if native else
               "    print(json.dumps({'type': 'final', 'text': json.dumps({'input_request': request})}))\n")
            + ("    print(json.dumps({'type': 'final', 'text': 'unexpected'}))\n" if both else ""),
            encoding="utf-8",
        )
        return {"dsh_command": f"{shlex.quote(sys.executable)} {shlex.quote(str(path))}"}

    def test_answer_after_real_subprocess_exit(self):
        self.submit()
        cfg = self.fake_dsh()
        self.assertEqual(self.finish(self.task, execute_dsh(self.task, cfg, self.data)), "needs_input")
        current = store.find_task(self.task["id"], self.data)
        wait = current["input_wait"]
        report = pipeline.load_pipeline(self.plan, self.data)
        self.assertEqual(report["status"], "waiting_input")
        self.assertEqual(report["open_questions"], [wait["id"]])
        self.assertEqual(report["steps"][1]["status"], "waiting")
        self.assertIsNone(current["worker"])
        self.assertIsNone(current["result"])
        self.assertIsNone(store.claim_next(None, "new", self.data))
        with self.assertRaises(store.TaskStateConflict):
            store.finish_task(self.task["id"], "stale final", self.data, attempt_id=self.task["attempt_id"])
        listed = self.cli("supplement", "list", self.plan, "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout)[0]["id"], wait["id"])
        response = self.answer(wait["id"])
        self.assertEqual(response.returncode, 0, response.stderr)
        resumed = store.claim_next(None, "new", self.data)
        self.assertEqual(resumed["id"], self.task["id"])
        self.assertNotEqual(resumed["attempt_id"], self.task["attempt_id"])
        self.assertEqual(resumed["input_context"][0]["source"], "user")
        result = execute_dsh(resumed, cfg, self.data)
        self.assertEqual(self.finish(resumed, result), "done")
        self.assertEqual(result.text, "回答后继续：蓝色")
        report = pipeline.load_pipeline(self.plan, self.data)
        self.assertEqual([step["status"] for step in report["steps"]], ["done", "queued"])
        self.assertFalse(report["open_questions"])
        downstream = store.claim_next(None, "new", self.data)
        self.assertNotIn("input_context", downstream)
        self.assertEqual({row["status"] for row in self.records()}, {"consumed"})
        self.assertNotEqual(self.answer(wait["id"], "红色").returncode, 0)
        print("缺信息 → 提问（needs_input，worker 释放）→ 回答（CLI）→ " + result.text + "（新 attempt）")

    def test_native_event_and_terminal_conflict(self):
        self.submit()
        cfg = self.fake_dsh(native=True, both=True)
        with self.assertRaisesRegex(ValueError, "both final and input_request"):
            execute_dsh(self.task, cfg, self.data)
        cfg = self.fake_dsh(native=True)
        self.assertEqual(execute_dsh(self.task, cfg, self.data).input_request, REQUEST)

    def test_timeout_approved_default_and_normal_failure_retry(self):
        self.submit(default="默认蓝")
        self.ask()
        deadline = datetime.fromisoformat(self.wait["expires_at"])
        with patch("tb.step_input._now", return_value=deadline):
            with self.assertRaisesRegex(ValueError, "到期"):
                step_input.coordinate(self.data, self.plan, answer_id=self.wait["id"], content="迟到")
        resumed = store.claim_next(None, "new", self.data)
        self.assertIn("默认蓝", build_execution_prompt(resumed))
        self.assertEqual(resumed["input_context"][0]["source"], "system_default")
        store.fail_task(resumed["id"], "actual failure", self.data, attempt_id=resumed["attempt_id"])
        pipeline.on_task_settled(resumed["id"], self.data)
        self.assertEqual(pipeline.load_pipeline(self.plan, self.data)["status"], "blocked")
        pipeline.retry_pipeline(self.plan, self.data, queue="low")
        retry = store.claim_next(None, "retry", self.data)
        self.assertNotEqual(retry["attempt_id"], resumed["attempt_id"])
        self.assertEqual(retry["tier"], "low")
        self.assertEqual(retry["input_context"], resumed["input_context"])
        self.assertEqual(len(self.records()), 2)

    def test_timeout_without_default_uses_labelled_assumption_and_keeps_graph_running(self):
        self.submit(independent=True)
        self.ask()
        self.assertEqual(pipeline.load_pipeline(self.plan, self.data)["status"], "running")
        other = self.independent or store.claim_next(None, "other", self.data)
        self.assertEqual(other["step_id"], "c")
        self.finish(other, ExecutionResult("independent output", "dsh"))
        child = store.claim_next(None, "other", self.data)
        self.assertEqual(child["step_id"], "d")
        self.finish(child, ExecutionResult("independent child output", "dsh"))
        self.assertEqual(pipeline.load_pipeline(self.plan, self.data)["status"], "waiting_input")
        with patch("tb.step_input._now", return_value=datetime.fromisoformat(self.wait["expires_at"]) + timedelta(seconds=1)):
            step_input.coordinate(self.data, self.plan)
        self.assertEqual({row["status"] for row in self.records()}, {"consumed"})
        task = store.find_task(self.task["id"], self.data)
        self.assertEqual(task["status"], "pending")
        self.assertEqual(task["input_context"][0]["source"], "assumption")
        self.assertIn("【假设】", task["input_context"][0]["answer"])
        self.assertIn("source=assumption", build_execution_prompt(task))
        self.assertEqual(pipeline.load_pipeline(self.plan, self.data)["status"], "running")
        resumed = store.claim_next(None, "other", self.data)
        self.assertEqual(resumed["id"], self.task["id"])
        self.assertNotEqual(self.answer(self.wait["id"]).returncode, 0)

    def test_cancel_closes_question_and_legacy_retry_cannot_bypass_wait(self):
        self.submit()
        self.ask()
        with self.assertRaisesRegex(ValueError, "needs_input"):
            store.requeue_task(self.task["id"], self.data)
        store.cancel_task(self.task["id"], self.data)
        self.assertEqual(self.records()[0]["status"], "expired")
        report = pipeline.load_pipeline(self.plan, self.data)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["steps"][0]["status"], "canceled")
        self.assertNotIn("input_wait", store.find_task(self.task["id"], self.data))
        self.assertNotEqual(self.answer(self.wait["id"]).returncode, 0)

    def test_repeated_gap_and_tool_side_effects_are_not_automatically_replayed(self):
        self.submit()
        q = self.ask()
        self.assertEqual(self.answer(q).returncode, 0)
        resumed = store.claim_next(None, "new", self.data)
        self.assertEqual(self.finish(resumed, ExecutionResult("", "dsh", input_request=REQUEST)), "input_blocked")
        self.assertEqual(len(self.records()), 2)
        self.submit()
        self.assertEqual(self.finish(self.task, ExecutionResult("", "dsh", tool_calls=1, input_request=REQUEST)), "input_blocked")
        self.assertFalse(self.records())

    def test_recovers_interrupted_park_and_rejects_oversized_answer(self):
        self.submit()
        task_id = self.task["id"]
        original_move = step_input._move_task

        def interrupt_after_destination(task, status, data_dir):
            old = Path(task["_path"])
            body = old.read_bytes()
            original_move(task, status, data_dir)
            old.write_bytes(body)  # emulate the old file surviving publication
            raise OSError("interrupted before question append")

        with patch("tb.step_input._move_task", side_effect=interrupt_after_destination):
            with self.assertRaisesRegex(OSError, "interrupted"):
                worker._finish_execution(self.task, ExecutionResult("", "dsh", input_request=REQUEST), self.data)
        with self.assertRaises(store.TaskStateConflict):
            store.finish_task(task_id, "stale final", self.data, attempt_id=self.task["attempt_id"])
        wait = store.find_task(task_id, self.data)["input_wait"]
        self.assertIsNone(store.claim_next(None, "other", self.data))
        self.assertEqual(self.records()[0]["id"], wait["id"])
        over = self.answer(wait["id"], "x" * (step_input.MAX_ANSWER + 1))
        self.assertNotEqual(over.returncode, 0)
        self.assertEqual(self.records()[0]["status"], "open")
        response = self.answer(wait["id"])
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertIsNotNone(store.claim_next(None, "after recovery", self.data))
        self.assertIsNone(store.claim_next(None, "no duplicate", self.data))

    def test_old_step_does_not_auto_enable_and_regular_result_unchanged(self):
        self.submit(enabled=False)
        self.assertNotIn("input_request", build_execution_prompt(self.task))
        with self.assertRaisesRegex(ValueError, "not enabled"):
            worker._finish_execution(self.task, ExecutionResult("", "dsh", input_request=REQUEST), self.data)
        self.assertEqual(self.finish(self.task, ExecutionResult("回答后继续", "dsh")), "done")
