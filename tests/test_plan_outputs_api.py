from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from tb.config import DEFAULT_CONFIG, save_config
from tb.store import write_task_file


ROOT = Path(__file__).resolve().parents[1]


class PlanOutputsApiTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-plan-outputs-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.data_dir = self.root / "data"
        config = deepcopy(DEFAULT_CONFIG)
        config["auto_start_workers"] = False
        save_config(config, self.data_dir / "config.yaml")

    def environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        env["TB_DATA_DIR"] = str(self.data_dir)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        old_pythonpath = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(ROOT) + (os.pathsep + old_pythonpath if old_pythonpath else "")
        return env

    def api_raw(self, payload: dict) -> dict:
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
        response = json.loads(process.stdout)
        self.assertIsInstance(response, dict)
        return response

    def api(self, action: str, **payload) -> dict:
        response = self.api_raw({"action": action, **payload})
        self.assertTrue(response["ok"], response)
        return response["data"]

    def _write_task(self, task: dict) -> None:
        write_task_file(
            self.data_dir / "tasks" / task["status"] / f"{task['id']}.json", task
        )

    def _plan_task(
        self,
        task_id: str,
        *,
        pipeline_id: str | None = None,
        plan_status: str = "dispatched",
    ) -> None:
        self._write_task(
            {
                "id": task_id,
                "tier": "high",
                "title": "规划：临时目标",
                "prompt": "plan",
                "status": "done",
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:01:00+00:00",
                "worker": None,
                "started_at": None,
                "finished_at": None,
                "result": None,
                "error": None,
                "attempt_id": None,
                "plan": {
                    "status": plan_status,
                    "goal": "临时目标",
                    "workspace": str(self.root),
                    "workspaces": [str(self.root)],
                    "pipeline_id": pipeline_id,
                    "error": None,
                    "title": None,
                },
            }
        )

    def _pipe_file(self, pipeline_id: str) -> Path:
        return self.data_dir / "pipelines" / f"{pipeline_id}.json"

    def _pipeline(self, pipeline: dict) -> None:
        write_task_file(self._pipe_file(pipeline["id"]), pipeline)

    def _read_pipeline(self, pipeline_id: str) -> dict:
        path = self._pipe_file(pipeline_id)
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _step(
        step_id: str,
        status: str = "done",
        *,
        title: str | None = None,
        files: list[dict] | None = None,
        changes: dict | None = None,
        artifact: str | None = None,
        error: str | None = None,
    ) -> dict:
        return {
            "id": step_id,
            "title": title or step_id,
            "status": status,
            "tier": "mid",
            "task_id": None,
            "deliverables": [],
            "scope": [],
            "files": files,
            "changes": changes,
            "artifact": artifact,
            "accept": {"type": "text"},
            "error": error,
        }

    def _progress(self, task_id: str) -> dict:
        data = self.api("overview")
        plans = {item["task_id"]: item for item in data["plans"]}
        self.assertIn(task_id, plans)
        return plans[task_id]["progress"]

    def test_outputs_are_bounded_sanitized_and_skip_not_done_steps(self) -> None:
        self._plan_task("tb-plan-outputs", pipeline_id="pl-outputs")
        build_files = [
            {"path": f"out/file-{index}.txt", "size": index + 1}
            for index in range(22)
        ]
        build_changes = {
            "counts": {"added": 3, "modified": 2, "deleted": 1},
            "added": ["a.txt", "b.txt", "c.txt"],
            "modified": ["d.txt", "e.txt"],
            "deleted": ["old.txt"],
            "extra": "must not leak",
        }
        steps = [
            self._step(
                "build",
                title="构建",
                files=build_files,
                changes=build_changes,
                artifact="artifact: build",
            )
        ]
        for index in range(1, 25):
            steps.append(
                self._step(
                    f"step-{index}",
                    title=f"步骤 {index}",
                    files=[{"path": f"step-{index}.txt", "size": index}],
                    changes=None,
                    artifact=None,
                )
            )
        steps.append(
            self._step("rejected", status="rejected", error="验收未通过")
        )
        self._pipeline(
            {
                "id": "pl-outputs",
                "title": "临时流水线",
                "workspace": str(self.root),
                "workspaces": [str(self.root)],
                "accept": None,
                "gate": None,
                "error": None,
                "status": "blocked",
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:02:00+00:00",
                "steps": steps,
            }
        )

        progress = self._progress("tb-plan-outputs")
        outputs = progress["outputs"]

        self.assertEqual(len(outputs), 20)
        self.assertEqual(
            [item["step_id"] for item in outputs],
            ["build"] + [f"step-{index}" for index in range(1, 20)],
        )
        self.assertEqual(set(outputs[0]), {"step_id", "title", "files", "changes", "artifact"})
        self.assertEqual(outputs[0]["title"], "构建")
        self.assertEqual(len(outputs[0]["files"]), 20)
        self.assertEqual(outputs[0]["files"][0], {"path": "out/file-0.txt", "size": 1})
        self.assertEqual(outputs[0]["files"][-1], {"path": "out/file-19.txt", "size": 20})
        self.assertEqual(
            outputs[0]["changes"]["counts"],
            {"added": 3, "modified": 2, "deleted": 1},
        )
        self.assertEqual(outputs[0]["changes"]["added"], ["a.txt", "b.txt", "c.txt"])
        self.assertEqual(outputs[0]["changes"]["modified"], ["d.txt", "e.txt"])
        self.assertEqual(outputs[0]["changes"]["deleted"], ["old.txt"])
        self.assertNotIn("extra", outputs[0]["changes"])
        self.assertEqual(outputs[0]["artifact"], "artifact: build")

        drift = progress["drift"]
        self.assertEqual(
            [signal["code"] for signal in drift["signals"]],
            ["step_rejected"],
        )
        self.assertEqual(drift["signals"][0]["step_id"], "rejected")
        self.assertIsNone(drift["goal_check"])

    def test_plan_without_pipeline_has_empty_outputs_and_drift(self) -> None:
        self._plan_task("tb-plan-empty", plan_status="planning")

        progress = self._progress("tb-plan-empty")

        self.assertEqual(progress["outputs"], [])
        self.assertEqual(progress["drift"], {"signals": [], "goal_check": None})

    def test_pipeline_check_is_read_only_without_ack(self) -> None:
        pipeline = {
            "id": "pl-readonly",
            "title": "只读核对",
            "workspace": str(self.root),
            "workspaces": [str(self.root)],
            "accept": None,
            "gate": None,
            "error": None,
            "status": "done",
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:02:00+00:00",
            "steps": [
                self._step(
                    "build",
                    files=[{"path": "result.txt", "size": 12}],
                    changes={
                        "counts": {"added": 1, "modified": 0, "deleted": 0},
                        "added": ["result.txt"],
                        "modified": [],
                        "deleted": [],
                    },
                    artifact="result.txt",
                )
            ],
        }
        self._pipeline(pipeline)
        before = self._read_pipeline("pl-readonly")

        data = self.api(
            "pipeline_check", id="pl-readonly", ack=False, note="不应写入"
        )

        self.assertFalse(data["acked"])
        self.assertIsNone(data["goal_check"])
        self.assertIn("summary", data["drift"])
        self.assertEqual(data["drift"]["signals"], [])
        self.assertEqual(self._read_pipeline("pl-readonly"), before)

    def test_ack_persists_and_repeated_ack_overwrites_without_advancing_steps(self) -> None:
        pipeline = {
            "id": "pl-ack",
            "title": "目标核对",
            "workspace": str(self.root),
            "workspaces": [str(self.root)],
            "accept": None,
            "gate": None,
            "error": None,
            "status": "done",
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:02:00+00:00",
            "steps": [
                self._step(
                    "build",
                    files=[{"path": "result.txt", "size": 12}],
                    changes={
                        "counts": {"added": 1, "modified": 0, "deleted": 0},
                        "added": ["result.txt"],
                        "modified": [],
                        "deleted": [],
                    },
                    artifact="result.txt",
                ),
                self._step("verify", status="waiting"),
            ],
        }
        self._pipeline(pipeline)
        before = self._read_pipeline("pl-ack")

        first = self.api(
            "pipeline_check", id="pl-ack", ack=True, note="目标一致，继续"
        )
        self.assertTrue(first["acked"])
        self.assertEqual(first["drift"]["status"], "done")
        self.assertEqual(first["goal_check"]["note"], "目标一致，继续")
        self.assertEqual(first["goal_check"]["status"], "done")
        self.assertEqual(first["goal_check"]["signals"], first["drift"]["signals"])
        datetime.fromisoformat(first["goal_check"]["at"])

        saved = self._read_pipeline("pl-ack")
        self.assertEqual(saved["steps"], before["steps"])
        self.assertEqual(saved["status"], before["status"])
        self.assertEqual(saved["goal_check"]["note"], "目标一致，继续")

        second = self.api(
            "pipeline_check", id="pl-ack", ack=True, note="复核后再次确认"
        )
        self.assertEqual(second["goal_check"]["note"], "复核后再次确认")
        saved_again = self._read_pipeline("pl-ack")
        self.assertEqual(saved_again["steps"], before["steps"])
        self.assertEqual(saved_again["status"], before["status"])
        self.assertEqual(len(saved_again["goal_check"]), 4)
        self.assertEqual(saved_again["goal_check"]["note"], "复核后再次确认")

    def test_pipeline_check_unknown_or_long_note_is_an_api_error(self) -> None:
        missing = self.api_raw({"action": "pipeline_check", "id": "pl-missing"})
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error"]["code"], "NOT_FOUND")

        pipeline = {
            "id": "pl-note",
            "title": "长度检查",
            "workspace": str(self.root),
            "workspaces": [str(self.root)],
            "accept": None,
            "gate": None,
            "error": None,
            "status": "running",
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:02:00+00:00",
            "steps": [self._step("wait", status="waiting")],
        }
        self._pipeline(pipeline)
        long_note = self.api_raw(
            {"action": "pipeline_check", "id": "pl-note", "ack": True, "note": "x" * 201}
        )
        self.assertFalse(long_note["ok"])
        self.assertEqual(long_note["error"]["code"], "BAD_REQUEST")
        self.assertNotIn("goal_check", self._read_pipeline("pl-note"))


if __name__ == "__main__":
    unittest.main()
