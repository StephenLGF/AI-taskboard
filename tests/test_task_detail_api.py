from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tb.paths import ensure_layout
from tb.store import claim_next, enqueue_task


ROOT = Path(__file__).resolve().parents[1]
STEP_FIELDS = {
    "id",
    "title",
    "status",
    "tier",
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


if __name__ == "__main__":
    unittest.main()
