from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tb.dsh import execute_dsh
from tb.handoff import claim_task, submit_task
from tb.pipeline import load_pipeline, on_task_settled, submit_pipeline
from tb.store import find_task, iter_tasks
from tb.task_policy import build_execution_prompt
from tb.worker import _finish_execution


WORKSPACE_REQUEST = {
    "kind": "git_worktree",
    "reason": "需要独立验收",
    "scope": ["src/a.py"],
}

QUESTION = {
    "field": "label",
    "question": "要使用哪个标签？",
    "reason": "产物需要标签",
    "expected_answer": "一个标签",
}


class WorkspaceWaitTypeTests(unittest.TestCase):
    """A workspace wait and an executor question are different wait records."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data = self.root / "data"
        self.workspace = self.root / "workspace"
        self.data.mkdir()
        self.workspace.mkdir()
        (self.data / "config.yaml").write_text("auto_start_workers: false\n", encoding="utf-8")
        patch_autostart = mock.patch("tb.pipeline._autostart", lambda *_args: None)
        patch_autostart.start()
        self.addCleanup(patch_autostart.stop)

    def start(self, *, step: dict) -> tuple[str, dict]:
        document = submit_pipeline({
            "title": "wait type regression",
            "goal": "区分工作区申请与用户提问",
            "workspace": str(self.workspace),
            "steps": [{"id": "child", "title": "child", "prompt": "只修改 src/a.py", **step}],
        }, self.data)
        child = claim_task("mid", "test", self.data)
        assert child is not None
        self.assertEqual(child["step_id"], "child")
        return document["id"], child

    def fake_executor(self, source: str) -> dict[str, str]:
        path = self.root / "fake_executor.py"
        path.write_text(source, encoding="utf-8")
        return {"dsh_command": shlex.join([sys.executable, str(path)])}

    def finish(self, task: dict, cfg: dict[str, str]) -> str:
        result = execute_dsh(task, cfg, self.data)
        state = _finish_execution(task, result, self.data, precomputed_error=None)
        on_task_settled(task["id"], self.data)
        return state

    def test_workspace_request_with_input_enabled_resumes_same_task(self) -> None:
        pipeline_id, child = self.start(step={
            "mode": "write",
            "input_enabled": True,
            "accept": {"type": "command", "argv": [sys.executable, "-c", "raise SystemExit(0)"]},
        })
        request = json.dumps({"workspace_request": WORKSPACE_REQUEST}, ensure_ascii=False)
        cfg = self.fake_executor(
            "import json, sys\n"
            "prompt = sys.stdin.read()\n"
            "if 'Parent workspace decision' in prompt:\n"
            "    print(json.dumps({'type': 'final', 'text': '修改完成'}))\n"
            "else:\n"
            f"    print(json.dumps({{'type': 'final', 'text': {request!r}}}))\n"
        )

        self.assertEqual(self.finish(child, cfg), "needs_input")
        waiting = find_task(child["id"], self.data)
        self.assertEqual(waiting["status"], "needs_input")
        self.assertIn("workspace_wait", waiting)
        self.assertNotIn("input_wait", waiting)
        report = load_pipeline(pipeline_id, self.data)
        self.assertEqual(report["status"], "waiting_input")
        self.assertEqual(report["steps"][0]["status"], "needs_input")
        # A workspace negotiation is not a user-facing supplement question.
        self.assertEqual(report["open_questions"], [])
        self.assertEqual(report["steps"][0]["open_questions"], [])

        parent = claim_task("high", "parent-test", self.data)
        assert parent is not None
        self.assertIsInstance(parent.get("workspace_decision_of"), dict)
        decision = json.dumps({"decision": "use_shared", "reason": "共享工作区即可"}, ensure_ascii=False)
        submit_task(parent["id"], parent["attempt_id"], decision, decision, self.data)

        resumed = find_task(child["id"], self.data)
        self.assertEqual(resumed["status"], "pending")
        self.assertEqual(resumed["workspace"], str(self.workspace))
        self.assertEqual(resumed["workspace_context"]["decision"], "use_shared")
        self.assertNotIn("workspace_wait", resumed)
        claimed = claim_task("mid", "test", self.data)
        assert claimed is not None
        self.assertEqual(claimed["id"], child["id"])
        self.assertNotEqual(claimed["attempt_id"], child["attempt_id"])
        prompt = build_execution_prompt(claimed)
        self.assertIn("Parent workspace decision", prompt)
        self.assertIn("use_shared", prompt)

        self.assertEqual(self.finish(claimed, cfg), "done")
        report = load_pipeline(pipeline_id, self.data)
        self.assertEqual(report["status"], "done")
        self.assertEqual(report["steps"][0]["status"], "done")
        self.assertEqual(report["workspace_requests"][0]["status"], "decided")
        self.assertEqual(report["open_questions"], [])

    def test_regular_question_is_still_listed_and_resumes(self) -> None:
        pipeline_id, child = self.start(step={
            "mode": "read",
            "input_enabled": True,
            "accept": {"type": "contains", "value": "回答后继续"},
        })
        request = json.dumps({"input_request": QUESTION}, ensure_ascii=False)
        cfg = self.fake_executor(
            "import json, sys\n"
            "prompt = sys.stdin.read()\n"
            "if 'Step question and answer data' in prompt:\n"
            "    print(json.dumps({'type': 'final', 'text': '回答后继续：蓝色'}))\n"
            "else:\n"
            f"    print(json.dumps({{'type': 'final', 'text': {request!r}}}))\n"
        )

        self.assertEqual(self.finish(child, cfg), "needs_input")
        waiting = find_task(child["id"], self.data)
        self.assertIn("input_wait", waiting)
        self.assertNotIn("workspace_wait", waiting)
        wait_id = waiting["input_wait"]["id"]
        report = load_pipeline(pipeline_id, self.data)
        self.assertEqual(report["status"], "waiting_input")
        self.assertEqual(report["open_questions"], [wait_id])
        self.assertEqual(report["steps"][0]["open_questions"], [wait_id])

        listed = subprocess.run(
            [sys.executable, "-m", "tb", "supplement", "list", pipeline_id, "--json"],
            capture_output=True, text=True,
            env={**os.environ, "TB_DATA_DIR": str(self.data)},
        )
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout)[0]["id"], wait_id)

        answered = subprocess.run(
            [sys.executable, "-m", "tb", "supplement", "answer", pipeline_id, wait_id, "蓝色"],
            capture_output=True, text=True,
            env={**os.environ, "TB_DATA_DIR": str(self.data)},
        )
        self.assertEqual(answered.returncode, 0, answered.stderr)
        resumed = claim_task("mid", "test", self.data)
        assert resumed is not None
        self.assertEqual(resumed["id"], child["id"])
        self.assertNotEqual(resumed["attempt_id"], child["attempt_id"])
        self.assertEqual(resumed["input_context"][0]["source"], "user")
        self.assertNotIn("workspace_wait", resumed)

        self.assertEqual(self.finish(resumed, cfg), "done")
        report = load_pipeline(pipeline_id, self.data)
        self.assertEqual(report["status"], "done")
        self.assertEqual(report["open_questions"], [])
        self.assertEqual(report["steps"][0]["open_questions"], [])

    def test_workspace_and_question_waits_never_share_task_state(self) -> None:
        pipeline_id, child = self.start(step={
            "mode": "read",
            "input_enabled": True,
            "accept": {"type": "text"},
        })
        request = json.dumps({"workspace_request": WORKSPACE_REQUEST}, ensure_ascii=False)
        self.assertEqual(
            self.finish(child, self.fake_executor(
                "import json, sys\n"
                "sys.stdin.read()\n"
                f"print(json.dumps({{'type': 'final', 'text': {request!r}}}))\n"
            )),
            "needs_input",
        )
        waiting = find_task(child["id"], self.data)
        self.assertEqual(set(waiting) & {"input_wait", "workspace_wait"}, {"workspace_wait"})
        report = load_pipeline(pipeline_id, self.data)
        self.assertEqual(report["steps"][0]["open_questions"], [])
        self.assertEqual(report["open_questions"], [])
        # No executor question record may be created for a workspace request.
        self.assertEqual(list((self.data / "supplements").glob("**/*.ndjson")), [])
        self.assertTrue(any(task.get("workspace_decision_of") for task in iter_tasks(self.data)))


if __name__ == "__main__":
    unittest.main()
