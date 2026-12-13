from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from typing import Any

from tb.config import DEFAULT_CONFIG, save_config
from tb.store import claim_next, enqueue_task


ROOT = Path(__file__).resolve().parents[1]
PIPELINE_ID = "pl-wait-progress"
PROMPT_SENTINEL = "RAW-PROMPT-SENTINEL-MUST-NOT-LEAK"
FAILURE_REASON = "验收命令退出码 7: check failed"


def _step(
    step_id: str,
    status: str,
    *,
    task_id: str | None = None,
    error: str | None = None,
    allow_failure: bool = False,
) -> dict[str, Any]:
    return {
        "id": step_id,
        "title": f"步骤 {step_id}",
        "prompt": f"{PROMPT_SENTINEL} / {step_id}",
        "mode": "read",
        "status": status,
        "task_id": task_id,
        "allow_failure": allow_failure,
        "summary": None,
        "result_path": None,
        "error": error,
    }


class PipelineWaitProgressTests(unittest.TestCase):
    """Regression contract for a client-side wait timeout with live progress."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-pipeline-wait-progress-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.data = self.root / "data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()

        config = deepcopy(DEFAULT_CONFIG)
        config["auto_start_workers"] = False
        save_config(config, self.data / "config.yaml")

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

    def pipeline_file(self, pipeline_id: str) -> Path:
        return self.data / "pipelines" / f"{pipeline_id}.json"

    def write_pipeline(
        self,
        pipeline_id: str,
        *,
        status: str,
        steps: list[dict[str, Any]],
        gate: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        pipeline = {
            "id": pipeline_id,
            "title": "等待进度回归样例",
            "goal": "客户端等待超时后仍能追踪流水线进度",
            "workspace": str(self.workspace),
            "workspaces": [str(self.workspace)],
            "accept": None,
            "gate": gate,
            "error": None,
            "status": status,
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:06:00+00:00",
            "steps": steps,
        }
        path = self.pipeline_file(pipeline_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(pipeline, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return pipeline

    def read_pipeline(self, pipeline_id: str) -> dict[str, Any]:
        return json.loads(self.pipeline_file(pipeline_id).read_text(encoding="utf-8"))

    def seed_running_pipeline(self) -> dict[str, Any]:
        first = enqueue_task(
            "low",
            "运行中的步骤",
            f"{PROMPT_SENTINEL} / active",
            self.data,
            meta={
                "workspace": str(self.workspace),
                "pipeline_id": PIPELINE_ID,
                "step_id": "active",
            },
        )
        claimed = claim_next(None, "wait-progress-test", self.data, external=True)
        self.assertIsNotNone(claimed)
        assert claimed is not None
        self.assertEqual(claimed["id"], first["id"])

        second = enqueue_task(
            "low",
            "待执行步骤",
            f"{PROMPT_SENTINEL} / queued",
            self.data,
            meta={
                "workspace": str(self.workspace),
                "pipeline_id": PIPELINE_ID,
                "step_id": "queued",
            },
        )

        return self.write_pipeline(
            PIPELINE_ID,
            status="running",
            steps=[
                _step("active", "running", task_id=first["id"]),
                _step("queued", "queued", task_id=second["id"]),
                _step(
                    "optional",
                    "failed",
                    error=FAILURE_REASON,
                    allow_failure=True,
                ),
            ],
        )

    def snapshot_state(self) -> tuple[bytes, dict[str, bytes]]:
        pipeline_bytes = self.pipeline_file(PIPELINE_ID).read_bytes()
        task_files = {}
        tasks_dir = self.data / "tasks"
        if tasks_dir.exists():
            for path in sorted(tasks_dir.rglob("*.json")):
                task_files[str(path.relative_to(self.data))] = path.read_bytes()
        return pipeline_bytes, task_files

    def assert_no_prompt_leak(self, result: subprocess.CompletedProcess[str], payload: Any) -> None:
        self.assertNotIn(PROMPT_SENTINEL, result.stdout)
        self.assertNotIn(PROMPT_SENTINEL, result.stderr)

        def inspect(value: Any) -> None:
            if isinstance(value, dict):
                self.assertNotIn("prompt", value)
                for item in value.values():
                    inspect(item)
            elif isinstance(value, list):
                for item in value:
                    inspect(item)

        inspect(payload)

    def test_timeout_zero_returns_traceable_steps_and_legacy_fields(self) -> None:
        persisted = self.seed_running_pipeline()
        result = self.tb("pipeline", "wait", PIPELINE_ID, "--timeout", "0", "--json")

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr, "")

        payload = json.loads(result.stdout)
        # Existing timeout fields stay compatible.
        self.assertEqual(payload["id"], PIPELINE_ID)
        self.assertEqual(payload["status"], "timeout")
        self.assertEqual(payload["pipeline_status"], "running")
        self.assertIsInstance(payload["error"], str)
        self.assertIn("客户端", payload["error"])
        self.assertTrue(
            any(
                phrase in payload["error"]
                for phrase in (
                    "继续",
                    "仍在运行",
                    "仍在后台",
                    "不会取消",
                    "未取消",
                    "不受影响",
                    "未停止",
                )
            ),
            payload["error"],
        )

        # The new snapshot is traceable at step granularity and uses the
        # persisted pipeline statuses rather than a synthetic "running" label.
        self.assertEqual([step["id"] for step in payload["steps"]], ["active", "queued", "optional"])
        self.assertEqual(len(payload["steps"]), len(persisted["steps"]))
        for returned, stored in zip(payload["steps"], persisted["steps"]):
            self.assertEqual(returned.get("id"), stored["id"])
            self.assertEqual(returned.get("status"), stored["status"])
            self.assertEqual(returned.get("task_id"), stored.get("task_id"))
            self.assertEqual(returned.get("error"), stored.get("error"))

        self.assertIsNone(payload.get("gate"))
        self.assert_no_prompt_leak(result, payload)

    def test_client_timeout_does_not_cancel_reorder_or_mutate_state(self) -> None:
        persisted = self.seed_running_pipeline()
        before_pipeline, before_tasks = self.snapshot_state()
        before_order = [step["id"] for step in persisted["steps"]]
        before_links = [(step["id"], step.get("task_id")) for step in persisted["steps"]]

        result = self.tb("pipeline", "wait", PIPELINE_ID, "--timeout", "0", "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "timeout")
        self.assertEqual(payload["pipeline_status"], "running")

        after_pipeline, after_tasks = self.snapshot_state()
        self.assertEqual(after_pipeline, before_pipeline)
        self.assertEqual(after_tasks, before_tasks)

        saved = self.read_pipeline(PIPELINE_ID)
        self.assertEqual(saved["status"], "running")
        self.assertEqual([step["id"] for step in saved["steps"]], before_order)
        self.assertEqual(
            [(step["id"], step.get("task_id")) for step in saved["steps"]],
            before_links,
        )
        self.assertEqual(list((self.data / "tasks" / "canceled").glob("*.json")), [])
        self.assertEqual(
            [step["status"] for step in payload["steps"]],
            [step["status"] for step in saved["steps"]],
        )

    def test_step_snapshot_reuses_success_shape_and_reports_existing_gate(self) -> None:
        success_id = "pl-wait-success-shape"
        self.write_pipeline(
            success_id,
            status="done",
            steps=[_step("only", "done")],
        )
        success = self.tb("pipeline", "wait", success_id, "--timeout", "5", "--json")
        self.assertEqual(success.returncode, 0, success.stderr)
        success_step = json.loads(success.stdout)["steps"][0]
        success_keys = set(success_step)

        gate = {
            "status": "passed",
            "at": "2026-01-01T00:05:00+00:00",
            "output": "gate evidence",
        }
        gate_id = "pl-wait-gate"
        self.write_pipeline(
            gate_id,
            status="running",
            steps=[_step("active", "running")],
            gate=gate,
        )
        timed = self.tb("pipeline", "wait", gate_id, "--timeout", "0", "--json")
        self.assertEqual(timed.returncode, 1, timed.stderr)
        payload = json.loads(timed.stdout)

        self.assertEqual(payload["status"], "timeout")
        self.assertEqual(payload["pipeline_status"], "running")
        self.assertEqual(payload["gate"], gate)
        self.assertEqual(payload["steps"][0]["id"], "active")
        self.assertEqual(payload["steps"][0]["status"], "running")
        self.assertIsNone(payload["steps"][0]["task_id"])

        # Same field names as the successful summary; the timeout snapshot is
        # allowed to omit success-only detail, but it must not invent new shape.
        timeout_keys = set(payload["steps"][0])
        self.assertLessEqual(timeout_keys, success_keys)
        self.assertLessEqual({"id", "status", "task_id", "error"}, timeout_keys)
        self.assert_no_prompt_leak(timed, payload)


if __name__ == "__main__":
    unittest.main()
