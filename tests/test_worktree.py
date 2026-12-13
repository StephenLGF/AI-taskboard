from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tb.handoff import claim_task, submit_task
from tb.pipeline import load_pipeline, submit_pipeline


class WorktreePipelineTests(unittest.TestCase):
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
        self.autostart = mock.patch("tb.pipeline._autostart", lambda *_args: None)
        self.autostart.start()
        self.addCleanup(self.autostart.stop)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.check_output(
            ["git", "-C", str(cwd or self.workspace), *args],
            text=True,
        ).strip()

    def command_accept(self, code: str) -> dict:
        return {
            "type": "command",
            "argv": [sys.executable, "-c", code],
            "timeout_seconds": 5,
        }

    def submit(self, document: dict) -> dict:
        return submit_pipeline(document, self.data_dir)

    def test_write_step_runs_in_worktree_and_commits_before_done(self) -> None:
        code = (
            "from pathlib import Path; import sys; "
            "assert Path('base.txt').exists(); "
            "Path('result.txt').write_text(sys.stdin.read(), encoding='utf-8')"
        )
        pipeline = self.submit({
            "title": "worktree write",
            "workspace": str(self.workspace),
            "isolation": "worktree",
            "steps": [{
                "id": "write",
                "title": "write",
                "prompt": "write result.txt",
                "mode": "write",
                "accept": self.command_accept(code),
            }],
        })
        step = pipeline["steps"][0]
        expected_path = (self.data_dir / "worktrees" / pipeline["id"] / "write").resolve()
        worktree = step["worktree"]

        self.assertEqual(Path(worktree["path"]).resolve(), expected_path)
        self.assertEqual(set(worktree), {"path", "branch", "base"})
        self.assertEqual(worktree["branch"], f"tb/{pipeline['id']}/write")
        self.assertEqual(worktree["base"], self.base)
        self.assertTrue(expected_path.is_dir())

        claimed = claim_task("mid", "worktree-test", self.data_dir)
        assert claimed is not None
        self.assertEqual(Path(claimed["workspace"]), expected_path)

        submit_task(claimed["id"], claimed["attempt_id"], "ok", "ok", self.data_dir)

        saved = load_pipeline(pipeline["id"], self.data_dir)
        settled = saved["steps"][0]
        self.assertEqual(settled["status"], "done")
        self.assertTrue(settled["commit"])
        self.assertNotEqual(settled["commit"], self.base)
        self.assertEqual(
            self.git("diff", "--name-only", f"{self.base}..{settled['commit']}").splitlines(),
            settled["changes"],
        )
        self.assertEqual(settled["changes"], ["result.txt"])
        self.assertEqual(
            (self.workspace / "result.txt").read_text(encoding="utf-8"),
            "ok",
        )
        self.assertEqual(saved["merge"]["merged"][0]["step"], "write")
        self.assertEqual(saved["merge"]["leftover"], [])
        self.assertFalse(expected_path.exists())

    def test_read_step_keeps_the_shared_main_workspace(self) -> None:
        code = (
            "from pathlib import Path; import sys; "
            "Path('result.txt').write_text(sys.stdin.read(), encoding='utf-8')"
        )
        pipeline = self.submit({
            "title": "worktree read",
            "workspace": str(self.workspace),
            "isolation": "worktree",
            "steps": [
                {
                    "id": "write",
                    "title": "write",
                    "prompt": "write result.txt",
                    "mode": "write",
                    "accept": self.command_accept(code),
                },
                {
                    "id": "read",
                    "title": "read",
                    "prompt": "inspect result.txt",
                    "mode": "read",
                    "needs": ["write"],
                },
            ],
        })
        claimed = claim_task("mid", "worktree-test", self.data_dir)
        assert claimed is not None
        submit_task(claimed["id"], claimed["attempt_id"], "ok", "ok", self.data_dir)

        saved = load_pipeline(pipeline["id"], self.data_dir)
        read_step = saved["steps"][1]
        self.assertNotIn("worktree", read_step)
        self.assertEqual(Path(read_step["workspace"]), self.workspace)
        self.assertFalse(
            (self.data_dir / "worktrees" / pipeline["id"] / "read").exists()
        )

        read_task = claim_task("mid", "worktree-test", self.data_dir)
        assert read_task is not None
        self.assertEqual(read_task["step_id"], "read")
        self.assertEqual(Path(read_task["workspace"]), self.workspace)
        submit_task(read_task["id"], read_task["attempt_id"], "done", "done", self.data_dir)

        settled = load_pipeline(pipeline["id"], self.data_dir)["steps"][1]
        self.assertEqual(settled["status"], "done")
        self.assertNotIn("worktree", settled)
        self.assertNotIn("commit", settled)

    def test_rejected_step_keeps_the_worktree_without_committing(self) -> None:
        code = (
            "from pathlib import Path; "
            "Path('partial.txt').write_text('partial', encoding='utf-8'); "
            "raise SystemExit(7)"
        )
        pipeline = self.submit({
            "title": "worktree reject",
            "workspace": str(self.workspace),
            "isolation": "worktree",
            "steps": [{
                "id": "write",
                "title": "write",
                "prompt": "write partially",
                "mode": "write",
                "accept": self.command_accept(code),
            }],
        })
        step = pipeline["steps"][0]
        worktree = step["worktree"]
        claimed = claim_task("mid", "worktree-test", self.data_dir)
        assert claimed is not None
        submit_task(claimed["id"], claimed["attempt_id"], "candidate", "candidate", self.data_dir)

        saved = load_pipeline(pipeline["id"], self.data_dir)
        rejected = saved["steps"][0]
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(saved["status"], "blocked")
        self.assertNotIn("commit", rejected)
        self.assertEqual(
            self.git("rev-parse", "HEAD", cwd=worktree["path"]),
            worktree["base"],
        )
        self.assertTrue((Path(worktree["path"]) / "partial.txt").exists())
        self.assertEqual(rejected["changes"], ["partial.txt"])

    def test_worktree_isolation_requires_a_git_workspace(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        with self.assertRaisesRegex(ValueError, "worktree 隔离需要 workspace 是 git 仓库"):
            self.submit({
                "title": "not a repository",
                "workspace": str(plain),
                "isolation": "worktree",
                "steps": [{
                    "id": "write",
                    "title": "write",
                    "prompt": "write it",
                    "mode": "write",
                    "accept": self.command_accept("pass"),
                }],
            })

    def test_shared_isolation_does_not_create_a_worktree(self) -> None:
        pipeline = self.submit({
            "title": "shared stays shared",
            "workspace": str(self.workspace),
            "isolation": "shared",
            "steps": [{
                "id": "write",
                "title": "write",
                "prompt": "write it",
                "mode": "write",
                "accept": self.command_accept("pass"),
            }],
        })
        step = pipeline["steps"][0]
        self.assertNotIn("worktree", step)
        claimed = claim_task("mid", "worktree-test", self.data_dir)
        assert claimed is not None
        self.assertEqual(Path(claimed["workspace"]), self.workspace)
        submit_task(claimed["id"], claimed["attempt_id"], "ok", "ok", self.data_dir)
        saved = load_pipeline(pipeline["id"], self.data_dir)
        self.assertEqual(saved["steps"][0]["status"], "done")
        self.assertNotIn("commit", saved["steps"][0])


if __name__ == "__main__":
    unittest.main()
