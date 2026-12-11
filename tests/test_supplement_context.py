from __future__ import annotations

import json
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

from tb import pipeline, store, supplements
from tb.dsh import execute_dsh
from tb.supplement_context import watermark_path
from tb.task_policy import build_execution_prompt


class SupplementContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.workspace = self.data / "ws"
        self.workspace.mkdir()
        (self.data / "config.yaml").write_text("auto_start_workers: false\n")

    def submit(self, steps=None):
        steps = steps or [
            {"id": "a", "title": "A", "prompt": "执行 A。"},
            {"id": "b", "title": "B", "prompt": "执行 B。"},
        ]
        self.plan = pipeline.submit_pipeline({"title": "demo", "workspace": str(self.workspace), "steps": steps}, self.data)["id"]
        return self.plan

    def channel_dir(self):
        return self.data / "supplements" / self.plan

    def add(self, step_id, kind, content, *, record_id=None, status="answered"):
        return supplements.append(
            self.channel_dir(), self.plan, step_id, kind, content,
            id=record_id, status=status,
        )

    def claim(self):
        return store.claim_next(None, "test-worker", self.data)

    def finish(self, task, result="ok"):
        store.finish_task(task["id"], result, self.data)
        pipeline.on_task_settled(task["id"], self.data)

    def records(self, deduplicated=True):
        return supplements.list(self.channel_dir(), deduplicated=deduplicated)

    def watermark(self):
        return json.loads(watermark_path(self.channel_dir()).read_text(encoding="utf-8"))

    def test_step_note_only_reaches_its_step(self):
        self.submit()
        self.add("b", "note", "只给 B 的说明")
        first = self.claim()
        second = self.claim()
        by_step = {task["step_id"]: task for task in (first, second)}
        self.assertEqual([item["content"] for item in by_step["b"]["supplement_context"]],
                         ["只给 B 的说明"])
        self.assertEqual(by_step["a"]["supplement_context"], [])
        self.assertNotIn("只给 B 的说明", build_execution_prompt(by_step["a"]))
        self.assertIn("只给 B 的说明", build_execution_prompt(by_step["b"]))
        self.assertEqual(self.records()[0]["status"], "consumed")
        self.assertIsNotNone(self.records()[0]["consumed_at"])

    def test_plan_note_waits_for_all_frozen_targets_then_consumes_once(self):
        self.submit()
        self.add(None, "note", "全局说明：输出使用蓝色。")
        first = self.claim()
        self.assertEqual(first["supplement_context"][0]["content"], "全局说明：输出使用蓝色。")
        self.assertEqual(self.records()[0]["status"], "answered")
        self.assertIsNone(self.records()[0]["consumed_at"])
        second = self.claim()
        self.assertEqual(second["supplement_context"][0]["scope"], "plan")
        record = self.records()[0]
        self.assertEqual(record["status"], "consumed")
        self.assertIsNotNone(record["consumed_at"])
        entry = self.watermark()["records"][record["id"]]
        self.assertEqual(set(entry["consumed_by"]), {"a", "b"})
        self.assertEqual(entry["status"], "consumed")

    def test_retry_reuses_snapshot_and_does_not_consume_new_notes(self):
        self.submit([{"id": "a", "title": "A", "prompt": "执行 A。"}])
        self.add(None, "note", "第一次的说明")
        first = self.claim()
        self.assertIn("第一次的说明", build_execution_prompt(first))
        first_id = first["supplement_context"][0]["id"]
        first_consumed_at = next(
            row["consumed_at"] for row in self.records()
            if row["id"] == first_id
        )
        store.fail_task(first["id"], "boom", self.data)
        self.add(None, "note", "重试后才到的说明")
        store.requeue_task(first["id"], self.data)
        retry = self.claim()
        self.assertEqual(retry["supplement_context"], first["supplement_context"])
        prompt = build_execution_prompt(retry)
        self.assertIn("第一次的说明", prompt)
        self.assertNotIn("重试后才到的说明", prompt)
        snapshots = [row for row in self.records(deduplicated=False) if row["id"] == first_id]
        self.assertEqual(sum(row["status"] == "consumed" for row in snapshots), 1)
        self.assertEqual(snapshots[-1]["status"], "consumed")
        self.assertEqual(self.records()[0]["consumed_at"], first_consumed_at)

    def test_note_after_a_claimed_reaches_only_unstarted_steps(self):
        self.submit()
        first = self.claim()
        self.add(None, "note", "第一步启动后的说明")
        self.finish(first, "first done")
        second = self.claim()
        self.assertNotEqual(second["step_id"], first["step_id"])
        self.assertEqual(second["supplement_context"][0]["content"], "第一步启动后的说明")
        self.assertEqual(second["supplement_context"][0]["scope"], "plan")

    def test_answer_is_injected_but_open_question_is_not(self):
        self.submit()
        self.add("b", "question", "要哪个标签？", record_id="q-1", status="open")
        self.add("b", "answer", "蓝色", record_id="answer-q-1")
        task = self.claim()
        for _ in range(2):
            if task["step_id"] == "b":
                break
            task = self.claim()
        self.assertEqual(task["step_id"], "b")
        self.assertEqual([item["kind"] for item in task["supplement_context"]], ["answer"])
        self.assertEqual(task["supplement_context"][0]["content"], "蓝色")
        prompt = build_execution_prompt(task)
        self.assertIn("蓝色", prompt)
        self.assertNotIn("要哪个标签？", prompt)

    def test_long_note_is_excerpted_without_exceeding_prompt_budget(self):
        self.submit([{"id": "a", "title": "A", "prompt": "执行 A。"}])
        self.add(None, "note", "L" * 5000)
        task = self.claim()
        context = task["supplement_context"][0]
        self.assertTrue(context["truncated"])
        self.assertIn("已截断", context["content"])
        self.assertLessEqual(len(build_execution_prompt(task)), 4000)
        self.assertEqual(self.records()[0]["status"], "consumed")

    def test_real_executor_receives_the_frozen_note(self):
        self.submit([{"id": "a", "title": "A", "prompt": "执行 A。"}])
        self.add(None, "note", "真实执行器必须看到这条说明")
        task = self.claim()
        script = self.data / "executor.py"
        script.write_text(
            "import json, sys\n"
            "prompt = sys.stdin.read()\n"
            "assert '真实执行器必须看到这条说明' in prompt\n"
            "print(json.dumps({'type': 'final', 'text': 'note delivered'}))\n",
            encoding="utf-8",
        )
        result = execute_dsh(
            task,
            {"dsh_command": f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"},
            self.data,
        )
        self.assertEqual(result.text, "note delivered")

    def test_terminal_records_are_not_injected_or_resurrected(self):
        self.submit([{"id": "a", "title": "A", "prompt": "执行 A。"}])
        self.add("a", "note", "已经过期", record_id="note-expired")
        supplements.append(self.channel_dir(), self.plan, "a", "note", "已经过期",
                           id="note-expired", status="expired")
        self.add("a", "note", "已经消费", record_id="note-consumed")
        supplements.mark_consumed(self.channel_dir(), "note-consumed", plan_id=self.plan)
        task = self.claim()
        self.assertEqual(task["supplement_context"], [])
        states = {row["id"]: row["status"] for row in self.records()}
        self.assertEqual(states, {"note-expired": "expired", "note-consumed": "consumed"})

    def test_plan_without_a_channel_keeps_the_old_prompt_and_no_watermark(self):
        self.submit([{"id": "a", "title": "A", "prompt": "执行 A。"}])
        task = self.claim()
        self.assertEqual(task["supplement_context"], [])
        self.assertFalse(watermark_path(self.channel_dir()).exists())
        self.assertEqual(build_execution_prompt(task), build_execution_prompt({**task, "supplement_context": []}))
        self.assertNotIn("User-supplied notes", build_execution_prompt(task))

    def test_standalone_and_planning_tasks_are_untouched(self):
        standalone = store.enqueue_task("mid", "legacy", "普通任务", self.data)
        claimed = self.claim()
        self.assertEqual(claimed["id"], standalone["id"])
        self.assertNotIn("supplement_context", claimed)
        self.assertNotIn("supplement_watermark", claimed)
        planning = store.enqueue_task(
            "high", "plan", "规划任务", self.data,
            meta={"plan": {"title": "p", "steps": []}},
        )
        claimed = self.claim()
        self.assertEqual(claimed["id"], planning["id"])
        self.assertNotIn("supplement_context", claimed)

    def test_watermark_is_rebuilt_from_task_snapshot_after_crash(self):
        self.submit()
        self.add(None, "note", "崩溃后仍只消费一次")
        first = self.claim()
        self.finish(first, "A done")
        watermark_path(self.channel_dir()).unlink()
        second = self.claim()
        self.assertNotEqual(second["step_id"], first["step_id"])
        self.assertEqual(second["supplement_context"][0]["content"], "崩溃后仍只消费一次")
        record = self.records()[0]
        self.assertEqual(record["status"], "consumed")
        entry = self.watermark()["records"][record["id"]]
        self.assertEqual(set(entry["consumed_by"]), {"a", "b"})

    def test_new_step_added_later_does_not_inherit_plan_note(self):
        self.submit()
        self.add(None, "note", "只属于提交时存在的步骤")
        first = self.claim()
        self.finish(first, "first done")
        # Simulate a plan revision that appends a new ready step before the
        # second original step starts.
        doc = pipeline.load_pipeline(self.plan, self.data)
        doc["steps"].append({
            "id": "c", "title": "C", "queue": "mid", "prompt": "执行 C。",
            "needs": [], "accept": {"type": "text"}, "workspace": str(self.data),
            "timeout_seconds": None, "status": "waiting", "task_id": None,
            "artifact": None, "error": None,
        })
        store.write_task_file(self.data / "pipelines" / f"{self.plan}.json", doc)
        second = self.claim()
        self.assertNotEqual(second["step_id"], first["step_id"])
        self.assertEqual(second["supplement_context"][0]["content"], "只属于提交时存在的步骤")
        self.finish(second, "second done")
        third = self.claim()
        self.assertEqual(third["step_id"], "c")
        self.assertEqual(third["supplement_context"], [])
        self.assertNotIn("只属于提交时存在的步骤", build_execution_prompt(third))


if __name__ == "__main__":
    unittest.main()
