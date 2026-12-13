import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from tb.brain import normalize_proposal
from tb.pipeline import _compile_step


PLAN_ACCEPT = {"type": "command", "argv": ["python3", "-m", "unittest"]}


def step(**overrides):
    value = {
        "id": "audit",
        "title": "审查 PR 漏洞记录",
        "prompt": "只读任务；审查本步声明的 PR 漏洞记录。",
        "tier": "high",
        "needs": [],
        "mode": "read",
        "accept": {"type": "fields", "fields": ["summary"]},
        "scope": [],
        "deliverables": [],
    }
    value.update(overrides)
    return value


class WorkScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="tb-scope-")
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)

    def test_planner_rejects_an_unbounded_collection_step(self):
        with self.assertRaisesRegex(ValueError, "未声明 items"):
            normalize_proposal(
                {"title": "Audit", "accept": deepcopy(PLAN_ACCEPT),
                 "steps": [step(prompt="只读任务；逐条审查每条记录。")]},
                str(self.workspace),
            )

    def test_planner_rejects_more_than_eight_items(self):
        with self.assertRaisesRegex(ValueError, "最多 8 项"):
            normalize_proposal(
                {"title": "Audit", "accept": deepcopy(PLAN_ACCEPT),
                 "steps": [step(items=[f"record-{i}" for i in range(9)])]},
                str(self.workspace),
            )

    def test_planner_puts_item_count_in_title_and_exact_scope_in_prompt(self):
        items = [f"record-{i}" for i in range(4)]
        prepared = normalize_proposal(
            {"title": "Audit 4 PR records", "accept": deepcopy(PLAN_ACCEPT),
             "steps": [step(items=items)]},
            str(self.workspace),
        )
        planned = prepared["document"]["steps"][0]
        self.assertIn("（4 项）", planned["title"])
        self.assertIn("（共 4 项）", prepared["document"]["title"])
        self.assertEqual(planned["items"], items)
        self.assertIn("本步范围（共 4 项", planned["prompt"])
        for item in items:
            self.assertIn(item, planned["prompt"])

    def test_direct_pipeline_step_also_gets_scale_and_exact_scope(self):
        compiled = _compile_step(
            {"id": "audit", "title": "审查 PR 漏洞记录",
             "prompt": "审查这些 PR 记录。", "items": ["r1", "r2"]},
            str(self.workspace),
        )
        self.assertIn("（2 项）", compiled["title"])
        self.assertIn("本步范围（共 2 项", compiled["prompt"])

    def test_prompt_mentioning_181_records_is_rejected_without_items(self):
        with self.assertRaisesRegex(ValueError, "181 个条目"):
            normalize_proposal(
                {"title": "Audit", "accept": deepcopy(PLAN_ACCEPT),
                 "steps": [step(prompt="只读任务；审查共 181 条漏洞记录。")]},
                str(self.workspace),
            )


if __name__ == "__main__":
    unittest.main()
