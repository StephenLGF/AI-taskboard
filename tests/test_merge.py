from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tb.handoff import claim_task, submit_task
from tb.pipeline import _run_gate, _save, load_pipeline, submit_pipeline


class MergePipelineTests(unittest.TestCase):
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

    def claim_and_submit(self, artifact: str = "ok") -> dict:
        claimed = claim_task("mid", "merge-test", self.data_dir)
        assert claimed is not None
        submit_task(claimed["id"], claimed["attempt_id"], artifact, artifact, self.data_dir)
        return claimed

    def settle_all(self, count: int) -> None:
        for _ in range(count):
            self.claim_and_submit()

    def worktree_paths(self) -> list[str]:
        listing = self.git("worktree", "list", "--porcelain")
        return [
            str(Path(line.removeprefix("worktree ")).resolve())
            for line in listing.splitlines()
            if line.startswith("worktree ")
        ]

    def test_two_worktrees_merge_in_topological_order_and_clean_up(self) -> None:
        pipeline = self.submit({
            "title": "ordered merges",
            "workspace": str(self.workspace),
            "isolation": "worktree",
            "accept": {"type": "files", "paths": ["first.txt", "second.txt"]},
            # Declared out of order to prove the merge follows dependencies.
            "steps": [
                {
                    "id": "second",
                    "title": "second",
                    "prompt": "write second.txt",
                    "mode": "write",
                    "needs": ["first"],
                    "accept": self.command_accept(
                        "from pathlib import Path; "
                        "Path('second.txt').write_text('second', encoding='utf-8')"
                    ),
                },
                {
                    "id": "first",
                    "title": "first",
                    "prompt": "write first.txt",
                    "mode": "write",
                    "accept": self.command_accept(
                        "from pathlib import Path; "
                        "Path('first.txt').write_text('first', encoding='utf-8')"
                    ),
                },
            ],
        })
        self.settle_all(2)
        saved = load_pipeline(pipeline["id"], self.data_dir)

        self.assertEqual(saved["status"], "done")
        self.assertEqual(saved["gate"]["status"], "passed")
        self.assertTrue((self.workspace / "first.txt").is_file())
        self.assertTrue((self.workspace / "second.txt").is_file())
        self.assertEqual(
            (self.workspace / "first.txt").read_text(encoding="utf-8"), "first"
        )
        self.assertEqual(
            (self.workspace / "second.txt").read_text(encoding="utf-8"), "second"
        )

        merged = saved["merge"]["merged"]
        self.assertEqual([item["step"] for item in merged], ["first", "second"])
        for item in merged:
            step = next(step for step in saved["steps"] if step["id"] == item["step"])
            self.assertEqual(item["branch"], step["worktree"]["branch"])
            self.assertEqual(item["commit"], step["commit"])
        self.assertIsNotNone(saved["merge"]["merged_at"])
        self.assertEqual(saved["merge"]["leftover"], [])

        subjects = self.git("log", "--first-parent", "--format=%s", "-n", "3").splitlines()
        self.assertEqual(
            subjects[:2],
            [
                f"tb merge {pipeline['id']}/second",
                f"tb merge {pipeline['id']}/first",
            ],
        )
        self.assertEqual(
            len(self.git("log", "--merges", "--format=%H").splitlines()), 2
        )

        self.assertEqual(self.worktree_paths(), [str(self.workspace.resolve())])
        for step in saved["steps"]:
            self.assertFalse(Path(step["worktree"]["path"]).exists())
        branches = self.git("branch", "--format=%(refname:short)").splitlines()
        self.assertIn(f"tb/{pipeline['id']}/first", branches)
        self.assertIn(f"tb/{pipeline['id']}/second", branches)

    def test_allowed_rejection_preserves_failed_worktree_and_merges_success(self) -> None:
        pipeline = self.submit({
            "title": "independent fixes",
            "workspace": str(self.workspace),
            "isolation": "worktree",
            "accept": {"type": "files", "paths": ["accepted.txt"]},
            "steps": [
                {
                    "id": "optional", "title": "optional", "prompt": "try optional fix",
                    "mode": "write", "allow_failure": True,
                    "accept": self.command_accept(
                        "from pathlib import Path; Path('draft.txt').write_text('draft'); raise SystemExit(1)"
                    ),
                },
                {
                    "id": "next", "title": "next", "prompt": "write accepted.txt",
                    "mode": "write", "needs": ["optional"],
                    "accept": self.command_accept(
                        "from pathlib import Path; Path('accepted.txt').write_text('accepted')"
                    ),
                },
            ],
        })
        self.settle_all(2)
        saved = load_pipeline(pipeline["id"], self.data_dir)
        optional, success = saved["steps"]
        self.assertEqual(saved["status"], "done")
        self.assertEqual(saved["gate"]["status"], "passed")
        self.assertEqual(optional["status"], "rejected")
        self.assertEqual(success["status"], "done")
        self.assertFalse((self.workspace / "draft.txt").exists())
        self.assertTrue((self.workspace / "accepted.txt").is_file())
        self.assertEqual(saved["merge"]["retained"], [optional["worktree"]["path"]])
        self.assertTrue((Path(optional["worktree"]["path"]) / "draft.txt").is_file())
        self.assertFalse(Path(success["worktree"]["path"]).exists())

    def test_conflict_blocks_pipeline_and_aborts_the_merge(self) -> None:
        pipeline = self.submit({
            "title": "conflicting writes",
            "workspace": str(self.workspace),
            "isolation": "worktree",
            "steps": [
                {
                    "id": "left",
                    "title": "left",
                    "prompt": "write left",
                    "mode": "write",
                    "accept": self.command_accept(
                        "from pathlib import Path; "
                        "Path('shared.txt').write_text('left', encoding='utf-8')"
                    ),
                },
                {
                    "id": "right",
                    "title": "right",
                    "prompt": "write right",
                    "mode": "write",
                    "accept": self.command_accept(
                        "from pathlib import Path; "
                        "Path('shared.txt').write_text('right', encoding='utf-8')"
                    ),
                },
            ],
        })
        self.settle_all(2)
        saved = load_pipeline(pipeline["id"], self.data_dir)

        self.assertEqual({step["status"] for step in saved["steps"]}, {"done"})
        self.assertEqual(saved["status"], "blocked")
        self.assertEqual(saved["error"], "合并冲突: shared.txt")
        self.assertIn("shared.txt", saved["error"])
        self.assertEqual(saved["gate"]["status"], "failed")
        self.assertEqual(
            [item["step"] for item in saved["merge"]["merged"]], ["left"]
        )
        self.assertEqual(
            (self.workspace / "shared.txt").read_text(encoding="utf-8"), "left"
        )

        status = subprocess.run(
            ["git", "-C", str(self.workspace), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotIn("UU", status.stdout)
        merge_head = subprocess.run(
            ["git", "-C", str(self.workspace), "rev-parse", "--verify", "MERGE_HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(merge_head.returncode, 0)

        # A conflict needs manual handling, so its checkouts must survive.
        for step in saved["steps"]:
            self.assertTrue(Path(step["worktree"]["path"]).is_dir())

    def test_excluding_one_branch_commit_blocks_with_step_error(self) -> None:
        with mock.patch("tb.pipeline._run_gate", lambda *_args: None):
            pipeline = self.submit({
                "title": "missing merge",
                "workspace": str(self.workspace),
                "isolation": "worktree",
                "steps": [
                    {
                        "id": "first",
                        "title": "first",
                        "prompt": "write first.txt",
                        "mode": "write",
                        "accept": self.command_accept(
                            "from pathlib import Path; "
                            "Path('first.txt').write_text('first', encoding='utf-8')"
                        ),
                    },
                    {
                        "id": "second",
                        "title": "second",
                        "prompt": "write second.txt",
                        "mode": "write",
                        "needs": ["first"],
                        "accept": self.command_accept(
                            "from pathlib import Path; "
                            "Path('second.txt').write_text('second', encoding='utf-8')"
                        ),
                    },
                ],
            })
            self.settle_all(2)
        saved = load_pipeline(pipeline["id"], self.data_dir)
        self.assertEqual({step["status"] for step in saved["steps"]}, {"done"})
        self.assertNotIn("merge", saved)

        first = next(step for step in saved["steps"] if step["id"] == "first")
        second = next(step for step in saved["steps"] if step["id"] == "second")
        # Merge only the first branch by hand: the second commit stays outside
        # the main workspace, exactly the "forgot one branch" failure case.
        self.git(
            "merge", "--no-ff", first["worktree"]["branch"],
            "-m", f"tb merge {pipeline['id']}/first",
        )

        with mock.patch("tb.pipeline._merge_worktree_steps", lambda _pipeline: ([], None)):
            _run_gate(saved, self.data_dir)
        _save(saved, self.data_dir)
        reloaded = load_pipeline(pipeline["id"], self.data_dir)

        self.assertEqual(reloaded["status"], "blocked")
        self.assertEqual(
            reloaded["error"], "步骤 second 的提交没有并入主工作区"
        )
        self.assertEqual(reloaded["gate"]["status"], "failed")
        self.assertFalse((self.workspace / "second.txt").exists())
        self.assertIn(
            "没有并入主工作区",
            reloaded["error"],
        )


if __name__ == "__main__":
    unittest.main()
