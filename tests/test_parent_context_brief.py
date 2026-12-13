from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

from tb.config import DEFAULT_CONFIG, save_config
from tb.mcp_server import handle_message
from tb.store import MAX_PARENT_CONTEXT_CHARS, find_task
from tb.task_policy import build_execution_prompt

ROOT = Path(__file__).resolve().parents[1]


class ParentContextBriefTests(unittest.TestCase):
    def setUp(self) -> None:
        environment = mock.patch.dict(os.environ, {"TB_TASK_ID": "", "TB_ALLOW_NESTED_RUN": ""})
        environment.start()
        self.addCleanup(environment.stop)
        temporary = tempfile.TemporaryDirectory(prefix="tb-parent-brief-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.data = self.root / "data"
        self.workspace = self.root / "workspace"
        self.other_workspace = self.root / "other-worktree"
        self.workspace.mkdir()
        self.other_workspace.mkdir()
        config = deepcopy(DEFAULT_CONFIG)
        config["auto_start_workers"] = False
        save_config(config, self.data / "config.yaml")

    def tb(self, *args: str, parent_id: str | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        env["TB_DATA_DIR"] = str(self.data)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["TB_TASK_ID"] = parent_id or ""
        return subprocess.run(
            [str(ROOT / "bin" / "tb"), *args],
            cwd=self.root,
            env=env,
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )

    def enqueue_cli(
        self,
        title: str,
        prompt: str,
        *,
        workspace: Path | None = None,
        parent_id: str | None = None,
        parent_context: str | None = None,
    ) -> dict:
        args = [
            "enqueue",
            "--tier",
            "low",
            "--title",
            title,
            "--prompt",
            prompt,
            "--workspace",
            str(workspace or self.workspace),
            "--manual",
            "--json",
        ]
        if parent_context is not None:
            args.extend(["--parent-context", parent_context])
        result = self.tb(*args, parent_id=parent_id)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def mcp_call(self, arguments: dict, *, request_id: int = 1) -> tuple[dict, bool]:
        response = handle_message(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": "tb_delegate", "arguments": arguments},
            },
            self.data,
        )
        assert response is not None
        result = response["result"]
        return json.loads(result["content"][0]["text"]), bool(result["isError"])

    def execution_prompt(self, task_id: str) -> tuple[dict, str]:
        task = find_task(task_id, self.data)
        self.assertIsNotNone(task)
        assert task is not None
        return task, build_execution_prompt(task)

    def test_cli_structured_brief_reaches_prompt_with_provenance_and_redaction(self) -> None:
        parent = self.enqueue_cli(
            "AUTO_PARENT_MUST_YIELD",
            "AUTO_PARENT_EXCERPT_MUST_NOT_BE_COPIED",
        )
        secret = "sk-parentbriefsecret123"
        brief = {
            "goal": "Share a structured parent brief",
            "boundaries": ["Only tb/store.py", "Do not replay chat history"],
            "decisions": ["CLI / MCP keep legacy strings compatible", f"api_key={secret}"],
            "open_questions": ["Who signs the acceptance gate?"],
            "artifacts": ["tests/test_parent_context_brief.py::test_cli"],
        }
        child = self.enqueue_cli(
            "child",
            "Implement only the child deliverable.",
            parent_id=parent["id"],
            parent_context=json.dumps(brief),
        )

        task, prompt = self.execution_prompt(child["id"])
        self.assertEqual(task["parent_context_source"], "caller_structured")
        self.assertEqual(task["parent_context_injected_chars"], len(task["parent_context"]))
        self.assertLessEqual(task["parent_context_injected_chars"], MAX_PARENT_CONTEXT_CHARS)
        self.assertFalse(task["parent_context_truncated"])
        self.assertEqual(
            task["parent_context_artifacts"],
            ["tests/test_parent_context_brief.py::test_cli"],
        )
        for expected in (
            "Parent goal: Share a structured parent brief",
            "Parent boundaries: Only tb/store.py; Do not replay chat history",
            "Parent decisions: CLI / MCP keep legacy strings compatible",
            "Parent open questions: Who signs the acceptance gate?",
            "Parent accepted artifacts: tests/test_parent_context_brief.py::test_cli",
            "Do not request or reconstruct prior chat history.",
        ):
            self.assertIn(expected, prompt)
        self.assertNotIn("AUTO_PARENT_MUST_YIELD", prompt)
        self.assertNotIn("AUTO_PARENT_EXCERPT_MUST_NOT_BE_COPIED", prompt)
        self.assertNotIn(secret, prompt)
        self.assertNotIn(secret, json.dumps(task, ensure_ascii=False))

    def test_mcp_structured_brief_crosses_worktree_only_by_explicit_reference(self) -> None:
        parent = self.enqueue_cli(
            "OTHER_WORKTREE_PARENT_TITLE",
            "OTHER_WORKTREE_PRIVATE_PROMPT",
        )
        listed = handle_message({"jsonrpc": "2.0", "id": 8, "method": "tools/list"}, self.data)
        assert listed is not None
        delegate = next(tool for tool in listed["result"]["tools"] if tool["name"] == "tb_delegate")
        schema = delegate["inputSchema"]["properties"]["parent_context"]
        self.assertTrue(any(option.get("type") == "object" for option in schema["anyOf"]))

        with mock.patch.dict(os.environ, {"TB_TASK_ID": parent["id"]}, clear=False):
            child, is_error = self.mcp_call(
                {
                    "title": "cross-worktree-child",
                    "prompt": "Use only this explicitly supplied brief.",
                    "workspace": str(self.other_workspace),
                    "async": True,
                    "parent_context": {
                        "goal": "Inspect the shared parser",
                        "boundaries": "Do not read the parent worktree",
                        "decisions": "Keep the existing API",
                        "open_questions": "None",
                        "artifacts": ["tests/test_mcp.py:151"],
                    },
                }
            )
        self.assertFalse(is_error, child)
        task, prompt = self.execution_prompt(child["id"])
        self.assertEqual(task["parent_context_source"], "caller_structured")
        self.assertEqual(task["parent_context_injected_chars"], len(task["parent_context"]))
        self.assertIn("Parent goal: Inspect the shared parser", prompt)
        self.assertIn("Parent accepted artifacts: tests/test_mcp.py:151", prompt)
        self.assertNotIn("OTHER_WORKTREE_PARENT_TITLE", prompt)
        self.assertNotIn("OTHER_WORKTREE_PRIVATE_PROMPT", prompt)

    def test_same_workspace_fallback_scope_isolation_and_legacy_string_compatibility(self) -> None:
        parent = self.enqueue_cli("automatic parent goal", "automatic parent task brief")

        automatic = self.enqueue_cli("automatic child", "child prompt", parent_id=parent["id"])
        automatic_task, automatic_prompt = self.execution_prompt(automatic["id"])
        self.assertEqual(automatic_task["parent_context_source"], "parent_task_auto")
        self.assertIn("Parent goal: automatic parent goal", automatic_prompt)
        self.assertIn("Parent task brief: automatic parent task brief", automatic_prompt)

        isolated = self.enqueue_cli(
            "isolated child",
            "child prompt",
            workspace=self.other_workspace,
            parent_id=parent["id"],
        )
        isolated_task, isolated_prompt = self.execution_prompt(isolated["id"])
        self.assertNotIn("parent_context", isolated_task)
        self.assertNotIn("parent_context_source", isolated_task)
        self.assertNotIn("automatic parent goal", isolated_prompt)
        self.assertNotIn("automatic parent task brief", isolated_prompt)

        legacy_text = "{legacy braces remain a plain string"
        legacy = self.enqueue_cli(
            "legacy child",
            "child prompt",
            parent_id=parent["id"],
            parent_context=legacy_text,
        )
        legacy_task, legacy_prompt = self.execution_prompt(legacy["id"])
        self.assertEqual(legacy_task["parent_context_source"], "parent_task_auto+caller_string")
        self.assertEqual(legacy_task["parent_context_injected_chars"], len(legacy_task["parent_context"]))
        self.assertIn("Parent task brief: automatic parent task brief", legacy_prompt)
        self.assertIn(f"Delegator summary: {legacy_text}", legacy_prompt)

    def test_long_structured_brief_is_bounded_without_cutting_artifact_reference(self) -> None:
        reference = "tests/" + "a" * 100 + ".py:10"
        child = self.enqueue_cli(
            "bounded child",
            "child prompt",
            parent_context=json.dumps(
                {
                    "goal": "goal-" + "g" * 1200,
                    "boundaries": ["boundary-" + "b" * 500],
                    "decisions": ["decision-" + "d" * 500],
                    "open_questions": ["question-" + "q" * 500],
                    "artifacts": [reference, "tests/another_accepted_artifact.py:20"],
                }
            ),
        )
        task, prompt = self.execution_prompt(child["id"])
        self.assertEqual(task["parent_context_source"], "caller_structured")
        self.assertTrue(task["parent_context_truncated"])
        self.assertLessEqual(len(task["parent_context"]), MAX_PARENT_CONTEXT_CHARS)
        self.assertEqual(task["parent_context_injected_chars"], len(task["parent_context"]))
        self.assertIn("…", task["parent_context"])
        self.assertIn(f"Parent accepted artifacts: {reference}", prompt)
        self.assertIn(reference, task["parent_context_artifacts"])
        self.assertNotIn(reference[:-1] + "…", prompt)

    def test_mcp_rejects_sensitive_or_non_verifiable_artifact_paths(self) -> None:
        for reference in ("~/.ssh/id_rsa", "../outside.txt", ".git/config", "/tmp/result.txt"):
            with self.subTest(reference=reference):
                payload, is_error = self.mcp_call(
                    {
                        "title": "unsafe reference",
                        "prompt": "must not be enqueued",
                        "workspace": str(self.workspace),
                        "async": True,
                        "parent_context": {"goal": "safe", "artifacts": [reference]},
                    },
                    request_id=20,
                )
                self.assertTrue(is_error, payload)
                self.assertIn("parent_context 产物引用", payload["error"])

        payload, is_error = self.mcp_call(
            {
                "title": "unsafe inline path",
                "prompt": "must not be enqueued",
                "workspace": str(self.workspace),
                "async": True,
                "parent_context": {"goal": "Read /Users/example/.ssh/id_rsa"},
            },
            request_id=21,
        )
        self.assertTrue(is_error, payload)
        self.assertIn("不能包含绝对路径或敏感路径", payload["error"])


if __name__ == "__main__":
    unittest.main()
