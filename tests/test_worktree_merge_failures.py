from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tb.handoff import claim_task, submit_task
from tb.pipeline import load_pipeline, retry_pipeline, submit_pipeline


class MergeFailureTests(unittest.TestCase):
    """Classify real merge conflicts separately from failing commit hooks."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        # The host shell can carry a half-configured GIT_CONFIG_COUNT; isolate
        # every Git child (including the Pipeline's) from that ambient state.
        self.git_config_count = os.environ.pop("GIT_CONFIG_COUNT", None)
        if self.git_config_count is not None:
            self.addCleanup(
                lambda: os.environ.__setitem__("GIT_CONFIG_COUNT", self.git_config_count)
            )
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

    def git(
        self, *args: str, cwd: Path | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", "-C", str(cwd or self.workspace), *args],
            text=True,
            capture_output=True,
            check=False,
        )
        if check and result.returncode != 0:
            raise AssertionError(
                f"git {' '.join(args)} failed: {result.stderr or result.stdout}"
            )
        return result

    def output(self, *args: str, cwd: Path | None = None) -> str:
        return self.git(*args, cwd=cwd).stdout.strip()

    @staticmethod
    def accept(code: str) -> dict:
        return {
            "type": "command",
            "argv": [sys.executable, "-c", code],
            "timeout_seconds": 5,
        }

    def hook_path(self) -> Path:
        return self.workspace / ".git" / "hooks" / "pre-merge-commit"

    def install_hook(self, script: str) -> Path:
        path = self.hook_path()
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)
        return path

    def submit(self, steps: list[dict], *, isolation: str, accept: dict | None = None) -> dict:
        document = {
            "title": f"{isolation} merge failures",
            "workspace": str(self.workspace),
            "isolation": isolation,
            "steps": steps,
        }
        if accept is not None:
            document["accept"] = accept
        return submit_pipeline(document, self.data_dir)

    def settle_all(self, count: int) -> None:
        for _ in range(count):
            claimed = claim_task("mid", "merge-failures", self.data_dir)
            assert claimed is not None
            submit_task(claimed["id"], claimed["attempt_id"], "ok", "ok", self.data_dir)

    def branch_exists(self, branch: str) -> bool:
        return (
            self.git("show-ref", "--verify", f"refs/heads/{branch}", check=False).returncode
            == 0
        )

    def merge_head_exists(self) -> bool:
        return self.git("rev-parse", "--verify", "MERGE_HEAD", check=False).returncode == 0

    def working_tree_clean(self) -> bool:
        return not self.output("status", "--porcelain", "--untracked-files=all")

    def test_worktree_conflict_lists_unmerged_file_and_keeps_branch(self) -> None:
        pipeline = self.submit(
            [
                {
                    "id": "left",
                    "title": "left",
                    "prompt": "write left",
                    "mode": "write",
                    "accept": self.accept(
                        "from pathlib import Path; "
                        "Path('shared.txt').write_text('left', encoding='utf-8')"
                    ),
                },
                {
                    "id": "right",
                    "title": "right",
                    "prompt": "write right",
                    "mode": "write",
                    "accept": self.accept(
                        "from pathlib import Path; "
                        "Path('shared.txt').write_text('right', encoding='utf-8')"
                    ),
                },
            ],
            isolation="worktree",
        )
        self.settle_all(2)
        saved = load_pipeline(pipeline["id"], self.data_dir)
        left, right = saved["steps"]

        self.assertEqual(saved["status"], "blocked")
        self.assertEqual(saved["error"], "合并冲突: shared.txt")
        self.assertNotIn("hook", saved["error"])
        self.assertEqual([item["step"] for item in saved["merge"]["merged"]], ["left"])

        # The accepted first commit and every branch survive the rollback.
        self.assertEqual(
            self.git("merge-base", "--is-ancestor", left["commit"], "HEAD", check=False).returncode,
            0,
        )
        self.assertNotEqual(
            self.git("merge-base", "--is-ancestor", right["commit"], "HEAD", check=False).returncode,
            0,
        )
        self.assertTrue(self.branch_exists(left["worktree"]["branch"]))
        self.assertTrue(self.branch_exists(right["worktree"]["branch"]))
        self.assertTrue(Path(left["worktree"]["path"]).is_dir())
        self.assertTrue(Path(right["worktree"]["path"]).is_dir())

        # The failed merge is rolled back to a retryable, conflict-free scene.
        self.assertFalse(self.merge_head_exists())
        self.assertTrue(self.working_tree_clean())
        self.assertEqual(
            (self.workspace / "shared.txt").read_text(encoding="utf-8"), "left"
        )

    def test_worktree_hook_failure_keeps_stderr_stage_and_retries(self) -> None:
        hook = self.install_hook(
            "#!/bin/sh\n"
            'count_file="$(git rev-parse --git-path tb-merge-hook-count)"\n'
            "count=0\n"
            'if [ -f "$count_file" ]; then count=$(cat "$count_file"); fi\n'
            "count=$((count + 1))\n"
            'printf "%s\\n" "$count" > "$count_file"\n'
            'if [ "$count" -eq 2 ]; then\n'
            '  echo "hook rejected the right merge" >&2\n'
            "  exit 1\n"
            "fi\n"
            "exit 0\n"
        )
        pipeline = self.submit(
            [
                {
                    "id": "left",
                    "title": "left",
                    "prompt": "write left.txt",
                    "mode": "write",
                    "accept": self.accept(
                        "from pathlib import Path; Path('left.txt').write_text('left')"
                    ),
                },
                {
                    "id": "right",
                    "title": "right",
                    "prompt": "write right.txt",
                    "mode": "write",
                    "needs": ["left"],
                    "accept": self.accept(
                        "from pathlib import Path; Path('right.txt').write_text('right')"
                    ),
                },
            ],
            isolation="worktree",
            accept={"type": "files", "paths": ["left.txt", "right.txt"]},
        )
        self.settle_all(2)
        saved = load_pipeline(pipeline["id"], self.data_dir)
        left, right = saved["steps"]

        # MERGE_HEAD exists, but the index has no unmerged path: this is a
        # commit-stage hook failure, not a conflict.
        self.assertEqual(saved["status"], "blocked")
        self.assertIn("hook rejected the right merge", saved["error"])
        self.assertIn("提交阶段", saved["error"])
        self.assertNotIn("合并冲突", saved["error"])
        self.assertNotIn("无法识别冲突文件", saved["error"])
        self.assertEqual(saved["gate"]["status"], "failed")
        self.assertIn("hook rejected the right merge", saved["gate"]["output"])
        self.assertEqual([item["step"] for item in saved["merge"]["merged"]], ["left"])

        # Accepted commit, branches, and worktrees remain for inspection.
        self.assertEqual(
            self.git("merge-base", "--is-ancestor", left["commit"], "HEAD", check=False).returncode,
            0,
        )
        self.assertNotEqual(
            self.git("merge-base", "--is-ancestor", right["commit"], "HEAD", check=False).returncode,
            0,
        )
        for step in (left, right):
            self.assertTrue(self.branch_exists(step["worktree"]["branch"]))
            self.assertTrue(Path(step["worktree"]["path"]).is_dir())
        self.assertFalse(self.merge_head_exists())
        self.assertTrue(self.working_tree_clean())

        # The hook fails exactly once; retry without disabling or editing it.
        hook_script = hook.read_text(encoding="utf-8")
        retried = retry_pipeline(pipeline["id"], self.data_dir)

        self.assertEqual(retried["status"], "done")
        self.assertEqual(retried["gate"]["status"], "passed")
        self.assertTrue((self.workspace / "left.txt").is_file())
        self.assertTrue((self.workspace / "right.txt").is_file())
        self.assertEqual(
            self.git("merge-base", "--is-ancestor", right["commit"], "HEAD", check=False).returncode,
            0,
        )
        self.assertIn("right", [item["step"] for item in retried["merge"]["merged"]])
        self.assertTrue(hook.is_file())
        self.assertTrue(os.access(hook, os.X_OK))
        self.assertEqual(hook.read_text(encoding="utf-8"), hook_script)
        self.assertEqual(retried["merge"]["leftover"], [])
        for step in (left, right):
            self.assertFalse(Path(step["worktree"]["path"]).exists())

    def test_shared_worktree_conflict_lists_unmerged_file(self) -> None:
        pipeline = self.submit(
            [
                {
                    "id": "write",
                    "title": "write",
                    "prompt": "write shared.txt",
                    "mode": "write",
                    "accept": self.accept(
                        "from pathlib import Path; "
                        "Path('shared.txt').write_text('branch', encoding='utf-8')"
                    ),
                }
            ],
            isolation="shared_worktree",
        )
        shared = Path(pipeline["worktree"]["path"])
        # Diverge the target branch before the final merge, producing a real
        # content conflict in the shared checkout.
        (self.workspace / "shared.txt").write_text("main\n", encoding="utf-8")
        self.git("add", "shared.txt")
        self.git("commit", "-m", "main side")
        self.settle_all(1)

        saved = load_pipeline(pipeline["id"], self.data_dir)
        step = saved["steps"][0]
        self.assertEqual(saved["status"], "blocked")
        self.assertEqual(saved["error"], "合并冲突: shared.txt")
        self.assertNotIn("hook", saved["error"])
        self.assertEqual(saved["merge"]["merged"], [])

        self.assertFalse(self.merge_head_exists())
        self.assertTrue(self.working_tree_clean())
        self.assertEqual(
            (self.workspace / "shared.txt").read_text(encoding="utf-8"), "main\n"
        )
        self.assertTrue(shared.is_dir())
        self.assertTrue(self.branch_exists(pipeline["worktree"]["branch"]))
        self.assertNotEqual(
            self.git("merge-base", "--is-ancestor", step["commit"], "HEAD", check=False).returncode,
            0,
        )

    def test_shared_worktree_hook_failure_keeps_stderr_stage_and_retries(self) -> None:
        marker = self.workspace / ".git" / "tb-merge-hook-attempted"
        self.install_hook(
            "#!/bin/sh\n"
            f'marker="{marker}"\n'
            'if [ ! -e "$marker" ]; then\n'
            '  : > "$marker"\n'
            '  echo "shared hook blocked the merge" >&2\n'
            "  exit 1\n"
            "fi\n"
            "exit 0\n"
        )
        pipeline = self.submit(
            [
                {
                    "id": "write",
                    "title": "write",
                    "prompt": "write shared.txt",
                    "mode": "write",
                    "accept": self.accept(
                        "from pathlib import Path; "
                        "Path('shared.txt').write_text('branch', encoding='utf-8')"
                    ),
                }
            ],
            isolation="shared_worktree",
            accept={"type": "files", "paths": ["shared.txt"]},
        )
        shared = Path(pipeline["worktree"]["path"])
        self.settle_all(1)
        saved = load_pipeline(pipeline["id"], self.data_dir)
        step = saved["steps"][0]

        self.assertEqual(saved["status"], "blocked")
        self.assertIn("shared hook blocked the merge", saved["error"])
        self.assertIn("提交阶段", saved["error"])
        self.assertNotIn("合并冲突", saved["error"])
        self.assertNotIn("无法识别冲突文件", saved["error"])
        self.assertEqual(saved["gate"]["status"], "failed")
        self.assertEqual(saved["merge"]["merged"], [])

        # The shared branch/worktree and the accepted step commit survive.
        self.assertTrue(shared.is_dir())
        self.assertTrue(self.branch_exists(pipeline["worktree"]["branch"]))
        self.assertNotEqual(
            self.git("merge-base", "--is-ancestor", step["commit"], "HEAD", check=False).returncode,
            0,
        )
        self.assertFalse(self.merge_head_exists())
        self.assertTrue(self.working_tree_clean())

        # The same hook is still installed; on retry it is allowed to pass.
        retried = retry_pipeline(pipeline["id"], self.data_dir)
        self.assertEqual(retried["status"], "done")
        self.assertEqual(retried["gate"]["status"], "passed")
        self.assertTrue((self.workspace / "shared.txt").is_file())
        self.assertEqual(
            (self.workspace / "shared.txt").read_text(encoding="utf-8"), "branch"
        )
        self.assertEqual(
            self.git("merge-base", "--is-ancestor", step["commit"], "HEAD", check=False).returncode,
            0,
        )
        self.assertEqual([item["step"] for item in retried["merge"]["merged"]], ["shared"])
        self.assertTrue(self.hook_path().is_file())
        self.assertTrue(os.access(self.hook_path(), os.X_OK))
        self.assertTrue(marker.is_file())
        self.assertFalse(shared.exists())
        self.assertEqual(retried["merge"]["leftover"], [])


if __name__ == "__main__":
    unittest.main()
