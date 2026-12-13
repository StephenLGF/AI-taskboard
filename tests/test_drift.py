from __future__ import annotations

import os
import unittest
from unittest.mock import patch
from typing import Any

from tb.drift import MAX_MESSAGE_CHARS, MAX_SIGNALS, drift_report

VALID_LEVELS = {"information", "warning", "critical"}


def step(step_id: str, **fields: Any) -> dict:
    base = {
        "id": step_id,
        "title": step_id,
        "status": "done",
        "mode": "read",
    }
    base.update(fields)
    return base


def codes(report: dict) -> set[str]:
    return {signal["code"] for signal in report["signals"]}


def report_for(*steps: dict, workspace: str = "/tmp/ws", **pipeline_fields: Any) -> dict:
    pipeline = {
        "title": "demo",
        "status": "running",
        "workspace": workspace,
        "steps": list(steps),
    }
    pipeline.update(pipeline_fields)
    return drift_report(pipeline)


class SignalCoverageTests(unittest.TestCase):
    def _assert_signal_schema(self, report: dict) -> None:
        for signal in report["signals"]:
            self.assertEqual(set(signal), {"code", "level", "step_id", "message"})
            self.assertIn(signal["level"], VALID_LEVELS)
            self.assertLessEqual(len(signal["message"]), MAX_MESSAGE_CHARS)

    def test_rejected_and_failed_steps_are_critical(self) -> None:
        report = report_for(
            step("a", status="rejected", error="验收命令退出码 1"),
            step("b", status="failed"),
        )

        self._assert_signal_schema(report)
        self.assertIn("step_rejected", codes(report))
        self.assertIn("step_failed", codes(report))
        for signal in report["signals"]:
            self.assertEqual(signal["level"], "critical")
        rejected = next(s for s in report["signals"] if s["code"] == "step_rejected")
        self.assertEqual(rejected["step_id"], "a")
        self.assertIn("验收命令退出码 1", rejected["message"])

    def test_write_step_done_without_files_or_deliverables(self) -> None:
        report = report_for(
            step("w", mode="write", status="done", scope=["src/"], files=None, deliverables=[]),
        )

        self._assert_signal_schema(report)
        self.assertIn("write_step_empty_output", codes(report))

    def test_done_step_with_zero_change_counts(self) -> None:
        report = report_for(
            step(
                "r",
                mode="read",
                status="done",
                changes={
                    "added": [],
                    "modified": [],
                    "deleted": [],
                    "counts": {"added": 0, "modified": 0, "deleted": 0},
                },
            ),
            step(
                "w",
                mode="write",
                status="done",
                scope=["src/"],
                deliverables=["src/a.py"],
                files=[{"path": "src/a.py", "size": 5}],
                changes={
                    "added": [],
                    "modified": [],
                    "deleted": [],
                    "counts": {"added": 0, "modified": 0, "deleted": 0},
                },
            ),
        )

        self._assert_signal_schema(report)
        zero_signals = [s for s in report["signals"] if s["code"] == "done_step_no_changes"]
        self.assertEqual({s["step_id"]: s["level"] for s in zero_signals}, {
            "r": "information",
            "w": "warning",
        })

    def test_write_step_missing_scope(self) -> None:
        report = report_for(
            step(
                "s",
                mode="write",
                status="running",
                scope=[],
                files=[{"path": "out.txt", "size": 3}],
                deliverables=["out.txt"],
            ),
        )

        self._assert_signal_schema(report)
        self.assertIn("write_step_missing_scope", codes(report))

    def test_artifact_outside_workspace(self) -> None:
        report = report_for(
            step("a1", artifact="/tmp/other/result.txt"),
            step("a2", artifact="../escape.txt"),
            step("a3", artifact="/tmp/ws/inner.txt"),
            step("a4", artifact="/tmp/ws2/sibling.txt"),
            step("a5", artifact="sub/../../escape2.txt"),
            step("a6", artifact="/var/spilled/survey.txt（完整上游产物已落盘；按需读取）"),
            step("a7", artifact="./inner.txt"),
            step("a8", artifact="普通文本摘要，没有外部产物路径"),
        )

        self._assert_signal_schema(report)
        flagged = [s for s in report["signals"] if s["code"] == "artifact_outside_workspace"]
        self.assertEqual({s["step_id"] for s in flagged}, {"a1", "a2", "a4", "a5", "a6"})

    def test_tilde_workspace_and_artifact_work_without_touching_home(self) -> None:
        with patch.dict(os.environ, {"HOME": "/nonexistent/fake-home-for-drift"}):
            report = report_for(
                step("in_ws", artifact="~/project/sub/out.md"),
                step("out_ws", artifact="~/.tb/artifacts/pl-1/s1.txt（完整上游产物已落盘）"),
                workspace="~/project",
            )

        flagged = [s for s in report["signals"] if s["code"] == "artifact_outside_workspace"]
        self.assertEqual([s["step_id"] for s in flagged], ["out_ws"])

    def test_waiting_stall_without_active_steps(self) -> None:
        report = report_for(
            step("w1", status="waiting"),
            step("w2", status="waiting"),
            step("d", status="done"),
        )

        self._assert_signal_schema(report)
        self.assertIn("waiting_stalled", codes(report))
        stalled = next(s for s in report["signals"] if s["code"] == "waiting_stalled")
        self.assertEqual(stalled["step_id"], "w1")

    def test_waiting_steps_are_not_stalled_when_a_task_runs_or_queues(self) -> None:
        running_report = report_for(
            step("w1", status="waiting"),
            step("r", status="running"),
        )
        queued_report = report_for(
            step("w1", status="waiting"),
            step("q", status="queued"),
        )

        self.assertNotIn("waiting_stalled", codes(running_report))
        self.assertNotIn("waiting_stalled", codes(queued_report))


