from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from tb import guardrails, pipeline, step_input, store, supplements, worker
from tb.dsh import ExecutionResult
from tb.task_policy import build_execution_prompt

REQUEST = {"field": "label", "question": "要使用哪个标签？", "reason": "产物需要标签", "expected_answer": "一个标签"}


class GuardrailTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.workspace = self.data / "ws"
        self.workspace.mkdir()
        (self.data / "config.yaml").write_text("auto_start_workers: false\n")

    def submit(self, count: int = 1):
        steps = [
            {
                "id": step_id,
                "title": step_id,
                "prompt": f"生成 {step_id} 的结果。",
                "input_enabled": True,
                "accept": {"type": "contains", "value": "ok"},
            }
            for step_id in ("a", "b", "c", "d")[:count]
        ]
        self.plan = pipeline.submit_pipeline({"title": "guardrails", "workspace": str(self.workspace), "steps": steps}, self.data)["id"]

    def finish(self, task, result):
        state = worker._finish_execution(task, result, self.data)
        pipeline.on_task_settled(task["id"], self.data)
        return state

    def ask(self, task, request):
        self.assertEqual(self.finish(task, ExecutionResult("", "dsh", input_request=request)), "needs_input")
        return store.find_task(task["id"], self.data)["input_wait"]

    def answer(self, question_id, content="ok"):
        step_input.coordinate(self.data, self.plan, answer_id=question_id, content=content)

    def claim(self):
        return store.claim_next(None, "guardrail-test", self.data)

    def records(self):
        return supplements.list(self.data / "supplements" / self.plan)

    def questions(self):
        return [row for row in self.records() if row["kind"] == "question"]

    def test_default_wait_timeout_is_ten_minutes(self):
        self.submit()
        fixed = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with patch("tb.step_input._now", return_value=fixed):
            wait = self.ask(store.claim_next(None, "guardrail-test", self.data), REQUEST)
        self.assertEqual(wait["expires_at"], (fixed + timedelta(minutes=10)).isoformat())
        self.assertEqual(guardrails.WAIT_TIMEOUT_MINUTES, 10)
        self.assertEqual(step_input.WAIT_TIME, timedelta(minutes=10))

    def test_per_step_question_limit_is_three(self):
        self.submit()
        task = self.claim()
        for index in range(3):
            request = {**REQUEST, "field": f"label-{index}", "question": f"第 {index + 1} 个标签？"}
            wait = self.ask(task, request)
            self.answer(wait["id"])
            task = self.claim()
            self.assertIsNotNone(task)
        state = self.finish(
            task,
            ExecutionResult("", "dsh", input_request={**REQUEST, "field": "label-3", "question": "第 4 个标签？"}),
        )
        self.assertEqual(state, "input_blocked")
        self.assertEqual(len(self.questions()), 3)
        self.assertIn("轮次上限", store.find_task(task["id"], self.data)["error"])

    def test_per_plan_question_limit_is_ten(self):
        self.submit(count=4)
        tasks = [self.claim() for _ in range(4)]
        for task in tasks[:3]:
            for index in range(3):
                request = {
                    **REQUEST,
                    "field": f"{task['step_id']}-{index}",
                    "question": f"{task['step_id']} 的第 {index + 1} 个问题？",
                }
                wait = self.ask(task, request)
                self.answer(wait["id"])
                task = self.claim()
                self.assertIsNotNone(task)
            self.assertEqual(self.finish(task, ExecutionResult("ok", "dsh")), "done")
        special = tasks[3]
        wait = self.ask(special, {**REQUEST, "field": "d-0", "question": "d 的第一个问题？"})
        self.answer(wait["id"])
        special = self.claim()
        self.assertIsNotNone(special)
        state = self.finish(
            special,
            ExecutionResult("", "dsh", input_request={**REQUEST, "field": "d-1", "question": "d 的第二个问题？"}),
        )
        self.assertEqual(state, "input_blocked")
        self.assertEqual(len(self.questions()), guardrails.MAX_QUESTIONS_PER_PLAN)
        self.assertIn("轮次上限", store.find_task(special["id"], self.data)["error"])

    def test_duplicate_question_is_deduped_by_content_hash(self):
        self.submit()
        task = self.claim()
        first = self.ask(task, REQUEST)
        self.answer(first["id"])
        task = self.claim()
        second = self.ask(task, {**REQUEST, "field": "other", "question": "另一个问题？"})
        self.answer(second["id"])
        task = self.claim()
        variant = {**REQUEST, "field": " Label ", "question": "  要使用哪个标签？  "}
        state = self.finish(task, ExecutionResult("", "dsh", input_request=variant))
        self.assertEqual(state, "input_blocked")
        self.assertEqual(len(self.questions()), 2)
        self.assertIn("same content hash", store.find_task(task["id"], self.data)["error"])
        self.assertEqual(guardrails.content_hash(REQUEST), guardrails.content_hash(variant))

    def test_unanswered_question_uses_labelled_assumption(self):
        self.submit()
        task = self.claim()
        wait = self.ask(task, REQUEST)
        with patch("tb.step_input._now", return_value=datetime.fromisoformat(wait["expires_at"]) + timedelta(seconds=1)):
            step_input.coordinate(self.data, self.plan)
        task = store.find_task(task["id"], self.data)
        self.assertEqual(task["status"], "pending")
        item = task["input_context"][0]
        self.assertEqual(item["source"], "assumption")
        self.assertIn("【假设】", item["answer"])
        self.assertIn("source=assumption", build_execution_prompt(task))
        self.assertEqual({row["status"] for row in self.records()}, {"consumed"})
        self.assertNotEqual(pipeline.load_pipeline(self.plan, self.data)["status"], "blocked")

    def test_sensitive_fields_are_redacted_before_persist(self):
        self.submit()
        task = self.claim()
        wait = self.ask(task, {**REQUEST, "reason": "需要 token=abc123 才能继续"})
        raw_path = self.data / "supplements" / self.plan / "supplement.jsonl"
        raw = raw_path.read_text(encoding="utf-8")
        self.assertNotIn("abc123", raw)
        self.assertIn("[REDACTED]", raw)
        self.assertNotIn("abc123", json.dumps(store.find_task(task["id"], self.data), ensure_ascii=False))
        self.answer(wait["id"], "password=answer-secret")
        raw = raw_path.read_text(encoding="utf-8")
        self.assertNotIn("answer-secret", raw)
        self.assertNotIn("answer-secret", json.dumps(store.find_task(task["id"], self.data), ensure_ascii=False))
        note = supplements.append(
            raw_path.parent,
            self.plan,
            kind="note",
            content="password=hunter2 api_key=sk-abcdefgh12345678",
        )
        self.assertNotIn("hunter2", note["content"])
        raw = raw_path.read_text(encoding="utf-8")
        self.assertNotIn("hunter2", raw)
        self.assertNotIn("sk-abcdefgh12345678", raw)
        self.assertIn("[REDACTED]", raw)


if __name__ == "__main__":
    unittest.main()
