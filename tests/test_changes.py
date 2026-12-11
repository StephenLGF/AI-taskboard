from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from tb import changes
from tb.changes import diff, snapshot
from tb.handoff import claim_task, submit_task
from tb.pipeline import load_pipeline, submit_pipeline


class SnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()

    def write(self, relative: str, text: str = "x") -> Path:
        path = self.workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_snapshot_records_regular_files_and_skips_ignored_directories(self) -> None:
        kept = self.write("keep.txt", "abc")
        nested = self.write("src/nested.txt", "nested")
        self.write(".git/config", "git")
        self.write("node_modules/pkg/index.js", "js")
        self.write("src/node_modules/dep.js", "js")
        self.write("__pycache__/mod.pyc", "pyc")
        self.write(".venv/pyvenv.cfg", "venv")
        self.write("dist/out.bin", "dist")
        self.write("build/out.o", "build")
        self.write(".tb/state.json", "{}")

        result = snapshot(self.workspace)

        self.assertEqual(set(result), {"keep.txt", "src/nested.txt"})
        self.assertEqual(result["keep.txt"], [kept.stat().st_size, kept.stat().st_mtime_ns])
        self.assertEqual(result["src/nested.txt"], [nested.stat().st_size, nested.stat().st_mtime_ns])

    def test_diff_reports_added_modified_and_deleted(self) -> None:
        before = {
            "same.txt": [1, 10],
            "modified.txt": [2, 20],
            "deleted.txt": [3, 30],
        }
        after = {
            "same.txt": [1, 10],
            "modified.txt": [2, 21],
            "added.txt": [4, 40],
        }

        result = diff(before, after)

        self.assertEqual(result["added"], ["added.txt"])
        self.assertEqual(result["modified"], ["modified.txt"])
        self.assertEqual(result["deleted"], ["deleted.txt"])
        self.assertEqual(result["counts"], {"added": 1, "modified": 1, "deleted": 1})

    def test_diff_sorts_and_caps_each_category_but_counts_all(self) -> None:
        before = {f"old-{index:03d}.txt": [1, 1] for index in range(201)}
        after = {f"new-{index:03d}.txt": [1, 1] for index in range(201)}

        result = diff(before, after)

        self.assertEqual(result["added"], [f"new-{index:03d}.txt" for index in range(200)])
        self.assertEqual(result["deleted"], [f"old-{index:03d}.txt" for index in range(200)])
        self.assertEqual(result["counts"], {"added": 201, "modified": 0, "deleted": 201})

    def test_snapshot_over_file_limit_is_empty(self) -> None:
        with mock.patch.object(changes, "MAX_FILES", 2):
            self.write("one.txt")
            self.write("two.txt")
            self.assertNotEqual(snapshot(self.workspace), {})
            self.write("three.txt")
            self.assertEqual(snapshot(self.workspace), {})


class PipelineChangesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()

    def command_accept(self, code: str) -> dict:
        return {
            "type": "command",
            "argv": [sys.executable, "-c", code],
            "timeout_seconds": 2,
        }

    def submit_single_step(self, document: dict, artifact: str, result: str) -> dict:
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            pipeline = submit_pipeline(document, self.data_dir)
            claimed = claim_task("mid", "external-agent", self.data_dir)
            assert claimed is not None
            submit_task(claimed["id"], claimed["attempt_id"], artifact, result, self.data_dir)
        return {step["id"]: step for step in load_pipeline(pipeline["id"], self.data_dir)["steps"]}

    def test_done_step_records_changes_after_deliverable_check(self) -> None:
        (self.workspace / "existing.txt").write_text("old", encoding="utf-8")
        (self.workspace / "gone.txt").write_text("bye", encoding="utf-8")
        code = (
            "from pathlib import Path; import sys; "
            "assert sys.stdin.read() == 'ok'; "
            "Path('existing.txt').write_text('new content', encoding='utf-8'); "
            "Path('created.txt').write_text('created', encoding='utf-8'); "
            "Path('gone.txt').unlink()"
        )
        document = {
            "title": "changes on done",
            "workspace": str(self.workspace),
            "steps": [{
                "id": "write",
                "title": "write",
                "prompt": "write it",
                "accept": self.command_accept(code),
            }],
        }

        steps = self.submit_single_step(document, "ok", "ok")

        step = steps["write"]
        self.assertEqual(step["status"], "done")
        self.assertNotIn("baseline", step)
        self.assertEqual(step["changes"], {
            "added": ["created.txt"],
            "modified": ["existing.txt"],
            "deleted": ["gone.txt"],
            "counts": {"added": 1, "modified": 1, "deleted": 1},
        })

    def test_rejected_step_also_records_changes(self) -> None:
        code = (
            "from pathlib import Path; "
            "Path('side.txt').write_text('side effect', encoding='utf-8'); "
            "raise SystemExit(7)"
        )
        document = {
            "title": "changes on rejection",
            "workspace": str(self.workspace),
            "steps": [{
                "id": "fix",
                "title": "fix",
                "prompt": "fix it",
                "accept": self.command_accept(code),
            }],
        }

        steps = self.submit_single_step(document, "candidate.patch", "candidate")

        step = steps["fix"]
        self.assertEqual(step["status"], "rejected")
        self.assertNotIn("baseline", step)
        self.assertEqual(step["changes"], {
            "added": ["side.txt"],
            "modified": [],
            "deleted": [],
            "counts": {"added": 1, "modified": 0, "deleted": 0},
        })


if __name__ == "__main__":
    unittest.main()
