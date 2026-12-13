from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from tb.handoff import claim_task, submit_task
from tb.pipeline import (
    _budget_error,
    _digest,
    _settle_supervision,
    _save,
    _spawn_supervisor,
    _parent_context,
    _step_summary,
    load_pipeline,
    reconcile_allowed_failures,
    submit_pipeline,
    retry_pipeline,
)
from tb.store import fail_task, find_task


class ParentAgentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()

    def task_record(self, task_id: str) -> Path:
        for path in (self.data_dir / "tasks").rglob(f"{task_id}.json"):
            return path
        raise AssertionError(f"task record not found: {task_id}")

    def submit(self, steps: list[dict], **extra) -> dict:
        document = {
            "title": "parent",
            "goal": "给 CLI 增加 dry-run 开关",
            "workspace": str(self.workspace),
            "steps": steps,
            **extra,
        }
        with mock.patch("tb.pipeline._autostart", lambda *_args: None), mock.patch(
            "tb.worker.maybe_autostart", lambda *_args, **_kwargs: None
        ):
            return submit_pipeline(document, self.data_dir)

    def test_child_prompt_carries_goal_and_previous_summary(self) -> None:
        document = self.submit([
            {"id": "a", "title": "改 CLI", "prompt": "do a"},
            {"id": "b", "title": "补测试", "prompt": "do b", "needs": ["a"]},
        ])
        first = claim_task("mid", "parent-test", self.data_dir)
        self.assertIsNotNone(first)
        assert first is not None
        self.assertIn("【流水线目标】给 CLI 增加 dry-run 开关", first["prompt"])
        submit_task(first["id"], first["attempt_id"], "改了 cli.py 增加 dry-run 参数", None, self.data_dir)

        saved = load_pipeline(document["id"], self.data_dir)
        child = find_task(saved["steps"][1]["task_id"], self.data_dir)
        self.assertIsNotNone(child)
        assert child is not None
        prompt = child["prompt"]
        self.assertIn("【流水线目标】给 CLI 增加 dry-run 开关", prompt)
        self.assertIn("【已完成】", prompt)
        self.assertIn("a: 改了 cli.py 增加 dry-run 参数", prompt)
        self.assertIn("【本步边界】", prompt)
        # The parent must not grow with artifacts: the child never receives the
        # previous artifact body, only its bounded one-line summary.
        self.assertLess(len(prompt), 4000)

    def test_step_summary_prefers_json_and_truncates(self) -> None:
        self.assertEqual(
            _step_summary('{"summary": "只改了 pipeline.py", "detail": "x"}'),
            "只改了 pipeline.py",
        )
        long_text = "\n".join(["第一行", "第二行", "第三行", "第四行"] + ["填" * 400])
        summary = _step_summary(long_text)
        self.assertTrue(summary.startswith("第一行 第二行 第三行"))
        self.assertLessEqual(len(summary), 300)

    def test_digest_keeps_only_recent_bounded_items(self) -> None:
        steps = [
            {"id": f"s{i}", "title": f"步骤{i}", "status": "done", "summary": "x" * 500}
            for i in range(20)
        ]
        digest = _digest({"steps": steps})
        self.assertEqual(len(digest), 12)
        self.assertEqual(digest[-1]["id"], "s19")
        self.assertLessEqual(len(digest[0]["summary"]), 300)

    def test_parent_context_skips_undone_steps(self) -> None:
        pipeline = {
            "title": "t",
            "goal": "目标",
            "steps": [
                {"id": "a", "title": "A", "status": "done", "summary": "完成了 A"},
                {"id": "b", "title": "B", "status": "b", "summary": "不该出现"},
            ],
        }
        context = _parent_context(pipeline, {"id": "c", "title": "C"})
        self.assertIn("a: 完成了 A", context)
        self.assertNotIn("不该出现", context)

    def test_tool_budget_stops_an_overrunning_step(self) -> None:
        # DSH run metadata carries the tool-call count; external submissions do not.
        used, error = _budget_error({"max_step_tool_calls": 60}, {"execution": {"tool_calls": 61}})
        self.assertEqual(used, 61)
        self.assertEqual(error, "超出工具调用预算: 61 > 60，任务已截停")

    def test_budget_disabled_when_zero(self) -> None:
        used, error = _budget_error({"max_step_tool_calls": 0}, {"execution": {"tool_calls": 200}})
        self.assertEqual(used, 200)
        self.assertIsNone(error)

    def test_budget_default_and_missing_metadata(self) -> None:
        used, error = _budget_error({}, {"execution": {"tool_calls": 40}})
        self.assertEqual(used, 40)
        self.assertIsNone(error)
        self.assertEqual(_budget_error({}, {}), (None, None))

    def test_upstream_changed_files_are_in_the_child_prompt(self) -> None:
        document = self.submit([
            {"id": "a", "title": "改 CLI", "prompt": "do a"},
            {"id": "b", "title": "补测试", "prompt": "do b", "needs": ["a"]},
        ])
        first = claim_task("mid", "parent-test", self.data_dir)
        assert first is not None
        # A settled step's recorded delta is what the child needs, not a repo hunt.
        self.workspace.joinpath("cli.py").write_text("x = 1\n", encoding="utf-8")
        with mock.patch("tb.worker.maybe_autostart", lambda *_args, **_kwargs: None):
            submit_task(first["id"], first["attempt_id"], "改了 cli.py", None, self.data_dir)
        saved = load_pipeline(document["id"], self.data_dir)
        child = find_task(saved["steps"][1]["task_id"], self.data_dir)
        assert child is not None
        self.assertIn("改动文件（先读这些，不要全仓搜索）：cli.py", child["prompt"])

    def test_step_meta_carries_the_tool_budget_for_the_worker(self) -> None:
        document = self.submit([{"id": "a", "title": "改 CLI", "prompt": "do a"}])
        saved = load_pipeline(document["id"], self.data_dir)
        task = find_task(saved["steps"][0]["task_id"], self.data_dir)
        assert task is not None
        self.assertEqual(task.get("max_tool_calls"), 200)

    def test_allowed_failure_preserves_error_and_releases_following_steps(self) -> None:
        document = self.submit([
            {"id": "optional", "title": "optional", "tier": "low", "prompt": "try", "allow_failure": True},
            {"id": "independent", "title": "independent", "tier": "mid", "prompt": "run separately"},
            {"id": "summary", "title": "summary", "tier": "high", "prompt": "summarize",
             "needs": ["optional", "independent"]},
        ], accept={"type": "command", "argv": ["python3", "-c", "print('gate ran')"]})
        optional = claim_task("low", "parent-test", self.data_dir)
        self.assertTrue(optional["allow_failure"])
        fail_task(optional["id"], "fixture failure", self.data_dir, attempt_id=optional["attempt_id"])
        from tb.pipeline import on_task_settled

        with mock.patch("tb.pipeline._autostart"):
            on_task_settled(optional["id"], self.data_dir)
            mid = load_pipeline(document["id"], self.data_dir)
            self.assertEqual(mid["status"], "running")
            self.assertEqual(mid["steps"][2]["status"], "waiting")
            mid["status"] = "blocked"
            _save(mid, self.data_dir)
            reconcile_allowed_failures(document["id"], self.data_dir)
            self.assertEqual(load_pipeline(document["id"], self.data_dir)["status"], "running")
            independent = claim_task("mid", "parent-test", self.data_dir)
            submit_task(independent["id"], independent["attempt_id"], "independent passed", None, self.data_dir)
            summary = claim_task("high", "parent-test", self.data_dir)
            self.assertIn("允许失败，无已验收产物", summary["prompt"])
            submit_task(summary["id"], summary["attempt_id"], "summary ready", None, self.data_dir)
            saved = load_pipeline(document["id"], self.data_dir)
            self.assertEqual(saved["status"], "done")
            self.assertEqual(saved["gate"]["status"], "passed")
            self.assertEqual(saved["steps"][0]["status"], "failed")
            self.assertEqual(saved["steps"][0]["error"], "fixture failure")
            retried = retry_pipeline(document["id"], self.data_dir)
            self.assertEqual(retried["status"], "running")
            self.assertIsNone(retried["gate"])
            self.assertEqual([s["status"] for s in retried["steps"]], ["queued", "done", "done"])

    def test_supervisor_is_spawned_once_and_records_drift(self) -> None:
        document = self.submit(
            [{"id": "a", "title": "改 CLI", "prompt": "do a"}], supervise=True, supervise_tier="low"
        )
        first = claim_task("mid", "parent-test", self.data_dir)
        assert first is not None
        autostarted = []

        def check_queue_unlocked(tier, data_dir):
            import fcntl

            with (data_dir / ".lock").open("r+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            autostarted.append(tier)

        with mock.patch("tb.worker.maybe_autostart", check_queue_unlocked):
            submit_task(first["id"], first["attempt_id"], "改了 docs/zero.md", None, self.data_dir)
        self.assertEqual(autostarted, ["low"])
        saved = load_pipeline(document["id"], self.data_dir)
        step = saved["steps"][0]
        judgement = step["supervision"][-1]
        self.assertEqual(judgement["status"], "pending")
        judge_task = find_task(judgement["task_id"], self.data_dir)
        assert judge_task is not None
        self.assertEqual(judge_task["tier"], "low")
        self.assertEqual(judge_task["supervise_of"]["step_id"], "a")

        # A second settle for the same attempt must not spawn another judge.
        self.assertIsNone(_spawn_supervisor(saved, step, find_task(first["id"], self.data_dir), self.data_dir))

        _settle_supervision(
            {
                "id": judge_task["id"],
                "status": "done",
                "result": '{"结论":"off_track","摘要":"改的是与目标无关的文档"}',
                "supervise_of": judge_task["supervise_of"],
            },
            self.data_dir,
        )
        saved = load_pipeline(document["id"], self.data_dir)
        self.assertEqual(saved["steps"][0]["supervision"][-1]["conclusion"], "off_track")
        self.assertEqual(saved["drift"][-1]["step"], "a")
        self.assertIn("与目标无关", saved["drift"][-1]["note"])

    def test_pipeline_show_reports_supervision_and_drift(self) -> None:
        from tb.pipeline import format_pipeline

        pipeline = {
            "id": "pl-test",
            "title": "t",
            "goal": "目标",
            "status": "done",
            "max_step_tool_calls": 120,
            "steps": [{
                "id": "a",
                "title": "A",
                "status": "done",
                "tool_calls": 5,
                "summary": "改了 cli.py",
                "supervision": [{"conclusion": "off_track", "summary": "改的是无关文档"}],
            }],
            "drift": [{"step": "a", "note": "改的是无关文档"}],
        }
        text = format_pipeline(pipeline, self.data_dir)
        self.assertIn("监督: off_track — 改的是无关文档", text)
        self.assertIn("偏离提示: 1 条", text)
        self.assertIn("工具调用: 5/120", text)


    def test_accepted_step_survives_a_tool_budget_overrun(self) -> None:
        # A finished, independently accepted result is not waste: the budget is
        # a live guard, so an overrun on a step that already passed 验收 stays
        # visible as tool_calls/budget instead of being failed retroactively.
        from tb.pipeline import on_task_settled
        from tb.store import finish_task

        document = self.submit(
            [{"id": "a", "title": "只读核查", "prompt": "do a",
              "accept": {"type": "fields", "fields": ["verdicts"]}}],
            max_step_tool_calls=4,
        )
        first = claim_task("mid", "parent-test", self.data_dir)
        assert first is not None
        finish_task(
            first["id"],
            '{"verdicts": ["H-1 待处理"]}',
            self.data_dir,
            attempt_id=first["attempt_id"],
            execution={"executor": "dsh", "tool_calls": 9},
        )
        with mock.patch("tb.worker.maybe_autostart", lambda *_args, **_kwargs: None):
            on_task_settled(first["id"], self.data_dir, autostart=False)

        saved = load_pipeline(document["id"], self.data_dir)
        step = saved["steps"][0]
        self.assertEqual(step["status"], "done")
        self.assertIsNone(step["error"])
        self.assertEqual(step["tool_calls"], 9)

    def test_over_budget_step_without_acceptance_still_fails(self) -> None:
        from tb.pipeline import on_task_settled
        from tb.store import finish_task

        document = self.submit(
            [{"id": "a", "title": "只读核查", "prompt": "do a",
              "accept": {"type": "fields", "fields": ["verdicts"]}}],
            max_step_tool_calls=4,
        )
        first = claim_task("mid", "parent-test", self.data_dir)
        assert first is not None
        finish_task(
            first["id"],
            "not json at all",
            self.data_dir,
            attempt_id=first["attempt_id"],
            execution={"executor": "dsh", "tool_calls": 9},
        )
        with mock.patch("tb.worker.maybe_autostart", lambda *_args, **_kwargs: None):
            on_task_settled(first["id"], self.data_dir, autostart=False)

        saved = load_pipeline(document["id"], self.data_dir)
        step = saved["steps"][0]
        # The rejection feedback is what the retry needs; the overrun stays on
        # tool_calls instead of masking the acceptance error.
        self.assertEqual(step["status"], "rejected")
        self.assertNotEqual(step["error"], "超出工具调用预算: 9 > 4，任务已截停")
        self.assertEqual(step["tool_calls"], 9)


if __name__ == "__main__":
    unittest.main()
