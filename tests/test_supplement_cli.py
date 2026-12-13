from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from tb import supplements
from tb.config import DEFAULT_CONFIG, save_config


ROOT = Path(__file__).resolve().parents[1]
PLAN_ID = "tb-20261209-100000-ab12cd"


class SupplementCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-supplement-cli-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.data = self.root / "data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        config = deepcopy(DEFAULT_CONFIG)
        config["auto_start_workers"] = False
        save_config(config, self.data / "config.yaml")

    def environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        env["TB_DATA_DIR"] = str(self.data)
        env["PYTHONPATH"] = str(ROOT)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    def tb(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(ROOT / "bin" / "tb"), *args],
            cwd=self.root,
            env=self.environment(),
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )

    def plan_dir(self, plan_id: str = PLAN_ID) -> Path:
        return self.data / "supplements" / plan_id

    def records(self, plan_id: str = PLAN_ID) -> list[dict[str, object]]:
        return supplements.list(self.plan_dir(plan_id), plan_id=plan_id)

    def test_help_lists_all_three_subcommands(self) -> None:
        top = self.tb("help")
        self.assertEqual(top.returncode, 0, top.stderr)
        self.assertIn("tb supplement add", top.stdout)
        self.assertIn("tb supplement list", top.stdout)
        self.assertIn("tb supplement answer", top.stdout)

        help_text = self.tb("supplement", "--help")
        self.assertEqual(help_text.returncode, 0, help_text.stderr)
        self.assertIn("supplement add", help_text.stdout)
        self.assertIn("supplement list", help_text.stdout)
        self.assertIn("supplement answer", help_text.stdout)
        self.assertIn("{add,list,answer}", help_text.stdout)

        add_help = self.tb("supplement", "add", "--help")
        self.assertEqual(add_help.returncode, 0, add_help.stderr)
        self.assertIn("usage: tb supplement add", add_help.stdout)
        self.assertIn("PLAN_ID", add_help.stdout)
        self.assertIn("CONTENT", add_help.stdout)

    def test_add_then_list_reports_one_unified_jsonl_file(self) -> None:
        added = self.tb("supplement", "add", PLAN_ID, "验收以 README 为准")
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertIn("added supplement note", added.stdout)
        self.assertIn("supplement.jsonl", added.stdout)

        path = self.plan_dir() / "supplement.jsonl"
        self.assertTrue(path.is_file())
        raw = supplements.list(self.plan_dir(), deduplicated=False)
        self.assertEqual(len(raw), 1)
        self.assertEqual(
            set(raw[0]),
            {"id", "plan_id", "step_id", "kind", "content", "status", "created_at", "consumed_at"},
        )
        self.assertEqual(raw[0]["kind"], "note")
        self.assertEqual(raw[0]["status"], "answered")
        self.assertIsNone(raw[0]["step_id"])
        self.assertEqual(raw[0]["content"], "验收以 README 为准")

        listed = self.tb("supplement", "list", PLAN_ID)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn(raw[0]["id"], listed.stdout)
        self.assertIn("answered", listed.stdout)
        self.assertIn("open questions: 0", listed.stdout)

        as_json = self.tb("supplement", "list", PLAN_ID, "--json")
        self.assertEqual(as_json.returncode, 0, as_json.stderr)
        decoded = json.loads(as_json.stdout)
        self.assertEqual(decoded, self.records())

    def test_answer_binds_to_open_question_and_is_idempotent(self) -> None:
        plan_dir = self.plan_dir()
        question = supplements.append(
            plan_dir,
            PLAN_ID,
            step_id="step-readme",
            kind="question",
            content="需要支持哪个 Python 版本？",
            id="question-1",
        )

        answered = self.tb("supplement", "answer", PLAN_ID, "question-1", "Python 3.9 及以上")
        self.assertEqual(answered.returncode, 0, answered.stderr)
        self.assertIn("answered question question-1", answered.stdout)
        self.assertIn("answer-question-1", answered.stdout)
        self.assertIn("question status: answered", answered.stdout)

        current = self.records()
        by_id = {item["id"]: item for item in current}
        self.assertEqual(by_id["question-1"]["status"], "answered")
        answer = by_id["answer-question-1"]
        self.assertEqual(answer["kind"], "answer")
        self.assertEqual(answer["status"], "answered")
        self.assertEqual(answer["step_id"], question["step_id"])
        self.assertEqual(answer["content"], "Python 3.9 及以上")
        self.assertEqual(answer["plan_id"], PLAN_ID)

        again = self.tb("supplement", "answer", PLAN_ID, "question-1", "Python 3.9 及以上")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(len(supplements.list(plan_dir, deduplicated=False)), 3)

        conflict = self.tb("supplement", "answer", PLAN_ID, "question-1", "Python 3.11")
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("已有不同的回答", conflict.stderr)

    def test_rejects_bad_arguments_and_never_escapes_the_channel_root(self) -> None:
        self.assertEqual(self.tb("supplement").returncode, 2)
        missing = self.tb("supplement", "add", PLAN_ID)
        self.assertEqual(missing.returncode, 2)
        self.assertIn("usage: tb supplement add", missing.stderr)

        traversal = self.tb("supplement", "add", "../outside", "逃逸内容")
        self.assertNotEqual(traversal.returncode, 0)
        self.assertIn("plan_id", traversal.stderr)
        self.assertFalse((self.root / "outside").exists())

        unknown = self.tb("supplement", "answer", PLAN_ID, "question-missing", "回答")
        self.assertNotEqual(unknown.returncode, 0)
        self.assertIn("问题不存在", unknown.stderr)

        self.tb("supplement", "add", PLAN_ID, "只是一条 note")
        note_id = json.loads(self.tb("supplement", "list", PLAN_ID, "--json").stdout)[0]["id"]
        wrong_kind = self.tb("supplement", "answer", PLAN_ID, note_id, "回答")
        self.assertNotEqual(wrong_kind.returncode, 0)
        self.assertIn("不是问题", wrong_kind.stderr)
        self.assertEqual(len(self.records()), 1)

    def test_consumed_or_expired_questions_cannot_be_answered(self) -> None:
        plan_dir = self.plan_dir()
        supplements.append(
            plan_dir,
            PLAN_ID,
            step_id="step-1",
            kind="question",
            content="问题已过期",
            id="question-expired",
            status="expired",
        )
        result = self.tb("supplement", "answer", PLAN_ID, "question-expired", "迟到回答")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("终态", result.stderr)
        self.assertEqual(len(self.records()), 1)

    def test_list_empty_and_unknown_plan_are_read_only(self) -> None:
        listed = self.tb("supplement", "list", "tb-20261209-100000-ffffff")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("no supplements for plan", listed.stdout)
        self.assertFalse((self.data / "supplements").exists())


if __name__ == "__main__":
    unittest.main()
