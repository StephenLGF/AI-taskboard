from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from tb.runlog import MAX_SUMMARY_CHARS, ToolCallCounter, read_execution


def line(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False)


class ExecutionLogTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)

    def write_events(
        self,
        task_id: str,
        attempt_id: str,
        lines: list[str],
        *,
        stderr: str | None = None,
        mtime: int | None = None,
    ) -> Path:
        run_dir = self.data / "runs" / task_id
        run_dir.mkdir(parents=True, exist_ok=True)
        path = run_dir / f"{attempt_id}.events.jsonl"
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        if stderr is not None:
            (run_dir / f"{attempt_id}.stderr.log").write_text(stderr, encoding="utf-8")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def test_reads_current_attempt_and_builds_summaries(self) -> None:
        events = [
            {"type": "system", "subtype": "init", "session_id": "s-1"},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "text", "text": "准备运行验收命令"},
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "python3 -m unittest tests.test_runlog"},
                        },
                    ]
                },
            },
            {"type": "tool_call", "name": "Read", "input": {"file_path": "/tmp/example.py"}},
            {"type": "result", "subtype": "success", "result": "全部通过"},
        ]
        self.write_events("task-1", "attempt-1", [line(event) for event in events], stderr="done\n")
        report = read_execution({"id": "task-1", "attempt_id": "attempt-1"}, self.data)

        self.assertEqual(
            set(report),
            {
                "attempt_id",
                "found",
                "event_count",
                "tool_calls",
                "event_types",
                "events",
                "stderr_tail",
                "truncated",
            },
        )
        self.assertTrue(report["found"])
        self.assertEqual(report["attempt_id"], "attempt-1")
        self.assertEqual(report["event_count"], 4)
        self.assertEqual(report["tool_calls"], 2)
        self.assertEqual(
            report["event_types"],
            {"system": 1, "assistant": 1, "tool_call": 1, "result": 1},
        )
        self.assertEqual([item["index"] for item in report["events"]], [0, 1, 2, 3])
        self.assertEqual(report["events"][1]["event"], events[1])
        self.assertIn("Bash", report["events"][1]["summary"])
        self.assertIn("准备运行验收命令", report["events"][1]["summary"])
        self.assertIn("Read", report["events"][2]["summary"])
        self.assertIn("全部通过", report["events"][3]["summary"])
        self.assertEqual(report["stderr_tail"], "done\n")
        self.assertFalse(report["truncated"])

    def test_garbage_lines_are_skipped(self) -> None:
        lines = [
            line({"type": "system", "subtype": "init"}),
            "{not valid json",
            "[]",
            "42",
            '{"type": "assistant", "message": ',  # truncated JSON
            "",
            line({"type": "result", "result": "ok"}),
        ]
        self.write_events("task-2", "attempt-1", lines)
        report = read_execution({"id": "task-2", "attempt_id": "attempt-1"}, self.data)

        self.assertTrue(report["found"])
        self.assertEqual(report["event_count"], 2)
        self.assertEqual(report["event_types"], {"system": 1, "result": 1})
        self.assertEqual([item["index"] for item in report["events"]], [0, 1])

    def test_oversized_input_is_trimmed(self) -> None:
        long_text = "A" * (MAX_SUMMARY_CHARS + 50)
        events = [
            {"type": "assistant", "message": {"content": [{"type": "text", "text": long_text}]}},
            {"type": "result", "result": "middle"},
            {"type": "result", "result": "last-1"},
            {"type": "result", "result": "last-2"},
        ]
        stderr = "0123456789" * 10
        self.write_events(
            "task-3",
            "attempt-1",
            [line(event) for event in events],
            stderr=stderr,
        )
        report = read_execution(
            {"id": "task-3", "attempt_id": "attempt-1"},
            self.data,
            max_events=2,
            max_chars=15,
        )

        self.assertEqual(report["event_count"], 4)
        self.assertEqual(len(report["events"]), 2)
        self.assertEqual([item["index"] for item in report["events"]], [2, 3])
        self.assertTrue(report["truncated"])
        self.assertEqual(report["stderr_tail"], stderr[-15:])
        self.assertTrue(all(len(item["summary"]) <= MAX_SUMMARY_CHARS for item in report["events"]))

        all_events = read_execution(
            {"id": "task-3", "attempt_id": "attempt-1"},
            self.data,
            max_events=10,
            max_chars=len(stderr),
        )
        self.assertEqual(all_events["event_count"], 4)
        self.assertEqual(len(all_events["events"][0]["summary"]), MAX_SUMMARY_CHARS)
        self.assertEqual(all_events["stderr_tail"], stderr)

    def test_long_summary_marks_result_truncated(self) -> None:
        long_text = "B" * 500
        self.write_events(
            "task-4",
            "attempt-1",
            [line({"type": "assistant", "message": {"content": [{"type": "text", "text": long_text}]}})],
        )
        report = read_execution({"id": "task-4", "attempt_id": "attempt-1"}, self.data)

        self.assertEqual(report["event_count"], 1)
        self.assertEqual(len(report["events"]), 1)
        self.assertEqual(len(report["events"][0]["summary"]), MAX_SUMMARY_CHARS)
        self.assertTrue(report["truncated"])

    def test_missing_directory_does_not_raise(self) -> None:
        report = read_execution(
            {"id": "does-not-exist", "attempt_id": "attempt-9"},
            self.data / "absent",
        )

        self.assertFalse(report["found"])
        self.assertEqual(report["attempt_id"], "attempt-9")
        self.assertEqual(report["event_count"], 0)
        self.assertEqual(report["tool_calls"], 0)
        self.assertEqual(report["event_types"], {})
        self.assertEqual(report["events"], [])
        self.assertEqual(report["stderr_tail"], "")
        self.assertFalse(report["truncated"])

    def test_sensitive_values_are_redacted(self) -> None:
        events = [
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "text",
                            "text": "Authorization: Bearer sk-abcdefgh12345678 已加载",
                        }
                    ]
                },
            },
            {
                "type": "tool_call",
                "name": "Bash",
                "input": {
                    "command": "curl -H 'Authorization: Bearer ghp_abcdefgh12345678'",
                    "password": "hunter2",
                    "api_key": "sk-live-secretvalue123",
                },
            },
            {
                "type": "result",
                "result": "token=supersecretpassword 已写入",
            },
        ]
        stderr = "cookie=session-secret-value\napi_key=sk-stderr-secret123\n"
        self.write_events(
            "task-5",
            "attempt-1",
            [line(event) for event in events],
            stderr=stderr,
        )
        report = read_execution({"id": "task-5", "attempt_id": "attempt-1"}, self.data)

        summaries = "\n".join(item["summary"] for item in report["events"])
        for secret in (
            "sk-abcdefgh12345678",
            "ghp_abcdefgh12345678",
            "hunter2",
            "sk-live-secretvalue123",
            "supersecretpassword",
        ):
            self.assertNotIn(secret, summaries)
        self.assertIn("[REDACTED]", summaries)
        for secret in ("session-secret-value", "sk-stderr-secret123"):
            self.assertNotIn(secret, report["stderr_tail"])
        self.assertIn("[REDACTED]", report["stderr_tail"])

    def test_missing_attempt_falls_back_to_newest_log(self) -> None:
        self.write_events(
            "task-6",
            "attempt-old",
            [line({"type": "result", "result": "old"})],
            stderr="old stderr",
            mtime=1_600_000_000,
        )
        self.write_events(
            "task-6",
            "attempt-new",
            [line({"type": "result", "result": "new"})],
            stderr="new stderr",
            mtime=1_700_000_000,
        )
        report = read_execution({"id": "task-6", "attempt_id": "attempt-current"}, self.data)

        self.assertTrue(report["found"])
        self.assertEqual(report["attempt_id"], "attempt-new")
        self.assertEqual(report["events"][0]["event"]["result"], "new")
        self.assertEqual(report["stderr_tail"], "new stderr")

    def test_existing_current_attempt_wins_over_newer_fallback(self) -> None:
        self.write_events(
            "task-7",
            "attempt-current",
            [line({"type": "result", "result": "current"})],
            mtime=1_600_000_000,
        )
        self.write_events(
            "task-7",
            "attempt-newer",
            [line({"type": "result", "result": "other"})],
            mtime=1_800_000_000,
        )
        report = read_execution({"id": "task-7", "attempt_id": "attempt-current"}, self.data)

        self.assertEqual(report["attempt_id"], "attempt-current")
        self.assertEqual(report["events"][0]["event"]["result"], "current")

    def test_empty_events_file_is_found(self) -> None:
        self.write_events("task-8", "attempt-1", [])
        report = read_execution({"id": "task-8", "attempt_id": "attempt-1"}, self.data)

        self.assertTrue(report["found"])
        self.assertEqual(report["event_count"], 0)
        self.assertEqual(report["events"], [])
        self.assertEqual(report["stderr_tail"], "")
        self.assertFalse(report["truncated"])

    def test_budget_count_matches_display_across_event_shapes(self) -> None:
        # One attempt log carries the DSH CLI's normalized events plus the
        # upstream step updates it wraps.  The live stop and the reported number
        # must agree: duplicate callIds and ACTIVE/DONE pairs count once, and
        # the two shapes are summed because they describe different sessions.
        counter = ToolCallCounter()
        events = [
            {"event": "step_update", "step_update": {
                "conversation_id": "conv-1", "step_index": 1, "state": "ACTIVE",
                "step_type": "read_file"}},
            {"event": "step_update", "step_update": {
                "conversation_id": "conv-1", "step_index": 1, "state": "DONE",
                "step_type": "read_file"}},
            {"event": "step_update", "step_update": {
                "conversation_id": "conv-1", "step_index": 2, "state": "DONE",
                "step_type": "error_message"}},
            {"type": "tool_call", "callId": "call-1", "tool": "read"},
            {"type": "tool_call", "callId": "call-1", "tool": "read"},
            {"type": "tool_call", "tool": "bash"},
        ]
        for event in events:
            counter.feed(event)
        self.assertEqual(counter.calls, 3)

        self.write_events("task-9", "attempt-1", [line(event) for event in events])
        report = read_execution({"id": "task-9", "attempt_id": "attempt-1"}, self.data)
        self.assertEqual(report["tool_calls"], counter.calls)

    def test_step_updates_in_a_separate_session_are_counted_separately(self) -> None:
        counter = ToolCallCounter()
        for event in (
            {"event": "step_update", "step_update": {
                "conversation_id": "conv-a", "step_index": 1, "state": "DONE",
                "step_type": "read_file"}},
            {"event": "step_update", "step_update": {
                "conversation_id": "conv-b", "step_index": 1, "state": "DONE",
                "step_type": "read_file"}},
        ):
            counter.feed(event)
        self.assertEqual(counter.calls, 2)


if __name__ == "__main__":
    unittest.main()
