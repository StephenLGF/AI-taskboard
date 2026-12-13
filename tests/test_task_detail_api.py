from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tb.paths import ensure_layout
from tb.plugin_api import MAX_FILE_PREVIEW_BYTES
from tb.store import claim_next, enqueue_task


ROOT = Path(__file__).resolve().parents[1]
STEP_FIELDS = {
    "id",
    "title",
    "status",
    "tier",
    "items",
    "deliverables",
    "files",
    "changes",
    "artifact",
    "accept",
    "scope",
    "error",
}
EMPTY_EXECUTION = {
    "attempt_id": "",
    "found": False,
    "event_count": 0,
    "tool_calls": 0,
    "event_types": {},
    "events": [],
    "stderr_tail": "",
    "truncated": False,
}


class TaskDetailApiTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-task-detail-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.data_dir = self.root / "data"
        ensure_layout(self.data_dir)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()

    def environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        env["TB_DATA_DIR"] = str(self.data_dir)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        old_pythonpath = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(ROOT) + (os.pathsep + old_pythonpath if old_pythonpath else "")
        return env

    def api_raw(self, payload: dict) -> tuple[dict, str]:
        process = subprocess.run(
            [sys.executable, "-m", "tb", "api"],
            cwd=ROOT,
            env=self.environment(),
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, "")
        self.assertEqual(len(process.stdout.splitlines()), 1, process.stdout)
        response = json.loads(process.stdout)
        self.assertIsInstance(response, dict)
        return response, process.stdout

    def task_detail(self, task_id: str) -> tuple[dict, str]:
        response, raw = self.api_raw({"action": "task", "id": task_id})
        self.assertTrue(response.get("ok"), response)
        return response["data"], raw

    def write_pipeline(self, pipeline_id: str, steps: list[dict], *, raw: str | None = None) -> None:
        path = self.data_dir / "pipelines" / f"{pipeline_id}.json"
        if raw is not None:
            path.write_text(raw, encoding="utf-8")
            return
        path.write_text(
            json.dumps(
                {"id": pipeline_id, "title": pipeline_id, "status": "done", "steps": steps},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def write_events(self, task: dict, attempt_id: str, events: list[dict]) -> None:
        run_dir = self.data_dir / "runs" / str(task["id"])
        run_dir.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(event, ensure_ascii=False) for event in events]
        (run_dir / f"{attempt_id}.events.jsonl").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )

    def enqueue_step_task(self, pipeline_id: str = "pl-detail", step_id: str = "build") -> dict:
        return enqueue_task(
            "mid",
            "Pipeline step detail",
            "Build the step output",
            self.data_dir,
            meta={
                "workspace": str(self.workspace),
                "pipeline_id": pipeline_id,
                "step_id": step_id,
            },
        )

    def test_task_detail_includes_execution_and_step_snapshot(self) -> None:
        secret = "task-detail-must-not-expose-this-secret"
        task = self.enqueue_step_task()
        claimed = claim_next(None, "test-worker", self.data_dir)
        self.assertIsNotNone(claimed)
        assert claimed is not None
        self.assertEqual(claimed["id"], task["id"])
        attempt_id = str(claimed["attempt_id"])
        self.assertTrue(attempt_id)

        self.write_events(
            claimed,
            attempt_id,
            [
                {"type": "system", "subtype": "init"},
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {"type": "text", "text": "working"},
                            {
                                "type": "tool_use",
                                "name": "Bash",
                                "input": {"command": "python3 -m unittest"},
                            },
                        ]
                    },
                },
                {"type": "tool_call", "name": "Read", "input": {"file_path": "README.md"}},
                {"type": "result", "subtype": "success", "result": "done"},
            ],
        )
        self.write_pipeline("pl-detail", [{
            "id": "build",
            "title": "Build",
            "status": "done",
            "tier": "high",
            "prompt": secret,
            "deliverables": ["dist/out.txt"],
            "files": [{"path": "dist/out.txt", "size": 12}],
            "changes": {"created": ["dist/out.txt"], "modified": [], "deleted": []},
            "artifact": "build artifact",
            "accept": {"type": "text", "token": secret},
            "scope": ["dist/"],
            "error": None,
            "api_key": secret,
        }])

        detail, raw = self.task_detail(task["id"])  # type: ignore[arg-type]
        execution = detail["execution"]
        step = detail["step"]

        self.assertTrue(execution["found"])
        self.assertEqual(execution["attempt_id"], attempt_id)
        self.assertEqual(execution["tool_calls"], 2)
        self.assertIsInstance(execution["events"], list)
        self.assertEqual(set(step), STEP_FIELDS)
        self.assertEqual(step["id"], "build")
        self.assertEqual(step["tier"], "high")
        self.assertEqual(step["files"], [{"path": "dist/out.txt", "size": 12}])
        self.assertEqual(
            step["changes"],
            {"created": ["dist/out.txt"], "modified": [], "deleted": []},
        )
        self.assertEqual(step["accept"], {"type": "text"})
        self.assertNotIn("prompt", step)
        self.assertNotIn(secret, raw)

    def test_task_detail_step_is_null_when_pipeline_or_step_is_missing(self) -> None:
        missing_pipeline = self.enqueue_step_task("pl-missing", "build")
        self.write_pipeline("pl-present", [{
            "id": "other", "title": "Other", "status": "done", "tier": "mid",
        }])
        missing_step = self.enqueue_step_task("pl-present", "absent")
        self.write_pipeline("pl-broken", [], raw="{not-json")
        malformed = self.enqueue_step_task("pl-broken", "build")

        for task in (missing_pipeline, missing_step, malformed):
            with self.subTest(task=task["id"]):
                detail, _ = self.task_detail(task["id"])  # type: ignore[arg-type]
                self.assertIsNone(detail["step"])
                self.assertFalse(detail["execution"]["found"])
                self.assertEqual(detail["id"], task["id"])

    def test_task_detail_without_attempt_returns_safe_empty_execution(self) -> None:
        task = enqueue_task(
            "low",
            "No attempt yet",
            "Nothing ran",
            self.data_dir,
            meta={"workspace": str(self.workspace)},
        )

        detail, _ = self.task_detail(task["id"])  # type: ignore[arg-type]

        self.assertEqual(detail["execution"], EMPTY_EXECUTION)
        self.assertIsNone(detail["step"])
        self.assertEqual(detail["status"], "pending")

    # --- Read-only workspace file preview ---------------------------------

    def workspace_task(self) -> dict:
        return enqueue_task(
            "low",
            "Preview a deliverable",
            "Read a coverage file",
            self.data_dir,
            meta={"workspace": str(self.workspace)},
        )

    def host_artifact_task(self) -> dict:
        return enqueue_task(
            "high",
            "Preview a Host artifact",
            "Read the persisted judgment",
            self.data_dir,
            meta={
                "workspace": str(self.workspace),
                "pipeline_id": "pl-artifact",
                "step_id": "assess",
            },
        )

    def file_action(
        self, task_id: str, path: str, *, host_artifact: bool = False,
    ) -> tuple[dict, dict | None, str]:
        request = {"action": "file", "id": task_id, "path": path}
        if host_artifact:
            request["host_artifact"] = True
        response, raw = self.api_raw(request)
        self.assertIsInstance(response.get("ok"), bool)
        return response, response.get("data"), raw

    def test_file_action_reads_workspace_text_and_reports_size(self) -> None:
        task = self.workspace_task()
        payload = {"rows": [{"code": "H-133", "verdict": "部分覆盖"}]}
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        (self.workspace / "coverage.json").write_text(text, encoding="utf-8")

        response, data, raw = self.file_action(task["id"], "coverage.json")  # type: ignore[arg-type]

        self.assertTrue(response["ok"], response)
        self.assertEqual(data["path"], "coverage.json")
        self.assertEqual(data["content"], text)
        self.assertEqual(data["size"], len(text.encode("utf-8")))
        self.assertFalse(data["truncated"])
        self.assertFalse(data["binary"])
        self.assertNotIn("attempt_id", raw)

    def test_file_action_rejects_paths_outside_the_workspace(self) -> None:
        task = self.workspace_task()
        outside = self.root / "outside.txt"
        outside.write_text("secret", encoding="utf-8")
        (self.workspace / "link.txt").symlink_to(outside)

        for path in ("../outside.txt", str(outside), "/etc/hosts", "link.txt"):
            with self.subTest(path=path):
                response, data, _ = self.file_action(task["id"], path)  # type: ignore[arg-type]
                self.assertFalse(response["ok"], response)
                self.assertEqual(response["error"]["code"], "BAD_REQUEST")
                self.assertIsNone(data)

    def test_file_action_reads_only_the_current_steps_host_artifact(self) -> None:
        task = self.host_artifact_task()
        artifact = self.data_dir / "artifacts" / "pl-artifact" / "assess.txt"
        artifact.parent.mkdir(parents=True)
        artifact.write_text("H-207：成立、可修复\n", encoding="utf-8")

        response, data, _ = self.file_action(task["id"], str(artifact), host_artifact=True)

        self.assertTrue(response["ok"], response)
        self.assertEqual(data["path"], str(artifact))
        self.assertEqual(data["content"], "H-207：成立、可修复\n")
        self.assertFalse(data["binary"])

    def test_file_action_rejects_host_artifact_scope_escapes(self) -> None:
        task = self.host_artifact_task()
        artifact = self.data_dir / "artifacts" / "pl-artifact" / "assess.txt"
        artifact.parent.mkdir(parents=True)
        artifact.write_text("allowed", encoding="utf-8")
        other = self.data_dir / "artifacts" / "pl-other" / "assess.txt"
        other.parent.mkdir(parents=True)
        other.write_text("other pipeline", encoding="utf-8")
        outside = self.root / "outside.txt"
        outside.write_text("secret", encoding="utf-8")
        link = artifact.with_name("link.txt")
        link.symlink_to(outside)

        paths = [
            str(other),
            str(artifact.with_name("other-step.txt")),
            str(artifact.with_suffix(".md")),
            str(outside),
            str(link),
            "artifacts/pl-artifact/assess.txt",
        ]
        for path in paths:
            with self.subTest(path=path):
                response, data, _ = self.file_action(task["id"], path, host_artifact=True)
                self.assertFalse(response["ok"], response)
                self.assertEqual(response["error"]["code"], "BAD_REQUEST")
                self.assertIsNone(data)

        artifact.unlink()
        artifact.symlink_to(outside)
        response, data, _ = self.file_action(task["id"], str(artifact), host_artifact=True)
        self.assertFalse(response["ok"], response)
        self.assertEqual(response["error"]["code"], "BAD_REQUEST")
        self.assertIsNone(data)

    def test_file_action_reports_missing_files_and_unknown_tasks(self) -> None:
        task = self.workspace_task()

        response, _, _ = self.file_action(task["id"], "missing.json")  # type: ignore[arg-type]
        self.assertFalse(response["ok"], response)
        self.assertEqual(response["error"]["code"], "NOT_FOUND")

        response, _, _ = self.file_action("no-such-task", "coverage.json")
        self.assertFalse(response["ok"], response)
        self.assertEqual(response["error"]["code"], "NOT_FOUND")

        response, _, _ = self.file_action(task["id"], "  ")  # type: ignore[arg-type]
        self.assertFalse(response["ok"], response)
        self.assertEqual(response["error"]["code"], "BAD_REQUEST")

    def test_file_action_marks_binary_and_truncates_large_files(self) -> None:
        task = self.workspace_task()
        (self.workspace / "blob.bin").write_bytes(b"\x00binary")
        large = "a" * (MAX_FILE_PREVIEW_BYTES + 1024)
        (self.workspace / "large.txt").write_text(large, encoding="utf-8")

        _, blob, _ = self.file_action(task["id"], "blob.bin")  # type: ignore[arg-type]
        self.assertTrue(blob["binary"])
        self.assertEqual(blob["content"], "")

        _, big, _ = self.file_action(task["id"], "large.txt")  # type: ignore[arg-type]
        self.assertTrue(big["truncated"])
        self.assertEqual(len(big["content"]), MAX_FILE_PREVIEW_BYTES)
        self.assertEqual(big["size"], MAX_FILE_PREVIEW_BYTES + 1024)

    def test_file_action_keeps_utf8_readable_when_the_cap_splits_a_character(self) -> None:
        task = self.workspace_task()
        text = "a" * (MAX_FILE_PREVIEW_BYTES - 2) + "界" + "b" * 1024
        (self.workspace / "unicode.txt").write_text(text, encoding="utf-8")

        response, data, raw = self.file_action(task["id"], "unicode.txt")  # type: ignore[arg-type]

        self.assertTrue(response["ok"], response)
        self.assertTrue(data["truncated"])
        self.assertFalse(data["binary"])
        self.assertEqual(data["content"][:MAX_FILE_PREVIEW_BYTES - 2], "a" * (MAX_FILE_PREVIEW_BYTES - 2))
        self.assertTrue(data["content"].endswith("\ufffd"))
        self.assertEqual(data["size"], len(text.encode("utf-8")))
        self.assertIn("\ufffd", raw)


if __name__ == "__main__":
    unittest.main()
