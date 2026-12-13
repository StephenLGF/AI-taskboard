from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

from tb.config import DEFAULT_CONFIG, save_config
from tb.handoff import claim_task, submit_task
from tb.mcp_server import call_tool, handle_message
from tb.store import claim_next, find_task, finish_task

ROOT = Path(__file__).resolve().parents[1]


class McpServerTests(unittest.TestCase):
    def setUp(self) -> None:
        environment = mock.patch.dict(os.environ, {"TB_TASK_ID": "", "TB_ALLOW_NESTED_RUN": ""})
        environment.start()
        self.addCleanup(environment.stop)
        temporary = tempfile.TemporaryDirectory(prefix="tb-mcp-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data = self.root / "data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        config = deepcopy(DEFAULT_CONFIG)
        config["auto_start_workers"] = False
        save_config(config, self.data / "config.yaml")

    def test_stdio_subprocess_handshake_and_tools_list(self) -> None:
        env = os.environ.copy()
        env["TB_DATA_DIR"] = str(self.data)
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test"}},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "no/such"},
        ]
        stdin_text = "\n".join(json.dumps(item) for item in requests) + "\nnot-json\n"
        proc = subprocess.run(
            [sys.executable, "-m", "tb", "mcp"],
            cwd=str(ROOT),
            env=env,
            input=stdin_text,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        # 5 responses: initialize, ping, tools/list, unknown method, parse error (notification has no response).
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[0]["id"], 1)
        self.assertEqual(lines[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "tb")
        self.assertEqual(lines[1], {"jsonrpc": "2.0", "id": 2, "result": {}})
        tool_names = [tool["name"] for tool in lines[2]["result"]["tools"]]
        self.assertEqual(
            tool_names,
            ["tb_explore", "tb_delegate", "tb_wait", "tb_pipeline", "tb_search_artifacts"],
        )
        self.assertEqual(lines[3]["error"]["code"], -32601)
        self.assertEqual(lines[4]["error"]["code"], -32700)

    def test_explore_async_wait_and_search_artifacts(self) -> None:
        enq, is_err = call_tool(
            "tb_explore",
            {
                "title": "梳理路由链路",
                "prompt": "查看 worker.py 的配额降级顺序",
                "workspace": str(self.workspace),
                "async": True,
            },
            self.data,
        )
        self.assertFalse(is_err)
        self.assertEqual(enq["tier"], "low")
        self.assertTrue(enq["readonly"])
        self.assertEqual(enq["max_tool_calls"], 40)

        claimed = claim_next(None, "worker-test", self.data)
        assert claimed is not None
        self.assertEqual(claimed["timeout_seconds"], 600)
        finish_task(
            claimed["id"],
            "路由顺序：Gemini -> Claude -> DSH high（详细关键字: QUOTA_ROUTE_EVIDENCE）",
            self.data,
            attempt_id=claimed["attempt_id"],
            execution={
                "executor": "dsh",
                "model": "moark/auto",
                "tool_calls": 4,
                "usage": {"input_tokens": 30, "cache_read_tokens": 12000, "output_tokens": 200},
            },
        )

        waited, is_err = call_tool("tb_wait", {"task_ids": [enq["id"]], "timeout": 5}, self.data)
        self.assertFalse(is_err)
        self.assertEqual(waited["status"], "done")
        self.assertEqual(waited["model"], "moark/auto")
        self.assertEqual(waited["usage"]["cache_read_tokens"], 12000)
        self.assertTrue(Path(waited["result_path"]).is_file())

        # Search by keyword in index/body.
        found, is_err = call_tool(
            "tb_search_artifacts",
            {"query": "QUOTA_ROUTE_EVIDENCE", "workspace": str(self.workspace)},
            self.data,
        )
        self.assertFalse(is_err)
        self.assertEqual(found["count"], 1)
        self.assertEqual(found["entries"][0]["task_id"], enq["id"])

        # Direct read by task_id with truncation.
        note, is_err = call_tool(
            "tb_search_artifacts",
            {"task_id": enq["id"], "max_chars": 260},
            self.data,
        )
        self.assertFalse(is_err)
        self.assertTrue(note["found"])
        self.assertTrue(note["truncated"])
        self.assertIn("梳理路由链路", note["content"])
        self.assertIn("QUOTA_ROUTE_EVIDENCE", note["content"])

        # Path traversal in task_id is rejected.
        resp = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"name": "tb_search_artifacts", "arguments": {"task_id": "../secret"}},
            },
            self.data,
        )
        assert resp is not None
        self.assertTrue(resp["result"]["isError"])

    def test_delegate_blocks_nested_sync_but_allows_async_with_lineage(self) -> None:
        parent, _ = call_tool(
            "tb_delegate",
            {
                "title": "parent",
                "prompt": "do parent",
                "workspace": str(self.workspace),
                "async": True,
            },
            self.data,
        )
        with mock.patch.dict(os.environ, {"TB_TASK_ID": parent["id"]}, clear=False):
            resp = handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {
                        "name": "tb_delegate",
                        "arguments": {
                            "title": "nested-sync",
                            "prompt": "p",
                            "workspace": str(self.workspace),
                            "async": False,
                        },
                    },
                },
                self.data,
            )
            assert resp is not None
            self.assertTrue(resp["result"]["isError"])
            self.assertIn("TB_TASK_ID", resp["result"]["content"][0]["text"])

            child, is_err = call_tool(
                "tb_delegate",
                {
                    "title": "nested-async",
                    "prompt": "p",
                    "parent_context": "Verified in tests/export.csv",
                    "workspace": str(self.workspace),
                    "accept_command": "true",
                    "async": True,
                },
                self.data,
            )
            self.assertFalse(is_err)
            self.assertEqual(child["parent_task_id"], parent["id"])
            self.assertEqual(child["depth"], 1)
            saved_child = find_task(child["id"], self.data)
            self.assertIn("Parent task brief: do parent", saved_child["parent_context"])
            self.assertIn("Delegator summary: Verified in tests/export.csv", saved_child["parent_context"])

    def test_pipeline_inline_spec_and_wait(self) -> None:
        spec = {
            "title": "mcp-pipe",
            "workspace": str(self.workspace),
            "accept": {"type": "command", "argv": [sys.executable, "-c", "print('mcp-gate-ok')"]},
            "steps": [{"id": "s1", "title": "step1", "tier": "low", "prompt": "do step1"}],
        }
        submitted, is_err = call_tool("tb_pipeline", {"spec": spec, "wait": False}, self.data)
        self.assertFalse(is_err)
        pid = submitted["id"]

        claimed = claim_task("low", "test-agent", self.data)
        assert claimed is not None
        submit_task(claimed["id"], claimed["attempt_id"], "done s1", "done s1", self.data)

        waited, is_err = call_tool("tb_pipeline", {"pipeline_id": pid, "wait": True, "timeout": 5}, self.data)
        self.assertFalse(is_err)
        self.assertEqual(waited["status"], "done")
        self.assertEqual(waited["gate"]["status"], "passed")
        self.assertTrue(Path(waited["steps"][0]["result_path"]).is_file())


if __name__ == "__main__":
    unittest.main()
