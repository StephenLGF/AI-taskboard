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
from tb.context_metrics import build_context_metrics, compare_context_metrics
from tb.dsh import ExecutionResult
from tb.store import enqueue_task, find_task
from tb.worker import run_worker_loop

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_BODY = "PRIVATE_PARENT_BODY_MUST_NEVER_ENTER_METRICS"


class ParentContextMetricsTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-context-metrics-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data = self.root / "data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        config = deepcopy(DEFAULT_CONFIG)
        config["auto_start_workers"] = False
        config["idle_timeout_seconds"] = 0.01
        config["poll_interval_seconds"] = 0.01
        config["accept_retry_limit"] = 0
        save_config(config, self.data / "config.yaml")

    def _run(self, execute) -> None:
        with mock.patch("tb.worker.execute_task", side_effect=execute), mock.patch(
            "tb.worker.signal.signal"
        ):
            self.assertEqual(run_worker_loop(self.data), 0)

    def _accept(self, answer: str, marker: str = "ANSWER_MISMATCH") -> dict:
        script = (
            "from pathlib import Path\n"
            f"assert Path('answer.txt').read_text() == {answer!r}, {marker!r}\n"
        )
        return {"type": "command", "argv": [sys.executable, "-c", script]}

    def test_pair_with_and_without_structured_summary_is_comparable(self) -> None:
        with_task = enqueue_task(
            "mid",
            "AB-pair::with-summary",
            "Perform the same representative delegation.",
            self.data,
            meta={
                "workspace": str(self.workspace),
                "accept": self._accept("ok-with"),
                "parent_context": {
                    "goal": "Deliver the same result with a structured brief",
                    "decisions": [PRIVATE_BODY],
                    "artifacts": ["tests/test_parent_context_metrics.py:1"],
                },
                "context_ab": {"family": "pair", "cell": "with_summary"},
            },
        )
        without_task = enqueue_task(
            "mid",
            "AB-pair::without-summary",
            "Perform the same representative delegation.",
            self.data,
            meta={
                "workspace": str(self.workspace),
                "accept": self._accept("ok-without"),
                "context_ab": {"family": "pair", "cell": "without_summary"},
            },
        )
        answers = {with_task["id"]: "ok-with", without_task["id"]: "ok-without"}
        usage = {
            with_task["id"]: {
                "input_tokens": 70,
                "cache_read_tokens": 10,
                "cache_write_tokens": 5,
                "output_tokens": 15,
                "total_tokens": 100,
                "steps": 2,
            },
            without_task["id"]: {
                "input_tokens": 40,
                "output_tokens": 10,
                "total_tokens": 50,
                "steps": 1,
            },
        }

        def execute(current, _config, _data):
            task_id = current["id"]
            (self.workspace / "answer.txt").write_text(answers[task_id], encoding="utf-8")
            return ExecutionResult(
                text=f"result for {answers[task_id]}",
                executor="stub",
                model="stub-same-model",
                tool_calls=2 if task_id == with_task["id"] else 3,
                usage=usage[task_id],
            )

        self._run(execute)

        stored_with = find_task(with_task["id"], self.data)
        stored_without = find_task(without_task["id"], self.data)
        assert stored_with is not None and stored_without is not None
        self.assertEqual(stored_with["status"], "done")
        self.assertEqual(stored_without["status"], "done")
        self.assertEqual(stored_with["acceptance"]["status"], "done")
        self.assertEqual(stored_without["acceptance"]["status"], "done")

        with_metrics = stored_with["context_metrics"]
        without_metrics = stored_without["context_metrics"]
        self.assertEqual(with_metrics["injection"]["source"], "caller_structured")
        self.assertEqual(
            with_metrics["injection"]["chars"],
            len(stored_with["parent_context"]),
        )
        self.assertGreater(with_metrics["injection"]["chars"], 0)
        self.assertFalse(with_metrics["injection"]["truncated"])
        self.assertEqual(
            without_metrics["injection"],
            {"source": None, "chars": 0, "truncated": False},
        )

        self.assertEqual(with_metrics["execution"]["model"], "stub-same-model")
        self.assertEqual(with_metrics["execution"]["tool_calls"], 2)
        self.assertEqual(with_metrics["execution"]["usage"]["total_tokens"], 100)
        self.assertEqual(without_metrics["execution"]["tool_calls"], 3)
        self.assertEqual(without_metrics["execution"]["usage"]["total_tokens"], 50)
        self.assertEqual(with_metrics["acceptance"]["first"], {"status": "passed", "error": None})
        self.assertEqual(with_metrics["acceptance"]["final"], {"status": "passed", "error": None})
        self.assertIsNotNone(with_metrics["duration_seconds"])
        self.assertGreaterEqual(with_metrics["duration_seconds"], 0)

        # The metric block is schema-only: the injected brief itself never leaks.
        self.assertNotIn(PRIVATE_BODY, json.dumps(with_metrics, ensure_ascii=False))
        self.assertNotIn(PRIVATE_BODY, json.dumps(without_metrics, ensure_ascii=False))

        report = compare_context_metrics(
            [stored_with, stored_without],
            model="stub-same-model",
            family="pair",
        )
        self.assertEqual(report["unit"], "delegation")
        self.assertEqual(report["samples"], {"with_summary": 1, "without_summary": 1})
        self.assertEqual(report["metrics"]["injected_chars"]["with_summary"]["n"], 1)
        self.assertEqual(report["metrics"]["injected_chars"]["without_summary"]["mean"], 0.0)
        self.assertEqual(report["metrics"]["tool_calls"]["with_summary"]["mean"], 2.0)
        self.assertEqual(report["metrics"]["tool_calls"]["without_summary"]["mean"], 3.0)
        self.assertEqual(report["metrics"]["total_tokens"]["with_summary"]["mean"], 100.0)
        self.assertIsNone(report["conclusion"])
        self.assertTrue(any("样本量不足" in warning for warning in report["warnings"]))

        # The same report is reproducible from the isolated data directory.
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "tb.context_metrics",
                "--data-dir",
                str(self.data),
                "--model",
                "stub-same-model",
                "--family",
                "pair",
                "--json",
            ],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        cli_report = json.loads(result.stdout)
        self.assertEqual(cli_report["samples"], report["samples"])
        self.assertEqual(
            cli_report["metrics"]["tool_calls"],
            report["metrics"]["tool_calls"],
        )
        self.assertIsNone(cli_report["conclusion"])

    def test_first_and_final_acceptance_survive_an_accept_retry(self) -> None:
        config = deepcopy(DEFAULT_CONFIG)
        config["auto_start_workers"] = False
        config["idle_timeout_seconds"] = 0.01
        config["poll_interval_seconds"] = 0.01
        config["accept_retry_limit"] = 1
        save_config(config, self.data / "config.yaml")
        task = enqueue_task(
            "mid",
            "retry-acceptance",
            "Write the accepted answer.",
            self.data,
            meta={
                "workspace": str(self.workspace),
                "accept": self._accept("ok", marker="FIRST_ATTEMPT_MISMATCH"),
            },
        )
        calls = {"n": 0}

        def execute(_current, _config, _data):
            calls["n"] += 1
            answer = "wrong" if calls["n"] == 1 else "ok"
            (self.workspace / "answer.txt").write_text(answer, encoding="utf-8")
            return ExecutionResult(
                text=answer,
                executor="stub",
                model="stub-same-model",
                tool_calls=calls["n"],
                usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            )

        self._run(execute)

        stored = find_task(task["id"], self.data)
        assert stored is not None
        self.assertEqual(calls["n"], 2)
        self.assertEqual(stored["status"], "done")
        self.assertEqual(stored["execution"]["accept_retries"], 1)
        metrics = stored["context_metrics"]
        self.assertEqual(metrics["acceptance"]["first"]["status"], "rejected")
        self.assertIn("FIRST_ATTEMPT_MISMATCH", metrics["acceptance"]["first"]["error"])
        self.assertEqual(metrics["acceptance"]["final"]["status"], "passed")
        self.assertIsNone(metrics["acceptance"]["final"]["error"])
        self.assertIsNotNone(metrics["duration_seconds"])

    def test_legacy_record_gets_null_metrics_without_reading_context_text(self) -> None:
        legacy = {
            "id": "tb-legacy",
            "title": "legacy task",
            "status": "done",
            "parent_context": PRIVATE_BODY,
            "parent_context_source": None,
            "started_at": None,
            "finished_at": "2026-01-01T00:00:00+00:00",
            "execution": {},
        }
        metrics = build_context_metrics(legacy)
        self.assertEqual(
            set(metrics),
            {"schema_version", "injection", "execution", "acceptance", "duration_seconds"},
        )
        self.assertEqual(
            metrics["injection"],
            {"source": None, "chars": None, "truncated": None},
        )
        self.assertEqual(
            metrics["execution"],
            {
                "executor": None,
                "model": None,
                "tool_calls": None,
                "usage": None,
            },
        )
        self.assertEqual(metrics["acceptance"], {"first": None, "final": None})
        self.assertIsNone(metrics["duration_seconds"])
        self.assertNotIn(PRIVATE_BODY, json.dumps(metrics, ensure_ascii=False))

    def test_comparison_requires_one_model_and_never_invents_a_conclusion(self) -> None:
        first = {
            "id": "a",
            "status": "done",
            "finished_at": "2026-01-01T00:00:01+00:00",
            "execution": {"model": "model-a"},
            "context_ab": {"family": "pair", "cell": "with_summary"},
        }
        second = {
            "id": "b",
            "status": "done",
            "finished_at": "2026-01-01T00:00:02+00:00",
            "execution": {"model": "model-b"},
            "context_ab": {"family": "pair", "cell": "without_summary"},
        }
        with self.assertRaises(ValueError):
            compare_context_metrics([first, second], family="pair")

        one_sided = compare_context_metrics([first], family="pair")
        self.assertEqual(one_sided["samples"], {"with_summary": 1, "without_summary": 0})
        self.assertTrue(any("缺少对照组" in warning for warning in one_sided["warnings"]))
        self.assertIsNone(one_sided["conclusion"])
        self.assertEqual(one_sided["deltas"], {})


if __name__ == "__main__":
    unittest.main()
