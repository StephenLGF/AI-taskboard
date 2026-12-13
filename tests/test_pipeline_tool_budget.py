from __future__ import annotations

import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from tb.pipeline import (
    _save,
    format_pipeline,
    load_pipeline,
    on_task_settled,
    retry_pipeline,
    submit_pipeline,
    validate_pipeline,
)
from tb.store import claim_next, enqueue_task, fail_task, find_task, finish_task
from tb.worker import execute_task


FAKE_DSH = Path(__file__).with_name("fake_dsh.py")
PASS_ACCEPT = [
    sys.executable,
    "-c",
    "from pathlib import Path; import sys; "
    "assert Path('agent-output.txt').read_text() == 'changed'; "
    "assert sys.stdin.read() == 'done'",
]
FAIL_ACCEPT = [
    sys.executable,
    "-c",
    "import sys; print('REAL_ACCEPT_FAILURE', file=sys.stderr); raise SystemExit(9)",
]


class PipelineToolBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.environment = mock.patch.dict(
            os.environ,
            {
                "DSH_HOME": str(self.root / "dsh-home"),
                "FAKE_DSH_MODE": "budget",
                "FAKE_DSH_TOOL_CALLS": "81",
                "FAKE_DSH_BUDGET_DELAY": "0.1",
            },
            clear=False,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.claude_command = self.root / "fake claude"
        self.claude_command.write_text(
            "#!/bin/sh\nexec "
            + shlex.quote(sys.executable)
            + " "
            + shlex.quote(str(FAKE_DSH))
            + ' "$@"\n',
            encoding="utf-8",
        )
        self.claude_command.chmod(0o755)

    def case(self, executor: str) -> tuple[Path, Path, dict]:
        root = self.root / executor
        workspace = root / "workspace"
        workspace.mkdir(parents=True)
        data_dir = root / "data"
        if executor == "claude_cli":
            config = {
                "provider": "claude_cli",
                "model": "sonnet",
                "claude_command": str(self.claude_command),
                "dsh_timeout_seconds": 5,
            }
        else:
            config = {
                "provider": "dsh",
                "model": "deepseek-chat",
                "dsh_command": shlex.join([sys.executable, str(FAKE_DSH)]),
                "dsh_timeout_seconds": 5,
                "api_key_env": "TB_TEST_API_KEY",
            }
        return workspace, data_dir, config

    def submit(
        self,
        executor: str,
        *,
        budget: int = 80,
        mode: str | None = None,
        accept: list[str] | None = None,
    ) -> tuple[dict, dict, dict, Path, dict]:
        workspace, data_dir, config = self.case(executor)
        document = {
            "title": f"tool budget {executor}",
            "workspace": str(workspace),
            "max_step_tool_calls": budget,
            "steps": [{
                "id": "fix",
                "title": "Fix fixture",
                "prompt": "Use the fixture tools and return done.",
                "executor": executor,
                "accept": {"type": "command", "argv": accept or PASS_ACCEPT, "timeout_seconds": 2},
            }],
        }
        if mode is not None:
            document["tool_budget_mode"] = mode
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            pipeline = submit_pipeline(document, data_dir)
        task = claim_next(None, "budget-test", data_dir)
        assert task is not None
        return pipeline, task, config, data_dir, document

    def settle(self, pipeline: dict, task: dict, result, data_dir: Path) -> dict:
        finish_task(
            task["id"],
            result.text,
            data_dir,
            attempt_id=task["attempt_id"],
            execution=result.metadata(),
        )
        on_task_settled(task["id"], data_dir, autostart=False)
        return load_pipeline(pipeline["id"], data_dir)

    def test_default_warn_returns_success_and_preserves_independent_acceptance(self) -> None:
        for executor in ("dsh", "claude_cli"):
            with self.subTest(executor=executor):
                pipeline, task, config, data_dir, _document = self.submit(executor)
                self.assertEqual(pipeline["tool_budget_mode"], "warn")
                self.assertEqual(task["max_tool_calls"], 80)
                self.assertEqual(task["tool_budget_mode"], "warn")

                result = execute_task(task, config, data_dir)

                self.assertEqual(result.text, "done")
                self.assertEqual(result.tool_calls, 81)
                self.assertEqual(len(result.diagnostics), 1)
                self.assertIn("81 > 80", result.diagnostics[0])
                self.assertTrue((Path(task["workspace"]) / "agent-output.txt").is_file())
                saved = self.settle(pipeline, task, result, data_dir)
                step = saved["steps"][0]
                self.assertEqual(step["status"], "done")
                self.assertIsNone(step["error"])
                self.assertEqual(step["tool_calls"], 81)
                self.assertIn("81 > 80", step["tool_budget_diagnostic"])
                stored = find_task(task["id"], data_dir)
                assert stored is not None
                self.assertEqual(stored["execution"]["diagnostics"], result.diagnostics)
                self.assertIn("超预算，仅提示", format_pipeline(saved, data_dir))

    def test_explicit_hard_mode_stops_and_survives_failure_retry(self) -> None:
        for executor in ("dsh", "claude_cli"):
            with self.subTest(executor=executor):
                pipeline, task, config, data_dir, _document = self.submit(executor, mode="hard")
                self.assertEqual(task["tool_budget_mode"], "hard")
                with self.assertRaises(RuntimeError) as caught:
                    execute_task(task, config, data_dir)
                self.assertIn("81 > 80", str(caught.exception))
                self.assertIn("已截停", str(caught.exception))
                self.assertFalse((Path(task["workspace"]) / "agent-output.txt").exists())

                fail_task(
                    task["id"],
                    f"RuntimeError: {caught.exception}",
                    data_dir,
                    attempt_id=task["attempt_id"],
                )
                on_task_settled(task["id"], data_dir, autostart=False)
                with mock.patch("tb.pipeline._autostart", lambda *_args: None):
                    retry_pipeline(pipeline["id"], data_dir)
                retried = claim_next(None, "budget-retry", data_dir)
                assert retried is not None
                self.assertEqual(retried["id"], task["id"])
                self.assertEqual(retried["max_tool_calls"], 80)
                self.assertEqual(retried["tool_budget_mode"], "hard")
                with self.assertRaisesRegex(RuntimeError, r"81 > 80.*已截停"):
                    execute_task(retried, config, data_dir)

    def test_warn_does_not_hide_real_acceptance_failure(self) -> None:
        for executor in ("dsh", "claude_cli"):
            with self.subTest(executor=executor):
                pipeline, task, config, data_dir, _document = self.submit(
                    executor, accept=FAIL_ACCEPT
                )
                result = execute_task(task, config, data_dir)
                self.assertEqual(result.tool_calls, 81)
                self.assertEqual(len(result.diagnostics), 1)

                saved = self.settle(pipeline, task, result, data_dir)

                step = saved["steps"][0]
                self.assertEqual(step["status"], "rejected")
                self.assertIn("REAL_ACCEPT_FAILURE", step["error"])
                self.assertIn("退出码 9", step["error"])
                self.assertNotIn("已截停", step["error"])
                self.assertIn("81 > 80", step["tool_budget_diagnostic"])

    def test_zero_disables_budget_and_warning(self) -> None:
        for executor in ("dsh", "claude_cli"):
            with self.subTest(executor=executor):
                pipeline, task, config, data_dir, _document = self.submit(executor, budget=0)
                self.assertIsNone(task["max_tool_calls"])
                result = execute_task(task, config, data_dir)
                self.assertEqual(result.tool_calls, 81)
                self.assertEqual(result.diagnostics, [])
                saved = self.settle(pipeline, task, result, data_dir)
                self.assertEqual(saved["steps"][0]["status"], "done")
                self.assertNotIn("tool_budget_diagnostic", saved["steps"][0])
                self.assertNotIn("超预算", format_pipeline(saved, data_dir))

    def test_legacy_pipeline_and_inflight_task_default_to_warn(self) -> None:
        pipeline, task, config, data_dir, _document = self.submit("dsh")
        pipeline.pop("tool_budget_mode", None)
        _save(pipeline, data_dir)
        task.pop("tool_budget_mode", None)

        result = execute_task(task, config, data_dir)

        self.assertEqual(result.text, "done")
        self.assertEqual(result.tool_calls, 81)
        self.assertEqual(len(result.diagnostics), 1)
        saved = self.settle(pipeline, task, result, data_dir)
        self.assertEqual(saved["steps"][0]["status"], "done")
        self.assertIn("81 > 80", saved["steps"][0]["tool_budget_diagnostic"])

    def test_standalone_manual_tool_limit_remains_hard(self) -> None:
        for executor in ("dsh", "claude_cli"):
            with self.subTest(executor=executor):
                workspace, data_dir, config = self.case(executor)
                enqueue_task(
                    "mid",
                    "Standalone budget",
                    "Use tools and return done.",
                    data_dir,
                    meta={"workspace": str(workspace), "executor": executor, "max_tool_calls": 80},
                )
                task = claim_next(None, "standalone-budget", data_dir)
                assert task is not None
                self.assertNotIn("pipeline_id", task)
                self.assertNotIn("tool_budget_mode", task)
                with self.assertRaisesRegex(RuntimeError, r"81 > 80.*已截停"):
                    execute_task(task, config, data_dir)

    def test_tool_budget_mode_is_validated(self) -> None:
        document = {
            "title": "invalid budget mode",
            "workspace": str(self.root),
            "tool_budget_mode": "strict",
            "steps": [{"id": "a", "title": "A", "prompt": "do a"}],
        }
        with self.assertRaisesRegex(ValueError, "tool_budget_mode.*warn.*hard"):
            validate_pipeline(document)


if __name__ == "__main__":
    unittest.main()