class HealthyPipelineTests(unittest.TestCase):
    def test_healthy_pipeline_has_no_critical_signal(self) -> None:
        report = report_for(
            step(
                "survey",
                mode="read",
                status="done",
                changes={
                    "added": [],
                    "modified": [],
                    "deleted": [],
                    "counts": {"added": 0, "modified": 0, "deleted": 0},
                },
            ),
            step(
                "implement",
                mode="write",
                status="done",
                scope=["src/"],
                files=[{"path": "src/app.py", "size": 10}],
                deliverables=["src/app.py"],
                changes={
                    "added": ["src/app.py"],
                    "modified": [],
                    "deleted": [],
                    "counts": {"added": 1, "modified": 0, "deleted": 0},
                },
            ),
            step("verify", status="queued"),
            step("ship", status="waiting"),
        )

        self.assertEqual(
            [s for s in report["signals"] if s["level"] == "critical"],
            [],
        )

    def test_report_shape_is_fixed(self) -> None:
        report = report_for(step("only"))

        self.assertEqual(
            set(report),
            {"goal", "title", "status", "signals", "checkpoints", "summary"},
        )

    def test_goal_is_read_from_pipeline_plan_or_planning_task(self) -> None:
        direct = report_for(step("x"), goal="直接目标")
        nested = report_for(step("x"), plan={"goal": "规划目标"})
        from_task = drift_report(
            {
                "id": "pl-123",
                "title": "来自规划任务",
                "status": "running",
                "workspace": "/tmp/ws",
                "steps": [step("x")],
            },
            {
                "tb-plan-1": {
                    "id": "tb-plan-1",
                    "plan": {"pipeline_id": "pl-123", "goal": "任务记录中的目标"},
                }
            },
        )

        self.assertEqual(direct["goal"], "直接目标")
        self.assertEqual(nested["goal"], "规划目标")
        self.assertEqual(from_task["goal"], "任务记录中的目标")


class LimitTests(unittest.TestCase):
    def test_message_is_truncated_to_limit(self) -> None:
        long_error = "x" * (MAX_MESSAGE_CHARS * 2)
        report = report_for(step("bad", status="failed", error=long_error))

        self.assertTrue(report["signals"])
        for signal in report["signals"]:
            self.assertLessEqual(len(signal["message"]), MAX_MESSAGE_CHARS)

    def test_signals_are_capped_and_retain_critical_signals(self) -> None:
        warning_steps = [
            step(
                f"w{index:02d}",
                mode="write",
                status="running",
                scope=[],
                deliverables=["a.py"],
            )
            for index in range(MAX_SIGNALS + 5)
        ]
        late_critical = step("boom", mode="read", status="failed", error="fatal")

        report = report_for(*warning_steps, late_critical)

        self.assertEqual(len(report["signals"]), MAX_SIGNALS)
        self.assertIn("step_failed", codes(report))


class CheckpointTests(unittest.TestCase):
    def test_checkpoints_count_done_steps_and_latest_time(self) -> None:
        steps = [
            step("a", status="done", task_id="t-a"),
            step("b", status="done", task_id="t-b"),
            step("c", status="done", task_id="t-c"),
            step("d", status="queued"),
        ]
        tasks = {
            "t-a": {"id": "t-a", "finished_at": "2026-12-09T11:00:00+08:00"},
            "t-b": {"id": "t-b", "finished_at": "2026-12-09T10:30:00+08:00"},
            "t-c": {"id": "t-c", "finished_at": "2026-12-09T04:00:00Z"},
        }

        report = drift_report(
            {"title": "cps", "status": "running", "steps": steps},
            tasks,
        )

        self.assertEqual(len(report["checkpoints"]), 3)
        self.assertEqual(report["checkpoints"][0]["done"], 1)
        self.assertEqual(report["checkpoints"][0]["total"], 4)
        self.assertEqual(
            report["checkpoints"][0]["completed_at"], "2026-12-09T11:00:00+08:00"
        )
        self.assertEqual(report["checkpoints"][1]["done"], 2)
        self.assertEqual(
            report["checkpoints"][1]["completed_at"], "2026-12-09T11:00:00+08:00"
        )
        self.assertEqual(report["checkpoints"][2]["done"], 3)
        self.assertEqual(
            report["checkpoints"][2]["completed_at"], "2026-12-09T04:00:00Z"
        )

    def test_tasks_by_id_is_optional(self) -> None:
        report = drift_report(
            {"title": "cps", "status": "running", "steps": [step("a", status="done")]},
        )

        self.assertEqual(report["checkpoints"][0]["done"], 1)
        self.assertIsNone(report["checkpoints"][0]["completed_at"])


if __name__ == "__main__":
    unittest.main()
