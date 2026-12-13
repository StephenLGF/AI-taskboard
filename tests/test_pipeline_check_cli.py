from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE_ID = "pl-check"


class PipelineCheckCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-pipeline-check-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.data = self.root / "data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.write_pipeline()

    def environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        env["TB_DATA_DIR"] = str(self.data)
        env["PYTHONPATH"] = str(ROOT)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    def tb(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "tb", *args],
            cwd=ROOT,
            env=self.environment(),
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )

    def pipeline_file(self, pipeline_id: str = PIPELINE_ID) -> Path:
        return self.data / "pipelines" / f"{pipeline_id}.json"

    def write_pipeline(self) -> None:
        self.pipeline_file().parent.mkdir(parents=True, exist_ok=True)
        pipeline = {
            "id": PIPELINE_ID,
            "title": "手动核对样例",
            "goal": "核对执行情况",
            "workspace": str(self.workspace),
            "workspaces": [str(self.workspace)],
            "accept": None,
            "gate": None,
            "error": None,
            "status": "running",
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:06:00+00:00",
            "steps": [
                {
                    "id": "build",
                    "title": "构建",
                    "status": "done",
                    "mode": "write",
                    "tier": "mid",
                    "task_id": None,
                    "files": [{"path": "out.txt", "size": 12}],
                    "deliverables": [],
                    "scope": ["out.txt"],
                    "changes": {
                        "counts": {"added": 1, "modified": 0, "deleted": 0},
                        "added": ["out.txt"],
                        "modified": [],
                        "deleted": [],
                    },
                    "artifact": "out.txt",
                    "finished_at": "2026-01-01T00:05:00+00:00",
                    "error": None,
                },
                {
                    "id": "verify",
                    "title": "验收",
                    "status": "waiting",
                    "mode": "read",
                    "tier": "mid",
                    "task_id": None,
                    "files": [],
                    "deliverables": [],
                    "scope": [],
                    "changes": None,
                    "artifact": None,
                    "finished_at": None,
                    "error": None,
                },
                {
                    "id": "review",
                    "title": "复核",
                    "status": "failed",
                    "mode": "read",
                    "tier": "mid",
                    "task_id": None,
                    "files": [],
                    "deliverables": [],
                    "scope": [],
                    "changes": None,
                    "artifact": None,
                    "finished_at": None,
                    "error": "验收未通过",
                },
            ],
        }
        self.pipeline_file().write_text(
            json.dumps(pipeline, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def read_pipeline(self) -> dict:
        return json.loads(self.pipeline_file().read_text(encoding="utf-8"))

    def test_default_output_reports_goal_status_checkpoints_signals_and_goal_check(self) -> None:
        result = self.tb("pipeline", "check", PIPELINE_ID)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

        self.assertIn(f"pipeline: {PIPELINE_ID}", result.stdout)
        self.assertIn("goal: 核对执行情况", result.stdout)
        self.assertIn("status: running", result.stdout)
        self.assertIn("checkpoints:", result.stdout)
        self.assertIn("build  1/3  completed_at=2026-01-01T00:05:00+00:00", result.stdout)
        self.assertIn("signals:", result.stdout)
        self.assertRegex(
            result.stdout,
            r"critical\s+review\s+步骤执行失败: 验收未通过",
        )
        self.assertRegex(
            result.stdout,
            r"warning\s+verify\s+.*waiting",
        )
        self.assertIn("goal_check:", result.stdout)
        self.assertIn("  (none)", result.stdout)

    def test_json_reports_drift_and_goal_check(self) -> None:
        result = self.tb("pipeline", "check", PIPELINE_ID, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

        payload = json.loads(result.stdout)
        self.assertEqual(set(payload), {"drift", "goal_check"})
        drift = payload["drift"]
        self.assertEqual(drift["goal"], "核对执行情况")
        self.assertEqual(drift["title"], "手动核对样例")
        self.assertEqual(drift["status"], "running")
        self.assertIn("1/3", drift["summary"])
        self.assertEqual(
            drift["checkpoints"],
            [
                {
                    "step_id": "build",
                    "done": 1,
                    "total": 3,
                    "completed_at": "2026-01-01T00:05:00+00:00",
                }
            ],
        )
        self.assertEqual([signal["level"] for signal in drift["signals"]], ["critical", "warning"])
        failed = drift["signals"][0]
        self.assertEqual(set(failed), {"code", "level", "step_id", "message"})
        self.assertEqual(failed["code"], "step_failed")
        self.assertEqual(failed["step_id"], "review")
        self.assertEqual(failed["message"], "步骤执行失败: 验收未通过")
        stalled = drift["signals"][1]
        self.assertEqual(stalled["code"], "waiting_stalled")
        self.assertEqual(stalled["step_id"], "verify")
        self.assertIsNone(payload["goal_check"])

    def test_ack_writes_goal_check_without_advancing_steps(self) -> None:
        before = self.read_pipeline()
        result = self.tb(
            "pipeline", "check", PIPELINE_ID, "--ack", "--note", "人工核对通过"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn("acknowledged at", result.stdout)
        self.assertIn("note: 人工核对通过", result.stdout)

        saved = self.read_pipeline()
        self.assertEqual(saved["steps"], before["steps"])
        self.assertEqual(saved["status"], before["status"])
        check = saved["goal_check"]
        self.assertEqual(set(check), {"at", "note", "status", "signals"})
        self.assertEqual(check["note"], "人工核对通过")
        self.assertEqual(check["status"], before["status"])
        self.assertEqual([signal["level"] for signal in check["signals"]], ["critical", "warning"])
        self.assertIn(check["at"], result.stdout)
        datetime.fromisoformat(check["at"])

        as_json = self.tb("pipeline", "check", PIPELINE_ID, "--json")
        self.assertEqual(as_json.returncode, 0, as_json.stderr)
        payload = json.loads(as_json.stdout)
        self.assertEqual(payload["goal_check"], check)
        self.assertEqual(payload["drift"]["signals"], check["signals"])

        again = self.tb(
            "pipeline", "check", PIPELINE_ID, "--ack", "--note", "复核后再次确认"
        )
        self.assertEqual(again.returncode, 0, again.stderr)
        saved_again = self.read_pipeline()
        self.assertEqual(set(saved_again["goal_check"]), {"at", "note", "status", "signals"})
        self.assertEqual(saved_again["goal_check"]["note"], "复核后再次确认")
        self.assertEqual(saved_again["steps"], before["steps"])

    def test_note_without_ack_does_not_write(self) -> None:
        result = self.tb("pipeline", "check", PIPELINE_ID, "--note", "不应写入")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("goal_check", self.read_pipeline())

    def test_unknown_id_exits_one_and_explains_on_stderr(self) -> None:
        for extra in ((), ("--json",), ("--ack", "--note", "无法核对")):
            with self.subTest(extra=extra):
                result = self.tb("pipeline", "check", "pl-missing", *extra)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("pipeline not found: pl-missing", result.stderr)

    def test_usage_lists_the_check_subcommand(self) -> None:
        help_text = self.tb("help")
        self.assertEqual(help_text.returncode, 0, help_text.stderr)
        self.assertIn("tb pipeline check ID [--json] [--ack] [--note TEXT]", help_text.stdout)

        check_help = self.tb("pipeline", "check", "--help")
        self.assertEqual(check_help.returncode, 0, check_help.stderr)
        self.assertIn("usage: tb pipeline check", check_help.stdout)


if __name__ == "__main__":
    unittest.main()
