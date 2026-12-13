from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from tb.pipeline import submit_pipeline


def step(step_id: str, title: str, prompt: str, items: list[str] | None = None) -> dict:
    value = {
        "id": step_id,
        "title": title,
        "prompt": prompt,
        "tier": "mid",
        "mode": "read",
        "accept": {"type": "fields", "fields": ["summary"]},
    }
    if items is not None:
        value["items"] = items
    return value


class PipelineItemScopeTests(unittest.TestCase):
    """Regressions through the real pipeline compile/submit entry point."""

    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix="tb-item-scope-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.data_dir = self.root / "data"

    def submit(self, steps: list[dict], title: str = "审查记录") -> dict:
        document = {
            "title": title,
            "workspace": str(self.workspace),
            "steps": steps,
        }
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            return submit_pipeline(document, self.data_dir)

    def test_one_declared_item_still_rejects_prompt_demanding_181(self) -> None:
        with self.assertRaisesRegex(ValueError, r"181 个条目"):
            self.submit([
                step(
                    "one",
                    "单条审查",
                    "只读任务；必须处理 181 项，一条不落。",
                    items=["record-1"],
                )
            ])

    def test_declared_items_do_not_mask_an_unbounded_each_record_demand(self) -> None:
        with self.assertRaisesRegex(ValueError, r"只声明了 1 项"):
            self.submit([
                step(
                    "one",
                    "单条审查",
                    "只读任务；逐条审查每条记录，不要遗漏。",
                    items=["record-1"],
                )
            ])

    def test_each_item_work_scoped_to_this_steps_items_is_allowed(self) -> None:
        pipeline = self.submit([
            step(
                "one",
                "单条审查",
                "只读任务；逐条处理本步 items，禁止扩展到其他条目。",
                items=["record-1"],
            )
        ])
        compiled = pipeline["steps"][0]

        self.assertEqual(compiled["items"], ["record-1"])
        self.assertIn("本步范围（共 1 项", compiled["prompt"])
        self.assertIn("record-1", compiled["prompt"])
        self.assertIn("（1 项）", compiled["title"])

    def test_total_mentioned_only_as_background_is_allowed(self) -> None:
        pipeline = self.submit([
            step(
                "one",
                "单条审查",
                "背景：全库共 181 条漏洞记录；本步只处理已声明的 1 项，"
                "不要求处理全量。",
                items=["record-1"],
            )
        ])
        compiled = pipeline["steps"][0]

        self.assertEqual(compiled["items"], ["record-1"])
        self.assertIn("本步范围（共 1 项", compiled["prompt"])

    def test_plain_total_with_scoped_instruction_is_only_context(self) -> None:
        pipeline = self.submit([
            step(
                "one",
                "单条审查",
                "共 181 条漏洞记录，本步只处理声明的 1 项。",
                items=["record-1"],
            )
        ])
        compiled = pipeline["steps"][0]

        self.assertEqual(compiled["items"], ["record-1"])
        self.assertIn("本步范围（共 1 项", compiled["prompt"])

    def test_choosing_one_item_from_a_total_is_bounded(self) -> None:
        pipeline = self.submit([
            step(
                "one",
                "单条审查",
                "只读任务；本步从 181 条记录中只处理 items 里的 1 条。",
                items=["record-1"],
            )
        ])
        compiled = pipeline["steps"][0]

        self.assertEqual(compiled["items"], ["record-1"])
        self.assertIn("本步范围（共 1 项", compiled["prompt"])

    def test_each_record_demand_split_from_the_total_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, r"只声明了 1 项"):
            self.submit([
                step(
                    "one",
                    "单条审查",
                    "共 181 条漏洞记录，必须全部处理。",
                    items=["record-1"],
                )
            ])

    def test_pipeline_title_deduplicates_exact_item_ids_across_steps(self) -> None:
        pipeline = self.submit([
            step(
                "first",
                "第一批",
                "只读任务；处理本步 items。",
                items=["record-1", "record-2"],
            ),
            step(
                "second",
                "第二批",
                "只读任务；处理本步 items。",
                items=["record-2", "record-3"],
            ),
        ])

        self.assertEqual(pipeline["title"], "审查记录（共 3 项）")
        self.assertIn("（2 项）", pipeline["steps"][0]["title"])
        self.assertIn("（2 项）", pipeline["steps"][1]["title"])
        self.assertEqual(pipeline["steps"][0]["items"], ["record-1", "record-2"])
        self.assertEqual(pipeline["steps"][1]["items"], ["record-2", "record-3"])

    def test_deduplication_uses_exact_ids_not_casefolded_ones(self) -> None:
        pipeline = self.submit([
            step("first", "第一条", "只读任务。", items=["Record-1"]),
            step("second", "第二条", "只读任务。", items=["record-1"]),
        ])

        self.assertEqual(pipeline["title"], "审查记录（共 2 项）")
        self.assertIn("（1 项）", pipeline["steps"][0]["title"])
        self.assertIn("（1 项）", pipeline["steps"][1]["title"])

    def test_undeclared_items_keep_the_original_unbounded_check(self) -> None:
        with self.assertRaisesRegex(ValueError, r"181 个条目"):
            self.submit([
                step("one", "全量审查", "只读任务；审查共 181 条漏洞记录。")
            ])

        with self.assertRaisesRegex(ValueError, r"未声明 items"):
            self.submit([
                step("one", "全量审查", "只读任务；逐条审查每条记录。")
            ])


if __name__ == "__main__":
    unittest.main()
