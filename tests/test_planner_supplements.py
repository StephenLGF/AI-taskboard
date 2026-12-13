import io
import json
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tb.brain import _plan_prompt, normalize_proposal, settle_plan, submit_goal
from tb.config import DEFAULT_CONFIG, save_config
from tb.pipeline import format_pipeline, submit_pipeline
from tb.store import claim_next, find_task, finish_task
from tb.supplement_cli import cmd_supplement


PLAN_ACCEPT = {"type": "command", "argv": ["python3", "-m", "unittest"]}
NORMALIZED_PLAN_ACCEPT = {**PLAN_ACCEPT, "timeout_seconds": 300}
WRITE_ACCEPT = {"type": "command", "argv": ["python3", "-c", "print('ok')"]}


def step(step_id, needs=None, mode="read", queue="low"):
    return {
        "id": step_id,
        "title": step_id,
        "prompt": "Return the agreed summary, using only the permitted scope.",
        "queue": queue,
        "mode": mode,
        "needs": needs or [],
        "accept": deepcopy(WRITE_ACCEPT) if mode == "write" else {"type": "fields", "fields": ["summary"]},
        "scope": ["notes/"] if mode == "write" else [],
        "deliverables": ["notes/" + step_id + ".md"] if mode == "write" else [],
    }


def planner_document():
    return {
        "title": "Planner supplement plan",
        "accept": deepcopy(PLAN_ACCEPT),
        "supplement_summary": {
            "text": "2 条假设，1 个待确认问题：需确认最低 Python 版本。",
            "assumptions": 2,
            "open_questions": 1,
        },
        "assumptions": ["只支持 Python 3.9 及以上。", "安装脚本只覆盖 POSIX shell。"],
        "open_questions": [{
            "id": "q-1",
            "step_id": "a",
            "question": "README 是否仍保留源码安装方式？",
            "reason": "决定是否删除现有章节，影响验收内容。",
            "expected_answer": "保留或删除",
            "default": "保留",
        }],
        "steps": [step("a")],
    }


class PlannerOutputTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="tb-planner-supplements-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        self.data = self.root / "data"

    def normalize(self, value):
        return normalize_proposal(value, str(self.workspace))

    def quiet(self):
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg["auto_start_workers"] = False
        cfg["workers"]["high"].update(provider="dsh", model="demo")
        cfg["workers"]["high"]["dsh_command"] = "true"
        save_config(cfg, self.data / "config.yaml")

    def test_prompt_template_requires_header_assumptions_and_questions(self):
        prompt = _plan_prompt("给项目增加安装脚本", self.workspace)
        for expected in (
            "supplement_summary", "assumptions", "open_questions",
            "待确认问题", "1 到 16 步", "write 必须通过 needs",
            "不要给步骤增加 assumptions", "scope", "deliverables",
            "整条流水线的 accept", "write 不许用文本验收",
        ):
            self.assertIn(expected, prompt)
        self.assertIn('"supplement_summary"', prompt)
        self.assertLess(len(prompt), 3700)

    def test_planner_fields_are_normalized_into_header_and_refs(self):
        prepared = self.normalize(planner_document())
        proposal = prepared["proposal"]
        self.assertEqual(proposal["assumptions"], planner_document()["assumptions"])
        self.assertEqual(proposal["accept"], NORMALIZED_PLAN_ACCEPT)
        self.assertEqual(proposal["supplement_summary"], {
            "text": "2 条假设，1 个待确认问题：需确认最低 Python 版本。",
            "assumptions": 2,
            "open_questions": 1,
        })
        self.assertEqual(proposal["open_questions"], [{"question_id": "q-1", "step_id": "a"}])
        self.assertEqual(prepared["plan_questions"][0]["question"], "README 是否仍保留源码安装方式？")
        self.assertEqual(
            set(proposal["steps"][0]),
            {"id", "title", "prompt", "items", "tier", "mode", "needs", "accept", "scope",
             "open_questions", "supplements_ref", "deliverables"},
        )
        self.assertEqual(proposal["steps"][0]["scope"], [])
        # Round-tripping the normalized proposal keeps step semantics and refs.
        again = self.normalize(proposal)
        self.assertEqual(again["proposal"], proposal)

    def test_counts_are_recomputed_and_old_plans_get_a_default_header(self):
        value = planner_document()
        value["supplement_summary"] = {"text": "模型写错了计数", "assumptions": 99, "open_questions": 99}
        proposal = self.normalize(value)["proposal"]
        self.assertEqual(proposal["supplement_summary"]["assumptions"], 2)
        self.assertEqual(proposal["supplement_summary"]["open_questions"], 1)

        old = self.normalize({
            "title": "Old", "accept": deepcopy(PLAN_ACCEPT), "steps": [step("a")],
        })["proposal"]
        self.assertEqual(old["assumptions"], [])
        self.assertEqual(old["open_questions"], [])
        self.assertEqual(old["supplement_summary"], {
            "text": "无假设，无待确认问题。", "assumptions": 0, "open_questions": 0,
        })

    def test_limits_and_step_constraints_remain_enforced(self):
        value = planner_document()
        value["assumptions"] = [f"假设 {index}" for index in range(9)]
        with self.assertRaisesRegex(ValueError, "最多 8 条"):
            self.normalize(value)
        value = planner_document()
        value["open_questions"] = [{
            "id": f"q-{index}", "question": "问题", "reason": "原因", "expected_answer": "回答",
        } for index in range(4)]
        with self.assertRaisesRegex(ValueError, "最多 3"):
            self.normalize(value)
        value = planner_document()
        value["open_questions"][0]["step_id"] = "missing"
        with self.assertRaisesRegex(ValueError, "已有步骤"):
            self.normalize(value)
        value = planner_document()
        value["open_questions"] = [{"id": "q-1", "reason": "只有原因"}]
        with self.assertRaisesRegex(ValueError, "缺少 question"):
            self.normalize(value)
        value = planner_document()
        value["steps"] = [step(f"s{index}") for index in range(17)]
        with self.assertRaisesRegex(ValueError, "1–16"):
            self.normalize(value)
        with self.assertRaisesRegex(ValueError, "不能在同一工作区并行"):
            self.normalize({
                "title": "bad", "accept": deepcopy(PLAN_ACCEPT),
                "steps": [step("a"), step("b", mode="write")],
            })

    def test_pipeline_accepts_explicit_id_and_keeps_header(self):
        self.quiet()
        document = self.normalize(planner_document())["document"]
        pipeline = submit_pipeline(document, self.data, pipeline_id="pl-demo-fixed")
        self.assertEqual(pipeline["id"], "pl-demo-fixed")
        self.assertEqual(pipeline["accept"], NORMALIZED_PLAN_ACCEPT)
        self.assertEqual(pipeline["supplement_summary"]["open_questions"], 1)
        self.assertEqual(pipeline["assumptions"], document["assumptions"])
        self.assertEqual(pipeline["open_questions"], [{"question_id": "q-1", "step_id": "a"}])
        self.assertEqual(pipeline["steps"][0]["open_questions"], [])
        self.assertIn("补充信息:", format_pipeline(pipeline, self.data))

    def test_settle_materializes_questions_and_cli_lists_them(self):
        self.quiet()
        goal = "给项目增加一键安装脚本，并补全 macOS 与 Linux 差异说明。"
        task = submit_goal(goal, str(self.workspace), self.data)
        claimed = claim_next("high", "demo", self.data)
        self.assertEqual(claimed["id"], task["id"])
        finish_task(task["id"], json.dumps(planner_document(), ensure_ascii=False), self.data,
                    attempt_id=claimed["attempt_id"])
        settle_plan(task["id"], self.data)

        stored = find_task(task["id"], self.data)
        plan = stored["plan"]
        self.assertEqual(plan["status"], "dispatched")
        self.assertEqual(plan["supplement_summary"]["open_questions"], 1)
        pipeline_id = plan["pipeline_id"]
        channel = self.data / "supplements" / pipeline_id / "supplement.jsonl"
        rows = [json.loads(line) for line in channel.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[0]["kind"], "question")
        self.assertEqual(rows[0]["id"], "q-1")
        self.assertEqual(rows[0]["step_id"], "a")
        self.assertEqual(rows[0]["status"], "open")
        self.assertIn("待确认问题", rows[0]["content"])

        output = io.StringIO()
        with redirect_stdout(output):
            code = cmd_supplement(["list", pipeline_id], self.data)
        self.assertEqual(code, 0)
        text = output.getvalue()
        self.assertIn("open questions: 1", text)
        self.assertIn("q-1", text)
        self.assertIn("待确认问题", text)


if __name__ == "__main__":
    unittest.main()
