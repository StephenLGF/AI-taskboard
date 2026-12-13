from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tb.handoff import claim_task, submit_task
from tb.pipeline import load_pipeline, submit_pipeline, validate_pipeline


class SharedWorktreeTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.git("init", "-b", "main")
        self.git("config", "user.name", "TB Test")
        self.git("config", "user.email", "tb@example.test")
        self.git("config", "commit.gpgsign", "false")
        (self.workspace / "base.txt").write_text("base\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-m", "base")
        self.base = self.git("rev-parse", "HEAD")
        autostart = mock.patch("tb.pipeline._autostart", lambda *_args: None)
        autostart.start()
        self.addCleanup(autostart.stop)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.check_output(
            ["git", "-C", str(cwd or self.workspace), *args], text=True,
        ).strip()

    @staticmethod
    def accept(code: str) -> dict:
        return {"type": "command", "argv": [sys.executable, "-c", code], "timeout_seconds": 5}

    def submit(self, steps: list[dict], **extra) -> dict:
        return submit_pipeline({
            "title": "shared worktree",
            "workspace": str(self.workspace),
            "isolation": "shared_worktree",
            "steps": steps,
            **extra,
        }, self.data_dir)

    def settle(self, task: dict, result: str = "ok") -> dict:
        submit_task(task["id"], task["attempt_id"], result, result, self.data_dir)
        return load_pipeline(task["pipeline_id"], self.data_dir)

    def test_two_writes_share_checkout_with_independent_diffs(self) -> None:
        pipeline = self.submit([
            {
                "id": "a", "title": "write a", "prompt": "write a", "mode": "write",
                "scope": ["a.txt"], "deliverables": ["a.txt"],
                "accept": self.accept("from pathlib import Path; Path('a.txt').write_text('a', encoding='utf-8')"),
            },
            {
                "id": "b", "title": "write b", "prompt": "write b", "mode": "write",
                "scope": ["b.txt"], "deliverables": ["b.txt"],
                "accept": self.accept(
                    "from pathlib import Path; assert Path('a.txt').read_text() == 'a'; "
                    "Path('b.txt').write_text('b', encoding='utf-8')"
                ),
            },
        ], accept={"type": "files", "paths": ["a.txt", "b.txt"]})
        shared = Path(pipeline["worktree"]["path"])
        self.assertEqual(pipeline["worktree"]["branch"], f"tb/{pipeline['id']}/shared")
        self.assertEqual(pipeline["steps"][0]["status"], "queued")
        self.assertEqual(pipeline["steps"][1]["status"], "waiting")
        self.assertFalse((self.workspace / "a.txt").exists())

        first = claim_task("mid", "test", self.data_dir)
        assert first is not None
        self.assertEqual(first["step_id"], "a")
        self.assertEqual(Path(first["workspace"]), shared)
        self.assertIsNone(claim_task("mid", "test", self.data_dir))
        saved = self.settle(first)
        self.assertEqual(saved["steps"][0]["status"], "done")
        self.assertEqual(saved["steps"][0]["changes"], ["a.txt"])
        self.assertEqual(saved["steps"][1]["status"], "queued")
        self.assertFalse((self.workspace / "a.txt").exists())

        second = claim_task("mid", "test", self.data_dir)
        assert second is not None
        self.assertEqual(second["step_id"], "b")
        self.assertEqual(Path(second["workspace"]), shared)
        self.assertEqual(saved["steps"][1]["start_commit"], saved["steps"][0]["commit"])
        saved = self.settle(second)
        self.assertEqual(saved["status"], "done")
        self.assertEqual(saved["steps"][1]["changes"], ["b.txt"])
        self.assertNotEqual(saved["steps"][0]["commit"], saved["steps"][1]["commit"])
        self.assertEqual((self.workspace / "a.txt").read_text(encoding="utf-8"), "a")
        self.assertEqual((self.workspace / "b.txt").read_text(encoding="utf-8"), "b")
        self.assertEqual(saved["merge"]["merged"], [{
            "step": "shared", "branch": f"tb/{pipeline['id']}/shared",
            "commit": self.git("rev-parse", f"tb/{pipeline['id']}/shared"),
        }])
        for step in saved["steps"]:
            self.git("merge-base", "--is-ancestor", step["commit"], "HEAD")
        self.assertFalse(shared.exists())

    def test_reads_overlap_but_write_waits_for_all_reads(self) -> None:
        pipeline = self.submit([
            {"id": "r1", "title": "read 1", "prompt": "read", "mode": "read"},
            {"id": "r2", "title": "read 2", "prompt": "read", "mode": "read"},
            {
                "id": "w", "title": "write", "prompt": "write", "mode": "write",
                "scope": ["w.txt"], "deliverables": ["w.txt"],
                "accept": self.accept("from pathlib import Path; Path('w.txt').write_text('w')"),
            },
        ])
        first = claim_task("mid", "test", self.data_dir)
        second = claim_task("mid", "test", self.data_dir)
        assert first is not None and second is not None
        self.assertEqual({first["step_id"], second["step_id"]}, {"r1", "r2"})
        self.assertEqual(first["workspace"], second["workspace"])
        self.assertIsNone(claim_task("mid", "test", self.data_dir))
        saved = self.settle(first)
        self.assertEqual(saved["steps"][2]["status"], "waiting")
        saved = self.settle(second)
        self.assertEqual(saved["steps"][2]["status"], "queued")
        write = claim_task("mid", "test", self.data_dir)
        assert write is not None
        self.assertEqual(write["step_id"], "w")

    def test_rejects_unsafe_shared_write_failure(self) -> None:
        with self.assertRaisesRegex(ValueError, "allow_failure"):
            validate_pipeline({
                "title": "bad", "workspace": str(self.workspace), "isolation": "shared_worktree",
                "steps": [{"id": "w", "title": "w", "prompt": "w", "allow_failure": True}],
            })


if __name__ == "__main__":
    unittest.main()
