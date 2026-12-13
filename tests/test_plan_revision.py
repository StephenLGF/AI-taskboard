import json
import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tb import supplements
from tb.config import DEFAULT_CONFIG, save_config
from tb.pipeline import load_pipeline, on_task_settled, submit_pipeline
from tb.plan_revision import (
    format_context,
    format_revision,
    revise_pipeline,
    revision_context,
)
from tb.store import claim_next, find_task, finish_task, iter_tasks


def step(step_id, needs=None, mode="read", queue="low", prompt=None):
    accept = (
        {"type": "command", "argv": [sys.executable, "-c", "pass"]}
        if mode == "write"
        else {"type": "fields", "fields": ["summary"]}
    )
    return {
        "id": step_id,
        "title": step_id,
        "prompt": prompt or f"{'只读任务；不要修改文件或外部状态。' if mode == 'read' else '仅在获准的工作目录和下述范围内操作。'} {step_id}",
        "queue": queue,
        "needs": needs or [],
        "mode": mode,
        "accept": accept,
    }


def base_steps():
    return [
        step("scan"),
        step("patch", ["scan"], mode="write", queue="mid"),
        step("docs-mac", ["patch"], mode="write"),
        step("docs-linux", ["docs-mac"], mode="write"),
        step("verify", ["docs-linux"]),
    ]


class RevisionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="tb-revision-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg["auto_start_workers"] = False
        save_config(cfg, self.data / "config.yaml")

    def submit(self, steps=None):
        return submit_pipeline(
            {"title": "Revision demo", "workspace": str(self.workspace), "steps": steps or base_steps()},
            self.data,
        )

    def settle(self, pipeline_id, step_id):
        current = next(item for item in load_pipeline(pipeline_id, self.data)["steps"] if item["id"] == step_id)
        task = find_task(str(current["task_id"]), self.data)
        claimed = claim_next(current["tier"], "test", self.data)
        self.assertEqual(claimed["id"], task["id"])
        finish_task(claimed["id"], '{"summary":"done"}', self.data, attempt_id=claimed["attempt_id"])
        on_task_settled(claimed["id"], self.data)

    def note(self, pipeline_id, content, record_id="sup-merge", step_id=None):
        return supplements.append(
            self.data / "supplements" / pipeline_id, pipeline_id,
            step_id=step_id, kind="note", content=content, status="answered", id=record_id,
        )

    def merge_candidate(self, **overrides):
        value = {
            "reason": "补充信息要求把两节说明合并为一份跨平台文档",
            "base_revision": 0,
            "merges": [{
                "from": ["docs-mac", "docs-linux"], "into": "docs",
                "reason": "两节合并为跨平台文档",
            }],
            "steps": [
                {"id": "scan"},
                {"id": "patch"},
                {
                    "id": "docs", "title": "跨平台文档",
                    "prompt": "仅在获准的工作目录和下述范围内操作。写一份跨平台文档。",
                    "queue": "mid", "needs": ["scan", "patch"], "mode": "write",
                    "accept": {"type": "command", "argv": [sys.executable, "-c", "pass"]},
                },
                {"id": "verify", "needs": ["scan", "patch", "docs"]},
            ],
        }
        value.update(overrides)
        return value

    def test_preview_merges_two_remaining_steps_and_keeps_done_steps(self):
        pipeline = self.submit()
        self.settle(pipeline["id"], "scan")
        self.settle(pipeline["id"], "patch")
        self.note(pipeline["id"], "把 macOS 和 Linux 的说明合并成一份跨平台文档。")

        before = load_pipeline(pipeline["id"], self.data)
        result = revise_pipeline(pipeline["id"], self.merge_candidate(), self.data)
        self.assertFalse(result["applied"])
        self.assertEqual(result["revision"], 1)
        self.assertEqual([item["id"] for item in result["plan"]["steps"]],
                         ["scan", "patch", "docs", "verify"])
        self.assertEqual([item["status"] for item in result["plan"]["steps"]],
                         ["done", "done", "waiting", "waiting"])
        self.assertEqual(result["diff"]["merges"][0]["from"], ["docs-mac", "docs-linux"])
        self.assertEqual(result["diff"]["merges"][0]["into"], "docs")
        self.assertIn("docs-mac", [item["id"] for item in result["diff"]["removed"]])
        self.assertIn("verify", [item["id"] for item in result["diff"]["modified"]])
        text = format_revision(result)
        self.assertIn("增量修订", text)
        self.assertIn("合并", text)
        self.assertIn("冻结保留", text)
        # Preview must not mutate the live plan or consume the channel record.
        again = load_pipeline(pipeline["id"], self.data)
        self.assertEqual(again, before)
        self.assertEqual(supplements.list(self.data / "supplements" / pipeline["id"], plan_id=pipeline["id"])[0]["status"], "answered")

    def test_apply_replaces_pending_tasks_and_marks_supplement_consumed(self):
        pipeline = self.submit()
        self.settle(pipeline["id"], "scan")
        self.settle(pipeline["id"], "patch")
        self.note(pipeline["id"], "把 macOS 和 Linux 的说明合并成一份跨平台文档。")

        result = revise_pipeline(pipeline["id"], self.merge_candidate(), self.data, apply=True)
        self.assertTrue(result["applied"])
        plan = load_pipeline(pipeline["id"], self.data)
        self.assertEqual(plan["revision"], 1)
        self.assertEqual(plan["revision_inputs"], ["sup-merge"])
        self.assertEqual([item["id"] for item in plan["steps"]],
                         ["scan", "patch", "docs", "verify"])
        self.assertEqual([item["status"] for item in plan["steps"]],
                         ["done", "done", "queued", "waiting"])
        self.assertNotIn("docs-mac", {item["id"] for item in plan["steps"]})
        self.assertNotIn("docs-linux", {item["id"] for item in plan["steps"]})
        self.assertEqual(Path(result["artifact"]).exists(), True)
        artifact = json.loads(Path(result["artifact"]).read_text(encoding="utf-8"))
        self.assertEqual(artifact["revision"], 1)
        self.assertEqual(artifact["base_revision"], 0)
        self.assertEqual(artifact["plan"]["revision"], 1)
        self.assertEqual(artifact["diff"]["merges"][0]["into"], "docs")
        records = supplements.list(self.data / "supplements" / pipeline["id"], plan_id=pipeline["id"])
        self.assertEqual(records[0]["status"], "consumed")
        # Deleting the removed steps also removed their pending queue files.
        remaining = {task.get("step_id"): task["status"] for task in iter_tasks(self.data)
                     if task.get("pipeline_id") == pipeline["id"]}
        self.assertEqual(remaining["scan"], "done")
        self.assertEqual(remaining["patch"], "done")
        self.assertEqual(remaining["docs"], "pending")
        self.assertNotIn("docs-mac", remaining)
        self.assertNotIn("docs-linux", remaining)

    def test_done_and_consumed_steps_cannot_be_changed_or_deleted(self):
        pipeline = self.submit()
        self.settle(pipeline["id"], "scan")
        candidate = self.merge_candidate()
        candidate["steps"][0] = {"id": "scan", "prompt": "只读任务；改写已完成步骤"}
        with self.assertRaisesRegex(ValueError, "已完成"):
            revise_pipeline(pipeline["id"], candidate, self.data)
        candidate = self.merge_candidate()
        candidate["steps"] = [item for item in candidate["steps"] if item["id"] != "scan"]
        with self.assertRaisesRegex(ValueError, "不能删除"):
            revise_pipeline(pipeline["id"], candidate, self.data)

    def test_consumed_and_running_step_is_frozen(self):
        pipeline = self.submit()
        self.settle(pipeline["id"], "scan")
        self.settle(pipeline["id"], "patch")
        self.note(pipeline["id"], "只给 docs-mac 的补充", record_id="sup-step", step_id="docs-mac")
        # Claiming docs-mac consumes the step-scoped note and leaves a live task.
        task = next(item for item in load_pipeline(pipeline["id"], self.data)["steps"]
                    if item["id"] == "docs-mac")
        claimed = claim_next(task["tier"], "test", self.data)
        self.assertIn("sup-step", {item["id"] for item in claimed["supplement_context"]})
        candidate = self.merge_candidate()
        candidate["steps"][2] = {"id": "docs-mac", "title": "changed"}
        with self.assertRaisesRegex(ValueError, "已消费"):
            revise_pipeline(pipeline["id"], candidate, self.data)
        with self.assertRaisesRegex(ValueError, "执行中"):
            revise_pipeline(pipeline["id"], self.merge_candidate(), self.data, apply=True)

    def test_user_confirmed_step_cannot_be_deleted(self):
        pipeline = self.submit()
        self.note(pipeline["id"], "回答绑定 docs-mac", record_id="sup-q", step_id="docs-mac")
        # An answered question is the durable user confirmation for its step.
        supplements.append(
            self.data / "supplements" / pipeline["id"], pipeline["id"],
            step_id="docs-mac", kind="question", content="是否保留 docs-mac？",
            status="answered", id="q-docs",
        )
        candidate = self.merge_candidate()
        candidate["steps"] = [item for item in candidate["steps"] if item["id"] != "docs-mac"]
        candidate["steps"] = [
            {"id": "scan"}, {"id": "patch"},
            {"id": "docs", "title": "docs", "prompt": "仅在获准的工作目录和下述范围内操作。写文档。",
             "queue": "mid", "needs": ["scan", "patch"], "mode": "write",
             "accept": {"type": "command", "argv": [sys.executable, "-c", "pass"]}},
            {"id": "verify", "needs": ["scan", "patch", "docs"]},
        ]
        with self.assertRaisesRegex(ValueError, "用户已确认"):
            revise_pipeline(pipeline["id"], candidate, self.data)

    def test_declared_confirmation_persists_and_blocks_later_delete(self):
        pipeline = self.submit()
        candidate = {"reason": "用户确认 docs-mac", "base_revision": 0,
                     "confirmed_steps": ["docs-mac"],
                     "steps": [{"id": item["id"]} for item in base_steps()]}
        revise_pipeline(pipeline["id"], candidate, self.data, apply=True)
        plan = load_pipeline(pipeline["id"], self.data)
        self.assertEqual(plan["confirmed_steps"], ["docs-mac"])
        again = self.merge_candidate(base_revision=1)
        with self.assertRaisesRegex(ValueError, "用户已确认"):
            revise_pipeline(pipeline["id"], again, self.data)

    def test_write_must_cover_every_prior_step_while_reads_may_parallel(self):
        pipeline = self.submit([step("r1"), step("r2"), step("w", ["r1"], mode="write")])
        valid = {"reason": "x", "steps": [{"id": "r1"}, {"id": "r2"}, {"id": "w"}]}
        valid["steps"][2]["needs"] = ["r1", "r2"]
        revise_pipeline(pipeline["id"], valid, self.data)
        bad = {"reason": "x", "steps": [{"id": "r1"}, {"id": "r2"}, {"id": "w"}]}
        bad["steps"][2]["needs"] = []
        with self.assertRaisesRegex(ValueError, "覆盖此前所有步骤"):
            revise_pipeline(pipeline["id"], bad, self.data)
        with self.assertRaisesRegex(ValueError, "此前步骤"):
            revise_pipeline(pipeline["id"], {"steps": [{"id": "r1"}, {"id": "r2", "needs": ["r1", "missing"]}]}, self.data)
        with self.assertRaisesRegex(ValueError, "1–16"):
            revise_pipeline(pipeline["id"], {"steps": [step(f"s{i}") for i in range(17)]}, self.data)
        with self.assertRaisesRegex(ValueError, "command"):
            revise_pipeline(pipeline["id"], {"steps": [{"id": "r1", "accept": {"type": "command", "argv": ["x"]}}]}, self.data)
        with self.assertRaisesRegex(ValueError, "未依赖该 write"):
            revise_pipeline(pipeline["id"], {
                "steps": [
                    step("w", mode="write"),
                    step("r"),
                ]
            }, self.data)

    def test_base_revision_and_old_plan_without_mode_still_work(self):
        old = self.submit([
            step("scan", prompt="只读任务；不要修改文件或外部状态。scan"),
            step("patch", ["scan"], mode="write", prompt="仅在获准的工作目录和下述范围内操作。patch"),
        ])
        context = revision_context(old["id"], self.data)
        self.assertEqual(context["protected_steps"], [])
        self.assertEqual([item["id"] for item in context["remaining_steps"]], ["scan", "patch"])
        self.assertIn("增量修订", format_context(context))
        candidate = {"base_revision": 0, "steps": [{"id": "scan"}, {"id": "patch"}]}
        revise_pipeline(old["id"], candidate, self.data)
        with self.assertRaisesRegex(ValueError, "基线已变化"):
            revise_pipeline(old["id"], {"base_revision": 9, "steps": [{"id": "scan"}, {"id": "patch"}]}, self.data)


if __name__ == "__main__":
    unittest.main()
