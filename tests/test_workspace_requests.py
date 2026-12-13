from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tb.dsh import ExecutionResult, execute_claude, execute_dsh
from tb.handoff import claim_task, submit_task
from tb.pipeline import load_pipeline, on_task_settled, submit_pipeline
from tb.store import cancel_task, find_task, iter_tasks
from tb.task_policy import build_execution_prompt
from tb.worker import _finish_execution
from tb.workspace_requests import coordinate, from_final, parse_request


REQUEST = {"kind": "git_worktree", "reason": "需要独立验收并提交", "scope": ["src/a.py"]}


class WorkspaceRequestTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / "data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.data_dir.mkdir()
        (self.data_dir / "config.yaml").write_text("auto_start_workers: false\n", encoding="utf-8")
        autostart = mock.patch("tb.pipeline._autostart", lambda *_args: None)
        autostart.start()
        self.addCleanup(autostart.stop)

    def start_child(self, *, isolation: str = "shared", code: str = "pass") -> tuple[dict, dict]:
        document = submit_pipeline({
            "title": "workspace negotiation", "goal": "安全修复一个文件",
            "workspace": str(self.workspace), "isolation": isolation,
            "steps": [{
                "id": "child", "title": "修改文件", "prompt": "只修改 src/a.py",
                "mode": "write", "scope": ["src/"], "deliverables": ["src/a.py"],
                "accept": {"type": "command", "argv": [sys.executable, "-c", code]},
            }],
        }, self.data_dir)
        child = claim_task("mid", "test", self.data_dir)
        assert child is not None
        self.assertEqual(child["step_id"], "child")
        return document, child

    def park(self, child: dict, *, native: bool = True, side_effect_free: bool = True) -> None:
        text = json.dumps({"workspace_request": REQUEST}, ensure_ascii=False)
        result = ExecutionResult(
            text, "dsh", tool_calls=0 if side_effect_free else 1,
            side_effect_free=side_effect_free,
            workspace_request=REQUEST if native else None,
        )
        self.assertEqual(
            _finish_execution(child, result, self.data_dir),
            "needs_input" if side_effect_free else "input_blocked",
        )
        on_task_settled(child["id"], self.data_dir)

    def parent(self) -> dict:
        parents = [
            task for task in iter_tasks(self.data_dir, status="pending")
            if isinstance(task.get("workspace_decision_of"), dict)
        ]
        self.assertEqual(len(parents), 1)
        claimed = claim_task("high", "parent-test", self.data_dir)
        assert claimed is not None
        self.assertEqual(claimed["id"], parents[0]["id"])
        self.assertTrue(claimed["readonly"])
        self.assertEqual(claimed["accept"]["fields"], ["decision", "reason"])
        return claimed

    def decide(
        self, parent: dict, decision: str = "use_shared", reason: str = "共享即可",
        data_dir: Path | None = None,
    ) -> None:
        target = data_dir or self.data_dir
        result = json.dumps({"decision": decision, "reason": reason}, ensure_ascii=False)
        submit_task(parent["id"], parent["attempt_id"], result, result, target)

    def git(self, *args: str) -> str:
        return subprocess.check_output(["git", "-C", str(self.workspace), *args], text=True).strip()

    def init_git(self) -> None:
        self.git("init", "-b", "main")
        self.git("config", "user.name", "TB Test")
        self.git("config", "user.email", "tb@example.test")
        self.git("config", "commit.gpgsign", "false")
        (self.workspace / "base.txt").write_text("base\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-m", "base")

    def test_protocol_validation_and_prompt(self) -> None:
        self.assertEqual(from_final(json.dumps({"workspace_request": REQUEST})), REQUEST)
        with self.assertRaisesRegex(ValueError, "relative|相对|无效"):
            parse_request({**REQUEST, "scope": ["../escape"]})
        with self.assertRaisesRegex(ValueError, "only terminal"):
            from_final(json.dumps({"workspace_request": REQUEST, "result": "not allowed"}))
        _, child = self.start_child()
        prompt = build_execution_prompt(child)
        self.assertIn("workspace_request", prompt)
        self.assertIn("Do not create a worktree", prompt)

    def test_zero_tool_request_creates_one_recoverable_parent(self) -> None:
        document, child = self.start_child()
        self.park(child)
        waiting = find_task(child["id"], self.data_dir)
        self.assertEqual(waiting["status"], "needs_input")
        self.assertIn("workspace_wait", waiting)
        self.assertNotIn("input_wait", waiting)
        pipeline = load_pipeline(document["id"], self.data_dir)
        self.assertEqual(pipeline["steps"][0]["status"], "needs_input")
        coordinate(self.data_dir)
        coordinate(self.data_dir)
        parents = [t for t in iter_tasks(self.data_dir) if t.get("workspace_decision_of")]
        self.assertEqual(len(parents), 1)
        parent = self.parent()
        self.assertIn("安全修复一个文件", parent["prompt"])
        self.assertNotIn("chat history", parent["prompt"])

    def test_use_shared_requeues_same_child_with_new_attempt(self) -> None:
        document, child = self.start_child()
        self.park(child, native=False)
        parent = self.parent()
        self.decide(parent)
        resumed = find_task(child["id"], self.data_dir)
        self.assertEqual(resumed["status"], "pending")
        self.assertEqual(resumed["workspace"], str(self.workspace))
        self.assertEqual(resumed["workspace_context"]["decision"], "use_shared")
        self.assertNotIn("workspace_wait", resumed)
        claimed = claim_task("mid", "test", self.data_dir)
        assert claimed is not None
        self.assertEqual(claimed["id"], child["id"])
        self.assertNotEqual(claimed["attempt_id"], child["attempt_id"])
        self.assertIn("use_shared", build_execution_prompt(claimed))
        record = load_pipeline(document["id"], self.data_dir)["workspace_requests"][0]
        self.assertEqual(record["status"], "decided")

    def test_reject_and_parent_cancel_fail_closed(self) -> None:
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                # Use an isolated data directory per subtest without sharing state.
                data = self.root / ("cancel" if cancel else "reject")
                data.mkdir()
                (data / "config.yaml").write_text("auto_start_workers: false\n")
                with mock.patch("tb.pipeline._autostart", lambda *_args: None):
                    document = submit_pipeline({
                        "title": "reject", "workspace": str(self.workspace), "steps": [{
                            "id": "child", "title": "child", "prompt": "child",
                        }],
                    }, data)
                child = claim_task("mid", "test", data)
                assert child is not None
                result = ExecutionResult(
                    json.dumps({"workspace_request": REQUEST}), "dsh",
                    side_effect_free=True,
                )
                self.assertEqual(_finish_execution(child, result, data), "needs_input")
                on_task_settled(child["id"], data)
                parent = claim_task("high", "parent", data)
                assert parent is not None
                if cancel:
                    cancel_task(parent["id"], data)
                else:
                    self.decide(parent, "reject", "不允许隔离", data)
                blocked = find_task(child["id"], data)
                self.assertEqual(blocked["status"], "input_blocked")
                self.assertEqual(load_pipeline(document["id"], data)["status"], "blocked")

    def test_side_effect_request_never_spawns_parent(self) -> None:
        _, child = self.start_child()
        self.park(child, side_effect_free=False)
        self.assertEqual(find_task(child["id"], self.data_dir)["status"], "input_blocked")
        self.assertFalse(any(t.get("workspace_decision_of") for t in iter_tasks(self.data_dir)))

    def test_cancel_child_closes_request_and_parent(self) -> None:
        _, child = self.start_child()
        self.park(child)
        parent_id = next(
            task["id"] for task in iter_tasks(self.data_dir, status="pending")
            if task.get("workspace_decision_of")
        )
        cancel_task(child["id"], self.data_dir)
        self.assertEqual(find_task(parent_id, self.data_dir)["status"], "canceled")
        pipeline = load_pipeline(child["pipeline_id"], self.data_dir)
        self.assertEqual(pipeline["workspace_requests"][0]["status"], "canceled")

    def test_isolated_decision_is_adopted_by_shared_checkout(self) -> None:
        self.init_git()
        code = (
            "from pathlib import Path; Path('src').mkdir(exist_ok=True); "
            "Path('src/a.py').write_text('fixed', encoding='utf-8')"
        )
        document, child = self.start_child(isolation="shared_worktree", code=code)
        shared = child["workspace"]
        self.park(child)
        parent = self.parent()
        self.decide(parent, "create_isolated", "需要独立提交")
        resumed = find_task(child["id"], self.data_dir)
        self.assertEqual(resumed["status"], "pending")
        self.assertNotEqual(resumed["workspace"], shared)
        record = load_pipeline(document["id"], self.data_dir)["workspace_requests"][0]
        self.assertIn("prepared", record)
        claimed = claim_task("mid", "test", self.data_dir)
        assert claimed is not None
        self.assertEqual(claimed["workspace"], resumed["workspace"])
        submit_task(claimed["id"], claimed["attempt_id"], "fixed", "fixed", self.data_dir)
        saved = load_pipeline(document["id"], self.data_dir)
        self.assertEqual(saved["status"], "done")
        self.assertEqual((self.workspace / "src/a.py").read_text(encoding="utf-8"), "fixed")
        self.git("merge-base", "--is-ancestor", saved["steps"][0]["commit"], "HEAD")
        self.assertFalse(Path(shared).exists())
        self.assertFalse(Path(resumed["workspace"]).exists())

    def test_read_only_tool_detection_for_dsh_and_claude(self) -> None:
        script = self.root / "executor.py"
        request = json.dumps({"workspace_request": REQUEST}, ensure_ascii=False)
        script.write_text(
            "import json,sys\nsys.stdin.read()\n"
            "mode='claude' if '--permission-mode' in sys.argv else 'dsh'\n"
            "if mode == 'claude':\n"
            " print(json.dumps({'type':'assistant','message':{'content':[{'type':'tool_use','id':'r1','name':'Read','input':{}}]}}))\n"
            f" print(json.dumps({{'type':'result','subtype':'success','result':{request!r}}}))\n"
            "else:\n"
            " print(json.dumps({'type':'tool_call','callId':'r1','tool':'read','input':{}}))\n"
            f" print(json.dumps({{'type':'workspace_request',**{REQUEST!r}}}))\n",
            encoding="utf-8",
        )
        base = {
            "dsh_timeout_seconds": 5, "api_key_env": "TB_TEST_API_KEY",
        }
        task = {
            "id": "tb-read-dsh", "attempt_id": "a1", "title": "t", "prompt": "t",
            "workspace": str(self.workspace), "pipeline_id": "pl-test", "step_id": "child",
        }
        dsh = execute_dsh(task, {
            **base, "provider": "dsh", "model": "m",
            "dsh_command": shlex.join([sys.executable, str(script), "dsh"]),
        }, self.data_dir)
        self.assertTrue(dsh.side_effect_free)
        task.update(id="tb-read-claude", attempt_id="a2")
        wrapper = self.root / "claude"
        wrapper.write_text(
            "#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " + shlex.quote(str(script)) + ' "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        claude = execute_claude(task, {
            **base, "provider": "claude_cli", "model": "sonnet",
            "claude_command": str(wrapper),
        }, self.data_dir)
        self.assertTrue(claude.side_effect_free)
        self.assertEqual(claude.text, request)


if __name__ == "__main__":
    unittest.main()
