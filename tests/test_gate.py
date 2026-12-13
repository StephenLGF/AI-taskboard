from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from tb.handoff import claim_task, submit_task
from tb.pipeline import load_pipeline, retry_pipeline, submit_pipeline


class GateTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()

    def settle(self, accept: dict) -> dict:
        document = {
            "title": "gate",
            "workspace": str(self.workspace),
            "accept": accept,
            "steps": [{"id": "only", "title": "Only", "prompt": "do it"}],
        }
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            pipeline = submit_pipeline(document, self.data_dir)
            claimed = claim_task("mid", "gate-test", self.data_dir)
            assert claimed is not None
            submit_task(
                claimed["id"],
                claimed["attempt_id"],
                "done",
                "done",
                self.data_dir,
            )
            return load_pipeline(pipeline["id"], self.data_dir)

    def command(self, code: str) -> dict:
        return {
            "type": "command",
            "argv": [sys.executable, "-c", code],
            "timeout_seconds": 5,
        }

    def test_passing_command_marks_pipeline_done(self) -> None:
        saved = self.settle(
            self.command(
                "from pathlib import Path; "
                "Path('gate.txt').write_text('ok', encoding='utf-8'); "
                "print('gate ok')"
            )
        )

        self.assertEqual(saved["status"], "done")
        self.assertEqual(saved["gate"]["status"], "passed")
        self.assertIsNotNone(saved["gate"]["at"])
        self.assertIn("gate ok", saved["gate"]["output"])
        self.assertIsNone(saved["error"])
        self.assertTrue((self.workspace / "gate.txt").is_file())

    def test_nonzero_command_blocks_pipeline_with_error(self) -> None:
        saved = self.settle(
            self.command("import sys; sys.stderr.write('gate boom\\n'); raise SystemExit(3)")
        )

        self.assertEqual(saved["status"], "blocked")
        self.assertEqual(saved["gate"]["status"], "failed")
        self.assertIn("gate boom", saved["gate"]["output"])
        self.assertEqual(saved["error"], "收尾验收失败: gate boom")

    def test_missing_file_blocks_pipeline(self) -> None:
        saved = self.settle({"type": "files", "paths": ["missing.txt", "nested/also.txt"]})

        self.assertEqual(saved["status"], "blocked")
        self.assertEqual(saved["gate"]["status"], "failed")
        self.assertIn("missing.txt", saved["gate"]["output"])
        self.assertIn("nested/also.txt", saved["error"])

    def test_existing_files_pass_the_gate(self) -> None:
        (self.workspace / "nested").mkdir()
        (self.workspace / "nested" / "report.txt").write_text("ok", encoding="utf-8")
        saved = self.settle({"type": "files", "paths": ["nested/report.txt"]})

        self.assertEqual(saved["status"], "done")
        self.assertEqual(saved["gate"]["status"], "passed")
        self.assertIn("nested/report.txt", saved["gate"]["output"])

    def test_retry_shared_pipeline_reruns_the_gate(self) -> None:
        saved = self.settle(
            self.command(
                "from pathlib import Path; "
                "path = Path('gate-count.txt'); "
                "count = int(path.read_text(encoding='utf-8')) if path.exists() else 0; "
                "count += 1; "
                "path.write_text(str(count), encoding='utf-8'); "
                "print(f'gate attempt {count}'); "
                "raise SystemExit(9 if count == 1 else 0)"
            )
        )
        self.assertEqual(saved["gate"]["status"], "failed")
        self.assertEqual(saved["status"], "blocked")
        task_id = saved["steps"][0]["task_id"]

        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            rerun = retry_pipeline(saved["id"], self.data_dir)

        self.assertEqual(rerun["gate"]["status"], "passed")
        self.assertIn("gate attempt 2", rerun["gate"]["output"])
        self.assertEqual(rerun["status"], "done")
        self.assertIsNone(rerun["error"])
        self.assertEqual(rerun["steps"][0]["task_id"], task_id)
        self.assertEqual(rerun["steps"][0]["status"], "done")
        self.assertEqual((self.workspace / "gate-count.txt").read_text(encoding="utf-8"), "2")


if __name__ == "__main__":
    unittest.main()
