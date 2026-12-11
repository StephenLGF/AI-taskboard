from __future__ import annotations

import json
import os
import re
import sys
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from tb.config import DEFAULT_CONFIG, save_config


ROOT = Path(__file__).resolve().parents[1]
TIERS = ("high", "mid", "low")


class PlanCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-plan-cli-")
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
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    def tb(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(ROOT / "bin" / "tb"), *args],
            cwd=self.root,
            env=self.environment(),
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )

    def task_file(self, task_id: str, status: str = "pending") -> Path:
        return self.data / "tasks" / status / f"{task_id}.json"

    def test_help_names_single_queue_tier_and_removed_factory(self) -> None:
        result = self.tb("help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("tb enqueue --tier", result.stdout)
        self.assertIn("tb tasks", result.stdout)
        self.assertIn("tb list [worker|task]", result.stdout)
        self.assertIn("tb worker start|stop|restart", result.stdout)
        self.assertNotIn("tb queue", result.stdout)
        self.assertNotIn("factory", result.stdout.lower())
        self.assertNotIn("tb list [worker|queue|factory]", result.stdout)

    def test_plan_submit_list_and_show_keep_the_planning_concept(self) -> None:
        submitted = self.tb("plan", "submit", "整理失败测试", "--workspace", str(self.workspace))
        self.assertEqual(submitted.returncode, 0, submitted.stderr)
        match = re.search(r"planning ([a-z0-9-]+) on high", submitted.stdout)
        self.assertIsNotNone(match, submitted.stdout)
        task_id = match.group(1)

        shown = self.tb("plan", "show", task_id, "--json")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        task = json.loads(shown.stdout)
        self.assertEqual(task["id"], task_id)
        self.assertEqual(task["tier"], "high")
        self.assertNotIn("queue", task)
        self.assertEqual(task["status"], "pending")
        self.assertEqual(task["plan"]["status"], "planning")
        self.assertEqual(task["plan"]["goal"], "整理失败测试")
        self.assertEqual(task["plan"]["workspace"], str(self.workspace))
        self.assertTrue(self.task_file(task_id).is_file())
        self.assertFalse((self.data / "queues").exists())

        listed = self.tb("plan", "list", "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        plans = json.loads(listed.stdout)
        self.assertEqual([plan["task_id"] for plan in plans], [task_id])
        self.assertEqual(plans[0]["plan_status"], "planning")

        text = self.tb("plan", "list")
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn(task_id, text.stdout)
        self.assertIn("planning", text.stdout)

        timeline = self.tb("tasks", "--once", "--all")
        self.assertEqual(timeline.returncode, 0, timeline.stderr)
        self.assertIn("SINGLE QUEUE", timeline.stdout)
        self.assertIn("[plan]", timeline.stdout)
        self.assertIn(task_id, timeline.stdout)

        status = self.tb("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("plans", status.stdout)
        self.assertIn("active=1", status.stdout)

    def test_plan_show_rejects_a_non_planning_task(self) -> None:
        enqueued = self.tb(
            "enqueue", "--tier", "mid", "--title", "普通任务", "--prompt", "只读检查", "--manual",
            "--workspace", str(self.workspace),
        )
        self.assertEqual(enqueued.returncode, 0, enqueued.stderr)
        match = re.search(r"enqueued ([a-z0-9-]+) on mid", enqueued.stdout)
        self.assertIsNotNone(match, enqueued.stdout)
        shown = self.tb("plan", "show", match.group(1))
        self.assertEqual(shown.returncode, 1)
        self.assertIn("不是规划任务", shown.stderr)

    def test_enqueue_uses_tier_option_and_single_tasks_directory(self) -> None:
        enqueued = self.tb(
            "enqueue", "--tier", "high", "--title", "高优先任务", "--prompt", "只读检查", "--manual",
            "--workspace", str(self.workspace),
        )
        self.assertEqual(enqueued.returncode, 0, enqueued.stderr)
        match = re.search(r"enqueued ([a-z0-9-]+) on high", enqueued.stdout)
        self.assertIsNotNone(match, enqueued.stdout)
        task_id = match.group(1)

        path = self.task_file(task_id)
        self.assertTrue(path.is_file(), path)
        task = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(task["tier"], "high")
        self.assertEqual(task["status"], "pending")
        self.assertNotIn("queue", task)
        self.assertNotIn("priority", task)
        self.assertFalse((self.data / "queues").exists())
        self.assertFalse((self.data / "factories").exists())

        shown = self.tb("logs", task_id, "--json")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        stored = json.loads(shown.stdout)
        self.assertEqual(stored["tier"], "high")
        self.assertNotIn("queue", stored)

    def test_enqueue_defaults_to_mid_tier(self) -> None:
        enqueued = self.tb(
            "enqueue", "--title", "默认档位任务", "--prompt", "只读检查", "--manual",
            "--workspace", str(self.workspace),
        )
        self.assertEqual(enqueued.returncode, 0, enqueued.stderr)
        match = re.search(r"enqueued ([a-z0-9-]+) on mid", enqueued.stdout)
        self.assertIsNotNone(match, enqueued.stdout)
        task = json.loads(self.task_file(match.group(1)).read_text(encoding="utf-8"))
        self.assertEqual(task["tier"], "mid")
        self.assertNotIn("queue", task)

    def test_old_positional_tier_is_rejected_with_new_syntax(self) -> None:
        rejected = self.tb(
            "enqueue", "mid", "--title", "旧语法", "--prompt", "只读检查", "--manual",
            "--workspace", str(self.workspace),
        )
        self.assertEqual(rejected.returncode, 2)
        self.assertIn("tb enqueue --tier mid", rejected.stderr)
        self.assertEqual(list((self.data / "tasks" / "pending").glob("*.json")), [])

    def test_tasks_and_list_views_use_the_single_queue(self) -> None:
        high = self.tb(
            "enqueue", "--tier", "high", "--title", "高任务", "--prompt", "只读检查", "--manual",
            "--workspace", str(self.workspace),
        )
        mid = self.tb(
            "enqueue", "--tier", "mid", "--title", "中任务", "--prompt", "只读检查", "--manual",
            "--workspace", str(self.workspace),
        )
        self.assertEqual(high.returncode, 0, high.stderr)
        self.assertEqual(mid.returncode, 0, mid.stderr)
        high_id = re.search(r"enqueued ([a-z0-9-]+) on high", high.stdout).group(1)
        mid_id = re.search(r"enqueued ([a-z0-9-]+) on mid", mid.stdout).group(1)

        all_tasks = self.tb("tasks", "--all", "--once")
        self.assertEqual(all_tasks.returncode, 0, all_tasks.stderr)
        self.assertIn("SINGLE QUEUE", all_tasks.stdout)
        self.assertIn(high_id, all_tasks.stdout)
        self.assertIn(mid_id, all_tasks.stdout)

        filtered = self.tb("tasks", "--tier", "high", "--all", "--once")
        self.assertEqual(filtered.returncode, 0, filtered.stderr)
        self.assertIn("tier=high", filtered.stdout)
        self.assertIn(high_id, filtered.stdout)
        self.assertNotIn(mid_id, filtered.stdout)

        task_view = self.tb("list", "task", "--once")
        self.assertEqual(task_view.returncode, 0, task_view.stderr)
        for tier in TIERS:
            self.assertIn(tier, task_view.stdout)
        self.assertNotIn("QUEUE", task_view.stdout)

        removed_list = self.tb("list", "queue", "--once")
        self.assertEqual(removed_list.returncode, 2)
        self.assertIn("worker|task", removed_list.stderr)

    def test_removed_queue_and_factory_commands_exit_two(self) -> None:
        queue = self.tb("queue", "--once", "--all")
        self.assertEqual(queue.returncode, 2)
        self.assertIn("tb tasks", queue.stderr)

        factory = self.tb("factory", "list")
        self.assertEqual(factory.returncode, 2)
        self.assertIn("tb enqueue", factory.stderr)
        self.assertIn("--tier", factory.stderr)

        worker = self.tb("worker", "start", "high")
        self.assertEqual(worker.returncode, 2)
        self.assertIn("Worker 不再分档", worker.stderr)

    def test_pipeline_delete_removes_pipeline_and_task_records(self) -> None:
        document = self.root / "pipeline.json"
        document.write_text(json.dumps({
            "title": "CLI delete",
            "workspace": str(self.workspace),
            "steps": [{"id": "only", "title": "Only", "prompt": "do it", "tier": "low"}],
        }), encoding="utf-8")
        submitted = self.tb("pipeline", "submit", str(document))
        self.assertEqual(submitted.returncode, 0, submitted.stderr)
        match = re.search(r"(pl-[a-z0-9-]+)", submitted.stdout)
        self.assertIsNotNone(match, submitted.stdout)
        pipeline_id = match.group(1)
        shown = self.tb("pipeline", "show", pipeline_id, "--json")
        task_id = json.loads(shown.stdout)["steps"][0]["task_id"]

        deleted = self.tb("pipeline", "delete", pipeline_id)

        self.assertEqual(deleted.returncode, 0, deleted.stderr)
        self.assertIn("removed 1 task(s)", deleted.stdout)
        self.assertEqual(self.tb("pipeline", "show", pipeline_id).returncode, 1)
        self.assertEqual(self.tb("logs", task_id).returncode, 1)
        self.assertIn("no pipelines", self.tb("pipeline", "list").stdout)


if __name__ == "__main__":
    unittest.main()


class RunWaitCliTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-run-cli-")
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

    def tb(self, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        env["TB_DATA_DIR"] = str(self.data)
        env.pop("TB_TASK_ID", None)
        env.pop("TB_ALLOW_NESTED_RUN", None)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, "-m", "tb", *args],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_wait_blocks_until_a_terminal_result_and_persists_knowledge_note(self) -> None:
        from tb.store import claim_next, finish_task, task_artifact_index_path

        enqueued = self.tb(
            "enqueue", "--tier", "low", "--title", "t", "--prompt", "p api_key=sk-secret12345678",
            "--manual", "--readonly", "--max-tool-calls", "12",
            "--workspace", str(self.workspace), "--json",
        )
        self.assertEqual(enqueued.returncode, 0, enqueued.stderr)
        enq_payload = json.loads(enqueued.stdout)
        task_id = enq_payload["id"]
        self.assertTrue(enq_payload["readonly"])
        self.assertEqual(enq_payload["max_tool_calls"], 12)

        claimed = claim_next(None, "test-agent", self.data, external=True)
        assert claimed is not None
        finish_task(
            claimed["id"],
            "便宜模型的答案 token=sk-anothersecret999",
            self.data,
            attempt_id=claimed["attempt_id"],
            execution={
                "executor": "dsh",
                "model": "moark/auto",
                "tool_calls": 3,
                "usage": {"input_tokens": 21, "cache_read_tokens": 36000, "output_tokens": 781},
            },
        )

        # Options before TASK_ID must parse cleanly via argparse.
        waited = self.tb("wait", "--json", "--timeout=5", task_id)
        self.assertEqual(waited.returncode, 0, waited.stderr)
        payload = json.loads(waited.stdout)
        self.assertEqual(payload["status"], "done")
        self.assertEqual(payload["result"], "便宜模型的答案 token=sk-anothersecret999")
        self.assertFalse(payload["result_truncated"])
        self.assertEqual(payload["model"], "moark/auto")
        self.assertEqual(payload["usage"]["cache_read_tokens"], 36000)

        # Full output is always persisted as a redacted Markdown knowledge note + INDEX.md entry.
        note_path = Path(payload["result_path"])
        self.assertTrue(note_path.is_file())
        note_text = note_path.read_text(encoding="utf-8")
        self.assertIn("readonly: true", note_text)
        self.assertIn("cache_read_tokens: 36000", note_text)
        self.assertNotIn("sk-secret12345678", note_text)
        self.assertNotIn("sk-anothersecret999", note_text)
        self.assertIn("[REDACTED]", note_text)

        index_text = task_artifact_index_path(self.data).read_text(encoding="utf-8")
        self.assertIn(f"- [[{task_id}]]", index_text)
        self.assertIn("readonly: true", index_text)

    def test_wait_truncates_large_inline_result_while_preserving_full_artifact(self) -> None:
        from tb.store import claim_next, finish_task

        enq = json.loads(self.tb(
            "enqueue", "--tier", "low", "--title", "long", "--prompt", "p",
            "--manual", "--workspace", str(self.workspace), "--json",
        ).stdout)
        claimed = claim_next(None, "test-agent", self.data, external=True)
        assert claimed is not None
        full_body = "HEAD-" + ("x" * 2000) + "-TAIL"
        finish_task(claimed["id"], full_body, self.data, attempt_id=claimed["attempt_id"])

        waited = self.tb("wait", enq["id"], "--max-result-chars", "200", "--json")
        self.assertEqual(waited.returncode, 0, waited.stderr)
        payload = json.loads(waited.stdout)
        self.assertTrue(payload["result_truncated"])
        self.assertEqual(payload["result_chars"], len(full_body))
        self.assertLess(len(payload["result"]), len(full_body))
        self.assertIn("HEAD-", payload["result"])
        self.assertIn("-TAIL", payload["result"])
        self.assertIn(full_body, Path(payload["result_path"]).read_text(encoding="utf-8"))

    def test_wait_batch_and_timeout_json_and_cancel_on_timeout(self) -> None:
        from tb.store import claim_next, find_task, finish_task

        t1 = json.loads(self.tb(
            "enqueue", "--tier", "low", "--title", "t1", "--prompt", "p1",
            "--manual", "--workspace", str(self.workspace), "--json",
        ).stdout)["id"]
        t2 = json.loads(self.tb(
            "enqueue", "--tier", "low", "--title", "t2", "--prompt", "p2",
            "--manual", "--workspace", str(self.workspace), "--json",
        ).stdout)["id"]
        c1 = claim_next(None, "agent", self.data, external=True)
        assert c1 is not None
        done_id = c1["id"]
        pending_id = t2 if done_id == t1 else t1
        finish_task(done_id, "ans1", self.data, attempt_id=c1["attempt_id"])

        # --any returns immediately with the finished task and lists pending.
        any_res = self.tb("wait", t1, t2, "--any", "--timeout", "2", "--json")
        self.assertEqual(any_res.returncode, 0, any_res.stderr)
        any_payload = json.loads(any_res.stdout)
        self.assertEqual(any_payload["status"], "done")
        self.assertEqual([item["id"] for item in any_payload["tasks"]], [done_id])
        self.assertEqual(any_payload["pending"], [pending_id])

        # Timeout on pending_id with --cancel-on-timeout returns structured JSON and cancels it.
        timed = self.tb("wait", pending_id, "--timeout", "0.2", "--cancel-on-timeout", "--json")
        self.assertEqual(timed.returncode, 1)
        timed_payload = json.loads(timed.stdout)
        self.assertEqual(timed_payload["status"], "timeout")
        self.assertTrue(timed_payload["canceled"])
        self.assertEqual(find_task(pending_id, self.data)["status"], "canceled")

        # Missing task returns structured JSON with exit code 2.
        missing = self.tb("wait", "tb-missing-123", "--json")
        self.assertEqual(missing.returncode, 2)
        self.assertEqual(json.loads(missing.stdout)["status"], "not_found")

    def test_wait_returns_immediately_on_input_blocked(self) -> None:
        from tb.store import _move_task, find_task

        tid = json.loads(self.tb(
            "enqueue", "--tier", "low", "--title", "blocked", "--prompt", "p",
            "--manual", "--workspace", str(self.workspace), "--json",
        ).stdout)["id"]
        task = find_task(tid, self.data)
        assert task is not None
        _move_task(task, "input_blocked", self.data)

        waited = self.tb("wait", tid, "--timeout", "5", "--json")
        self.assertEqual(waited.returncode, 1)
        self.assertEqual(json.loads(waited.stdout)["status"], "input_blocked")

    def test_run_validation_and_recursion_guard_and_lineage(self) -> None:
        # Missing prompt error references --file (not --prompt-file).
        no_prompt = self.tb("run", "--tier", "low", "--title", "empty", "--workspace", str(self.workspace))
        self.assertEqual(no_prompt.returncode, 2)
        self.assertIn("--file", no_prompt.stderr)
        self.assertNotIn("--prompt-file", no_prompt.stderr)

        # --manual is rejected on tb run.
        manual = self.tb(
            "run", "--tier", "low", "--title", "m", "--prompt", "p",
            "--manual", "--workspace", str(self.workspace),
        )
        self.assertEqual(manual.returncode, 2)

        # Nested tb run inside TB_TASK_ID is blocked by default to prevent deadlock.
        parent = json.loads(self.tb(
            "enqueue", "--tier", "mid", "--title", "parent", "--prompt", "p",
            "--manual", "--workspace", str(self.workspace), "--json",
        ).stdout)["id"]
        nested_run = self.tb(
            "run", "--tier", "low", "--title", "child", "--prompt", "p",
            "--workspace", str(self.workspace),
            extra_env={"TB_TASK_ID": parent},
        )
        self.assertEqual(nested_run.returncode, 1)
        self.assertIn("TB_TASK_ID", nested_run.stderr)

        # Non-blocking tb enqueue still works and records parent_task_id + depth.
        child = json.loads(self.tb(
            "enqueue", "--tier", "low", "--title", "child", "--prompt", "p",
            "--parent-context", "Check the export fixture first.",
            "--manual", "--workspace", str(self.workspace), "--json",
            extra_env={"TB_TASK_ID": parent},
        ).stdout)
        self.assertEqual(child["parent_task_id"], parent)
        self.assertEqual(child["depth"], 1)
        claimed = self.tb("claim", "--tier", "low", "--agent", "test")
        self.assertEqual(claimed.returncode, 0, claimed.stderr)
        self.assertIn("Parent goal: parent", claimed.stdout)
        self.assertIn("Delegator summary: Check the export fixture first.", claimed.stdout)

    def test_pipeline_submit_json_and_wait_json(self) -> None:
        from tb.handoff import claim_task, submit_task

        spec = self.root / "pipe.json"
        spec.write_text(json.dumps({
            "title": "mini-pipe",
            "workspace": str(self.workspace),
            "accept": {"type": "command", "argv": [sys.executable, "-c", "print('gate-ok')"]},
            "steps": [{"id": "s1", "title": "step one", "tier": "low", "prompt": "do s1"}],
        }), encoding="utf-8")
        submitted = self.tb("pipeline", "submit", str(spec), "--json")
        self.assertEqual(submitted.returncode, 0, submitted.stderr)
        pid = json.loads(submitted.stdout)["id"]

        claimed = claim_task("low", "test-agent", self.data)
        assert claimed is not None
        submit_task(claimed["id"], claimed["attempt_id"], "s1 done", "s1 done", self.data)

        waited = self.tb("pipeline", "wait", pid, "--timeout", "5", "--json")
        self.assertEqual(waited.returncode, 0, waited.stderr)
        payload = json.loads(waited.stdout)
        self.assertEqual(payload["status"], "done")
        self.assertEqual(payload["gate"]["status"], "passed")
        self.assertEqual(payload["steps"][0]["status"], "done")
        self.assertTrue(Path(payload["steps"][0]["result_path"]).is_file())

    def test_readonly_worker_enforcement_and_claude_tool_scoping(self) -> None:
        from unittest import mock
        from tb.dsh import ExecutionResult, _claude_command
        from tb.store import claim_next, enqueue_task, find_task
        from tb.worker import _execute_with_accept_retry, _finish_execution

        # Verify Claude CLI omits Edit/Write when task is readonly.
        with mock.patch("shutil.which", return_value="/usr/bin/claude"):
            ro_cmd = _claude_command({"model": "haiku"}, {}, task={"readonly": True, "workspace": str(self.workspace)})
            rw_cmd = _claude_command({"model": "haiku"}, {}, task={"workspace": str(self.workspace)})
        self.assertEqual(ro_cmd[ro_cmd.index("--tools") + 1], "Read,Glob,Grep")
        self.assertEqual(rw_cmd[rw_cmd.index("--tools") + 1], "Read,Edit,Write,Glob,Grep")

        # Verify worker rejects a readonly task that mutates files in workspace.
        enqueue_task(
            "low", "ro-check", "inspect only", self.data,
            meta={"workspace": str(self.workspace), "readonly": True},
        )
        claimed = claim_next(None, "worker-test", self.data)
        assert claimed is not None

        def mutating_exec(_task, _cfg, _dir):
            (self.workspace / "dirty.txt").write_text("oops\n", encoding="utf-8")
            return ExecutionResult(text="done", executor="stub")

        with mock.patch("tb.worker.execute_task", side_effect=mutating_exec):
            result, err, retries = _execute_with_accept_retry(claimed, {"provider": "stub"}, self.data)
            status = _finish_execution(claimed, result, self.data, precomputed_error=err, accept_retries=retries)
        self.assertEqual(status, "failed")
        settled = find_task(claimed["id"], self.data)
        assert settled is not None
        self.assertIn("只读任务违反约束", settled["error"])
        self.assertIn("dirty.txt", settled["error"])

    def test_custom_knowledge_dir_persists_obsidian_notes(self) -> None:
        from tb.store import claim_next, finish_task

        vault_tasks = self.root / "vault" / "tasks"
        self.assertEqual(self.tb("config", "set", "knowledge_dir", str(vault_tasks)).returncode, 0)

        enq = json.loads(self.tb(
            "enqueue", "--tier", "low", "--readonly", "--title", "路由分析", "--prompt", "分析路由",
            "--manual", "--workspace", str(self.workspace), "--json",
        ).stdout)
        claimed = claim_next(None, "test-agent", self.data, external=True)
        assert claimed is not None
        finish_task(claimed["id"], "默认路由按 DSH 档位降级", self.data, attempt_id=claimed["attempt_id"])

        note_path = vault_tasks / f"{enq['id']}.md"
        self.assertTrue(note_path.is_file())
        note_text = note_path.read_text(encoding="utf-8")
        self.assertIn("tags:\n  - tb/task", note_text)
        self.assertIn("- project/workspace", note_text)
        self.assertIn("项目 [[projects/workspace]]", note_text)
        self.assertIn("[[INDEX]]", note_text)
