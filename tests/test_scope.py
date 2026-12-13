from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from tb.handoff import claim_task, submit_task
from tb.pipeline import load_pipeline, submit_pipeline


class ScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()

    def git(self, *args: str) -> str:
        return subprocess.check_output(["git", "-C", str(self.workspace), *args], text=True).strip()

    def init_git(self) -> None:
        self.git("init", "-b", "main")
        self.git("config", "user.name", "TB Test")
        self.git("config", "user.email", "tb@example.test")
        self.git("config", "commit.gpgsign", "false")
        self.git("commit", "--allow-empty", "-m", "base")

    def settle(self, step: dict, files: list[tuple[str, str]] = (), isolation: str = "shared") -> dict:
        document = {
            "title": "scope",
            "workspace": str(self.workspace),
            "isolation": isolation,
            "steps": [{"id": "only", "title": "Only", "prompt": "do it", **step}],
        }
        if isolation == "worktree":
            self.init_git()
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            pipeline = submit_pipeline(document, self.data_dir)
            claimed = claim_task("mid", "scope-test", self.data_dir)
            assert claimed is not None
            for relative, text in files:
                path = Path(claimed["workspace"]) / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            submit_task(
                claimed["id"],
                claimed["attempt_id"],
                "done",
                "done",
                self.data_dir,
            )
        return load_pipeline(pipeline["id"], self.data_dir)

    def test_write_step_with_text_acceptance_is_rejected_at_compile_time(self) -> None:
        document = {
            "title": "self proving write",
            "workspace": str(self.workspace),
            "steps": [{
                "id": "write",
                "title": "write",
                "prompt": "do it",
                "mode": "write",
                "accept": {"type": "contains", "values": ["done"]},
            }],
        }
        with self.assertRaisesRegex(ValueError, "write 步骤的验收必须是 command"):
            submit_pipeline(document, self.data_dir)

    def test_changes_inside_scope_keep_the_step_done(self) -> None:
        saved = self.settle({"scope": ["tb/"]}, files=[("tb/mod.py", "value = 1\n")])
        step = saved["steps"][0]

        self.assertEqual(step["status"], "done")
        self.assertIsNone(step["error"])
        self.assertIn("tb/mod.py", step["changes"]["added"])
        self.assertEqual(step["scope"], ["tb/"])

    def test_shared_workspace_records_drift_without_rejecting(self) -> None:
        # Concurrent tasks write into the same directory: a neighbour's file is
        # not this step's fault, so scope stays advisory.
        saved = self.settle({"scope": ["tb/"]}, files=[("outside.txt", "neighbour")])
        step = saved["steps"][0]

        self.assertEqual(step["status"], "done")
        self.assertIsNone(step["error"])
        self.assertEqual(step["scope_outside"], ["outside.txt"])
        self.assertEqual(saved["status"], "done")

    def test_isolated_worktree_rejects_changes_outside_scope(self) -> None:
        saved = self.settle({"scope": ["tb/"]}, files=[("outside.txt", "escaped")], isolation="worktree")
        step = saved["steps"][0]

        self.assertEqual(step["status"], "rejected")
        self.assertEqual(step["error"], "改动了 scope 范围外的文件: outside.txt")
        self.assertIn("outside.txt", step["changes"]["added"])
        self.assertEqual(saved["status"], "blocked")

    def test_scope_is_unlimited_when_omitted(self) -> None:
        saved = self.settle({}, files=[("elsewhere/note.txt", "anything goes")])
        step = saved["steps"][0]

        self.assertEqual(step["scope"], [])
        self.assertEqual(step["status"], "done")
        self.assertIsNone(step["error"])
        self.assertIn("elsewhere/note.txt", step["changes"]["added"])

    def test_more_than_three_outside_paths_are_summarised(self) -> None:
        saved = self.settle(
            {"scope": ["tb/"]},
            files=[
                ("a.txt", "a"),
                ("b.txt", "b"),
                ("c.txt", "c"),
                ("d.txt", "d"),
            ],
            isolation="worktree",
        )
        step = saved["steps"][0]

        self.assertEqual(step["status"], "rejected")
        self.assertEqual(
            step["error"],
            "改动了 scope 范围外的文件: a.txt、b.txt、c.txt等 4 个",
        )

    def test_scope_rejects_absolute_and_parent_paths(self) -> None:
        for bad in ("/tmp/escape.py", "../escape.py"):
            with self.assertRaisesRegex(ValueError, "相对路径前缀"):
                submit_pipeline({
                    "title": "bad scope",
                    "workspace": str(self.workspace),
                    "steps": [{
                        "id": "only",
                        "title": "Only",
                        "prompt": "do it",
                        "scope": [bad],
                    }],
                }, self.data_dir)


if __name__ == "__main__":
    unittest.main()
