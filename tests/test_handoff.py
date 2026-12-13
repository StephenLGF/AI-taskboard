from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tb.handoff import available_tasks, claim_task, fail_submission, submit_task
from tb.config import DEFAULT_CONFIG, save_config
from tb.pipeline import delete_pipeline, load_pipeline, retry_pipeline, submit_pipeline
from tb.store import (
    TaskStateConflict,
    cancel_task,
    claim_next,
    enqueue_task,
    fail_task,
    find_task,
    finish_task,
    requeue_task,
)
from tb.worker import maybe_autostart


ROOT = Path(__file__).resolve().parents[1]


class HandoffTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.environment = mock.patch.dict(
            os.environ,
            {"TB_DATA_DIR": str(self.data_dir), "HOME": str(self.home)},
            clear=False,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def enqueue(self, *, manual: bool = True, accept: dict | None = None, title: str = "handoff") -> dict:
        meta: dict = {"workspace": str(self.workspace)}
        if manual:
            meta["manual"] = True
        if accept is not None:
            meta["accept"] = accept
        return enqueue_task("mid", title, "do the task", self.data_dir, meta=meta)

    def command_accept(self, code: str) -> dict:
        return {
            "type": "command",
            "argv": [sys.executable, "-c", code],
            "timeout_seconds": 2,
        }

    def test_available_is_a_read_only_pending_snapshot(self) -> None:
        task = self.enqueue()
        before = find_task(task["id"], self.data_dir)
        assert before is not None
        original_text = Path(before["_path"]).read_text(encoding="utf-8")

        listed = available_tasks("mid", self.data_dir)

        self.assertEqual([item["id"] for item in listed], [task["id"]])
        self.assertEqual(listed[0]["status"], "pending")
        self.assertIsNone(listed[0]["attempt_id"])
        self.assertEqual(listed[0]["accept"], {"type": "text"})
        self.assertNotIn("_path", listed[0])
        after = find_task(task["id"], self.data_dir)
        assert after is not None
        self.assertEqual(after["status"], "pending")
        self.assertEqual(Path(after["_path"]).read_text(encoding="utf-8"), original_text)

    def test_two_external_claims_have_exactly_one_winner(self) -> None:
        task = self.enqueue()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(
                    lambda agent: claim_task("mid", agent, self.data_dir),
                    ("agent-one", "agent-two"),
                )
            )
        winners = [item for item in results if item is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(sum(item is None for item in results), 1)
        stored = find_task(task["id"], self.data_dir)
        assert stored is not None
        self.assertEqual(stored["status"], "running")
        self.assertEqual(stored["attempt_id"], winners[0]["attempt_id"])
        self.assertIn(stored["worker"], {"agent-one", "agent-two"})

    def test_external_claim_and_worker_share_the_atomic_transition(self) -> None:
        task = self.enqueue(manual=False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            external = pool.submit(claim_task, "mid", "external-agent", self.data_dir)
            worker = pool.submit(claim_next, "mid", "worker-one", self.data_dir)
            results = [external.result(), worker.result()]
        self.assertEqual(sum(item is not None for item in results), 1)
        self.assertEqual(find_task(task["id"], self.data_dir)["status"], "running")
        self.assertEqual(available_tasks("mid", self.data_dir), [])

    def test_worker_skips_manual_and_still_claims_ordinary_tasks(self) -> None:
        manual = self.enqueue(title="external only")
        with mock.patch("tb.worker.start_worker") as start:
            self.assertIsNone(maybe_autostart("mid", self.data_dir))
            start.assert_not_called()
        self.assertIsNone(claim_next("mid", "worker-one", self.data_dir))
        self.assertEqual(find_task(manual["id"], self.data_dir)["status"], "pending")

        ordinary = self.enqueue(manual=False, title="automatic")
        claimed = claim_next("mid", "worker-one", self.data_dir)
        assert claimed is not None
        self.assertEqual(claimed["id"], ordinary["id"])
        self.assertEqual(find_task(manual["id"], self.data_dir)["status"], "pending")

    def test_standalone_command_acceptance_success_uses_workspace(self) -> None:
        accept = self.command_accept(
            "from pathlib import Path; import sys; "
            "assert sys.stdin.read() == 'done'; "
            "Path('accepted.txt').write_text('yes', encoding='utf-8')"
        )
        task = self.enqueue(accept=accept)
        claimed = claim_task("mid", "external-agent", self.data_dir)
        assert claimed is not None
        self.assertEqual(claimed["accept"], accept)
        artifact = "branch:agent/fix; patch description is free text"

        settled = submit_task(
            task["id"],
            claimed["attempt_id"],
            artifact,
            "done",
            self.data_dir,
        )

        self.assertEqual(settled["status"], "done")
        self.assertEqual((self.workspace / "accepted.txt").read_text(encoding="utf-8"), "yes")
        stored = find_task(task["id"], self.data_dir)
        assert stored is not None
        self.assertEqual(stored["artifact"], artifact)
        self.assertEqual(stored["result"], "done")
        self.assertEqual(stored["acceptance"]["status"], "done")
        self.assertEqual(stored["execution"]["executor"], "external")

    def test_standalone_command_rejection_preserves_artifact_and_error(self) -> None:
        task = self.enqueue(
            accept=self.command_accept(
                "import sys; sys.stderr.write('bad artifact'); raise SystemExit(7)"
            )
        )
        claimed = claim_task("mid", "external-agent", self.data_dir)
        assert claimed is not None

        settled = submit_task(
            task["id"],
            claimed["attempt_id"],
            "patch.diff",
            "candidate",
            self.data_dir,
        )

        self.assertEqual(settled["status"], "failed")
        self.assertEqual(settled["artifact"], "patch.diff")
        self.assertEqual(settled["result"], "candidate")
        self.assertIn("退出码 7", settled["error"])
        self.assertIn("bad artifact", settled["error"])
        self.assertEqual(settled["acceptance"]["status"], "rejected")

    def test_stale_and_canceled_attempts_cannot_submit(self) -> None:
        task = self.enqueue()
        claimed = claim_task("mid", "external-agent", self.data_dir)
        assert claimed is not None
        with self.assertRaises(TaskStateConflict):
            submit_task(task["id"], "stale-attempt", "old.patch", "old", self.data_dir)
        self.assertEqual(find_task(task["id"], self.data_dir)["status"], "running")

        cancel_task(task["id"], self.data_dir)
        with self.assertRaises(TaskStateConflict):
            submit_task(
                task["id"],
                claimed["attempt_id"],
                "late.patch",
                "late",
                self.data_dir,
            )
        canceled = find_task(task["id"], self.data_dir)
        assert canceled is not None
        self.assertEqual(canceled["status"], "canceled")
        self.assertNotIn("artifact", canceled)

    def test_cancel_during_acceptance_fences_late_settlement(self) -> None:
        task = self.enqueue()
        claimed = claim_task("mid", "external-agent", self.data_dir)
        assert claimed is not None

        def cancel_during_accept(*_args, **_kwargs) -> None:
            cancel_task(task["id"], self.data_dir)
            return None

        with mock.patch("tb.handoff.check_accept", side_effect=cancel_during_accept):
            with self.assertRaises(TaskStateConflict):
                submit_task(
                    task["id"],
                    claimed["attempt_id"],
                    "late.patch",
                    "late",
                    self.data_dir,
                )
        canceled = find_task(task["id"], self.data_dir)
        assert canceled is not None
        self.assertEqual(canceled["status"], "canceled")
        self.assertEqual(canceled["artifact"], "late.patch")

    def test_external_fail_is_fenced_and_leaves_no_running_task(self) -> None:
        task = self.enqueue()
        claimed = claim_task("mid", "external-agent", self.data_dir)
        assert claimed is not None
        with self.assertRaises(TaskStateConflict):
            fail_submission(task["id"], "stale-attempt", "old failure", self.data_dir)

        failed = fail_submission(task["id"], claimed["attempt_id"], "executor crashed", self.data_dir)

        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["error"], "executor crashed")
        with self.assertRaises(TaskStateConflict):
            submit_task(task["id"], claimed["attempt_id"], "late.patch", "late", self.data_dir)

    def test_prompt_over_budget_is_rejected_before_creating_a_task(self) -> None:
        with self.assertRaisesRegex(ValueError, "请先拆成多个单一产物的小任务"):
            enqueue_task("mid", "oversized", "x" * 4001, self.data_dir)
        self.assertEqual(available_tasks("mid", self.data_dir), [])

    def test_pipeline_step_prompt_over_budget_is_rejected(self) -> None:
        document = {
            "title": "oversized pipeline",
            "workspace": str(self.workspace),
            "steps": [{"id": "too-big", "title": "too big", "prompt": "x" * 4001}],
        }
        with self.assertRaisesRegex(ValueError, "too-big prompt 超过 4000 字符"):
            submit_pipeline(document, self.data_dir)
        self.assertEqual(available_tasks("mid", self.data_dir), [])

    def test_pipeline_acceptance_releases_downstream_with_artifact(self) -> None:
        document = {
            "title": "external pipeline",
            "workspace": str(self.workspace),
            "steps": [
                {
                    "id": "fix",
                    "title": "fix",
                    "prompt": "fix it",
                    "accept": self.command_accept("import sys; assert sys.stdin.read() == 'ok'"),
                },
                {"id": "verify", "title": "verify", "prompt": "verify it", "needs": ["fix"]},
            ],
        }
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            pipeline = submit_pipeline(document, self.data_dir)
            claimed = claim_task("mid", "external-agent", self.data_dir)
            assert claimed is not None
            settled = submit_task(
                claimed["id"],
                claimed["attempt_id"],
                "git:agent/fix",
                "ok",
                self.data_dir,
            )
        self.assertEqual(settled["status"], "done")

        saved = load_pipeline(pipeline["id"], self.data_dir)
        steps = {step["id"]: step for step in saved["steps"]}
        self.assertEqual(steps["fix"]["status"], "done")
        self.assertEqual(steps["fix"]["artifact"], "git:agent/fix")
        self.assertEqual(steps["verify"]["status"], "queued")
        downstream = find_task(steps["verify"]["task_id"], self.data_dir)
        assert downstream is not None
        self.assertEqual(downstream["status"], "pending")
        self.assertIn("git:agent/fix", downstream["prompt"])
        self.assertEqual(downstream["accept"], {"type": "text"})

    def test_pipeline_requires_an_explicit_workspace(self) -> None:
        with self.assertRaisesRegex(ValueError, "流水线需要 workspace"):
            submit_pipeline({
                "title": "no workspace",
                "steps": [{"id": "only", "title": "only", "prompt": "do it"}],
            }, self.data_dir)
        self.assertEqual(available_tasks("mid", self.data_dir), [])

    def test_declared_deliverable_blocks_the_step_until_the_file_exists(self) -> None:
        document = {
            "title": "deliverables",
            "workspace": str(self.workspace),
            "steps": [
                {"id": "write", "title": "write", "prompt": "write it", "deliverables": ["notes/out.md"]},
                {"id": "after", "title": "after", "prompt": "next", "needs": ["write"]},
            ],
        }
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            pipeline = submit_pipeline(document, self.data_dir)
            claimed = claim_task("mid", "external-agent", self.data_dir)
            assert claimed is not None
            self.assertIn("notes/out.md", claimed["prompt"])
            self.assertIn("交付物", claimed["prompt"])
            submit_task(claimed["id"], claimed["attempt_id"], "written", "done", self.data_dir)

        saved = load_pipeline(pipeline["id"], self.data_dir)
        steps = {step["id"]: step for step in saved["steps"]}
        self.assertEqual(steps["write"]["status"], "rejected")
        self.assertIn("缺少交付物: notes/out.md", steps["write"]["error"])
        self.assertEqual(steps["after"]["status"], "waiting")
        self.assertIsNone(steps["after"]["task_id"])

    def test_verified_deliverables_are_recorded_and_passed_downstream(self) -> None:
        notes = self.workspace / "notes"
        notes.mkdir(parents=True, exist_ok=True)
        (notes / "out.md").write_text("ok", encoding="utf-8")
        (notes / "log.txt").write_text("log", encoding="utf-8")
        document = {
            "title": "verified deliverables",
            "workspace": str(self.workspace),
            "steps": [
                {"id": "write", "title": "write", "prompt": "write it",
                 "deliverables": ["notes/out.md", "notes/*.txt"]},
                {"id": "after", "title": "after", "prompt": "next", "needs": ["write"]},
            ],
        }
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            pipeline = submit_pipeline(document, self.data_dir)
            claimed = claim_task("mid", "external-agent", self.data_dir)
            assert claimed is not None
            submit_task(claimed["id"], claimed["attempt_id"], "written", "done", self.data_dir)

        saved = load_pipeline(pipeline["id"], self.data_dir)
        steps = {step["id"]: step for step in saved["steps"]}
        self.assertEqual(steps["write"]["status"], "done")
        listed = {item["path"]: item["size"] for item in steps["write"]["files"]}
        self.assertEqual(listed, {"notes/out.md": 2, "notes/log.txt": 3})
        downstream = find_task(steps["after"]["task_id"], self.data_dir)
        assert downstream is not None
        self.assertIn("交付文件：notes/out.md（2 字节）、notes/log.txt（3 字节）", downstream["prompt"])

    def test_deliverable_paths_outside_the_workspace_are_rejected(self) -> None:
        for bad in ("../escape.py", "/tmp/escape.py"):
            with self.assertRaisesRegex(ValueError, "工作目录内的相对路径"):
                submit_pipeline({
                    "title": "bad deliverable",
                    "workspace": str(self.workspace),
                    "steps": [{"id": "only", "title": "only", "prompt": "do it", "deliverables": [bad]}],
                }, self.data_dir)

    def test_pipeline_long_artifact_is_saved_and_passed_by_path(self) -> None:
        document = {
            "title": "bounded artifact handoff",
            "workspace": str(self.workspace),
            "steps": [
                {
                    "id": "produce",
                    "title": "produce",
                    "prompt": "produce a report",
                    "accept": self.command_accept("import sys; assert sys.stdin.read() == 'ok'"),
                },
                {"id": "consume", "title": "consume", "prompt": "inspect the report", "needs": ["produce"]},
            ],
        }
        full_artifact = "large-report\n" * 500
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            pipeline = submit_pipeline(document, self.data_dir)
            claimed = claim_task("mid", "external-agent", self.data_dir)
            assert claimed is not None
            settled = submit_task(
                claimed["id"],
                claimed["attempt_id"],
                full_artifact,
                "ok",
                self.data_dir,
            )
        self.assertEqual(settled["status"], "done")

        saved = load_pipeline(pipeline["id"], self.data_dir)
        steps = {step["id"]: step for step in saved["steps"]}
        reference = steps["produce"]["artifact"]
        self.assertNotEqual(reference, full_artifact)
        artifact_path = Path(reference.split("（", 1)[0])
        self.assertEqual(artifact_path.read_text(encoding="utf-8"), full_artifact)
        downstream = find_task(steps["consume"]["task_id"], self.data_dir)
        assert downstream is not None
        self.assertIn(str(artifact_path), downstream["prompt"])
        self.assertNotIn(full_artifact, downstream["prompt"])
        self.assertLess(len(downstream["prompt"]), 1500)

    def test_pipeline_rejection_does_not_release_downstream(self) -> None:
        document = {
            "title": "rejected pipeline",
            "workspace": str(self.workspace),
            "steps": [
                {
                    "id": "fix",
                    "title": "fix",
                    "prompt": "fix it",
                    "accept": self.command_accept("raise SystemExit(1)"),
                },
                {"id": "later", "title": "later", "prompt": "wait", "needs": ["fix"]},
            ],
        }
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            pipeline = submit_pipeline(document, self.data_dir)
            claimed = claim_task("mid", "external-agent", self.data_dir)
            assert claimed is not None
            settled = submit_task(
                claimed["id"],
                claimed["attempt_id"],
                "rejected.patch",
                "candidate",
                self.data_dir,
            )
        self.assertEqual(settled["status"], "failed")

        saved = load_pipeline(pipeline["id"], self.data_dir)
        steps = {step["id"]: step for step in saved["steps"]}
        self.assertEqual(saved["status"], "blocked")
        self.assertEqual(steps["fix"]["status"], "rejected")
        self.assertEqual(steps["fix"]["artifact"], "rejected.patch")
        self.assertEqual(steps["later"]["status"], "waiting")
        self.assertIsNone(steps["later"]["task_id"])

    def test_cli_temporary_directory_end_to_end(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        env["TB_DATA_DIR"] = str(self.data_dir)
        env["HOME"] = str(self.home)

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-m", "tb", *args],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
                timeout=10,
            )

        accept_argv = [
            sys.executable,
            "-c",
            (
                "from pathlib import Path; import sys; "
                "assert Path('artifact.txt').read_text(encoding='utf-8') == 'artifact'; "
                "assert sys.stdin.read() == 'result from file'"
            ),
        ]
        enqueued = run(
            "enqueue",
            "--tier",
            "mid",
            "--title",
            "CLI handoff",
            "--prompt",
            "create artifact.txt",
            "--workspace",
            str(self.workspace),
            "--manual",
            "--accept-command",
            shlex.join(accept_argv),
        )
        self.assertEqual(enqueued.returncode, 0, enqueued.stderr)

        available = run("available", "--tier", "mid", "--json")
        self.assertEqual(available.returncode, 0, available.stderr)
        tasks = json.loads(available.stdout)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "pending")
        self.assertIsNone(tasks[0]["attempt_id"])
        self.assertEqual(tasks[0]["accept"]["argv"], accept_argv)

        claimed_process = run("claim", "--tier", "mid", "--agent", "cli-agent", "--json")
        self.assertEqual(claimed_process.returncode, 0, claimed_process.stderr)
        claimed = json.loads(claimed_process.stdout)
        self.assertEqual(claimed["id"], tasks[0]["id"])
        self.assertEqual(claimed["prompt"], "create artifact.txt")
        self.assertEqual(claimed["workspace"], str(self.workspace))
        self.assertTrue(claimed["attempt_id"])

        artifact = self.workspace / "artifact.txt"
        artifact.write_text("artifact", encoding="utf-8")
        result_file = self.root / "result.txt"
        result_file.write_text("result from file", encoding="utf-8")
        submitted = run(
            "submit",
            claimed["id"],
            "--attempt",
            claimed["attempt_id"],
            "--artifact",
            str(artifact),
            "--result-file",
            str(result_file),
        )
        self.assertEqual(submitted.returncode, 0, submitted.stderr)
        stored = find_task(claimed["id"], self.data_dir)
        assert stored is not None
        self.assertEqual(stored["status"], "done")
        self.assertEqual(stored["artifact"], str(artifact))
        self.assertEqual(stored["result"], "result from file")

        empty = run("claim", "--tier", "mid", "--agent", "other-agent", "--json")
        self.assertEqual(empty.returncode, 1)
        self.assertIsNone(json.loads(empty.stdout))

        second = run(
            "enqueue",
            "--tier",
            "low",
            "--title",
            "explicit failure",
            "--prompt",
            "fail cleanly",
            "--workspace",
            str(self.workspace),
            "--manual",
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        low_available = json.loads(run("available", "--tier", "low", "--json").stdout)
        low_claim = run("claim", "--tier", "low", "--agent", "cli-agent", "--json")
        low_task = json.loads(low_claim.stdout)
        self.assertEqual(low_task["id"], low_available[0]["id"])
        failed = run(
            "fail",
            low_task["id"],
            "--attempt",
            low_task["attempt_id"],
            "--error",
            "cannot complete",
        )
        self.assertEqual(failed.returncode, 0, failed.stderr)
        self.assertEqual(find_task(low_task["id"], self.data_dir)["status"], "failed")
        self.assertFalse((self.home / ".tb").exists())


class PipelineDeleteTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.environment = mock.patch.dict(
            os.environ,
            {"TB_DATA_DIR": str(self.data_dir), "HOME": str(self.home)},
            clear=False,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        config = json.loads(json.dumps(DEFAULT_CONFIG))
        config["auto_start_workers"] = False
        config["idle_timeout_seconds"] = 0.01
        config["poll_interval_seconds"] = 0.01
        save_config(config, self.data_dir / "config.yaml")

    def submit(self, title: str = "delete pipeline", count: int = 1) -> dict:
        return submit_pipeline({
            "title": title,
            "workspace": str(self.workspace),
            "steps": [
                {"id": f"step-{index}", "title": f"Step {index}", "queue": "mid", "prompt": "do it"}
                for index in range(count)
            ],
        }, self.data_dir)

    def test_delete_removes_all_task_states_plan_and_legacy_references(self) -> None:
        pipeline = self.submit(count=5)
        pipeline_task_ids = {step["task_id"] for step in pipeline["steps"]}

        running = claim_next("mid", "worker", self.data_dir)
        done = claim_next("mid", "worker", self.data_dir)
        failed = claim_next("mid", "worker", self.data_dir)
        canceled = claim_next("mid", "worker", self.data_dir)
        assert all((running, done, failed, canceled))
        finish_task(done["id"], "ok", self.data_dir, attempt_id=done["attempt_id"])
        fail_task(failed["id"], "failed", self.data_dir, attempt_id=failed["attempt_id"])
        cancel_task(canceled["id"], self.data_dir)
        remaining = pipeline_task_ids - {running["id"], done["id"], failed["id"], canceled["id"]}
        self.assertEqual(len(remaining), 1)

        legacy = enqueue_task(
            "low", "old unlisted step", "old task", self.data_dir,
            meta={"pipeline_id": pipeline["id"], "workspace": str(self.workspace)},
        )
        plan = enqueue_task(
            "high", "planning record", "plan", self.data_dir,
            meta={"plan": {"status": "dispatched", "pipeline_id": pipeline["id"]}, "workspace": str(self.workspace)},
        )
        unrelated = enqueue_task(
            "low", "unrelated", "keep this", self.data_dir,
            meta={"workspace": str(self.workspace)},
        )

        with mock.patch("tb.dsh.cancel_execution") as cancel_execution:
            deleted = delete_pipeline(pipeline["id"], self.data_dir)

        self.assertEqual(deleted, {"id": pipeline["id"], "deleted_tasks": 7})
        cancel_execution.assert_called_once_with(running["id"], self.data_dir)
        for task_id in [*pipeline_task_ids, legacy["id"], plan["id"]]:
            self.assertIsNone(find_task(task_id, self.data_dir), task_id)
        self.assertEqual(find_task(unrelated["id"], self.data_dir)["status"], "pending")
        with self.assertRaises(FileNotFoundError):
            load_pipeline(pipeline["id"], self.data_dir)
        with self.assertRaises(FileNotFoundError):
            delete_pipeline(pipeline["id"], self.data_dir)

    def test_worker_ignores_late_result_after_pipeline_delete(self) -> None:
        from tb.dsh import ExecutionResult
        from tb.worker import run_worker_loop

        pipeline = self.submit()

        def delete_while_executing(_task, _config, _data_dir):
            delete_pipeline(pipeline["id"], self.data_dir)
            return ExecutionResult(text="late result", executor="stub")

        with mock.patch("tb.worker.execute_task", side_effect=delete_while_executing), mock.patch(
            "tb.worker.signal.signal"
        ):
            result = run_worker_loop(self.data_dir)

        self.assertEqual(result, 0)
        task_id = pipeline["steps"][0]["task_id"]
        self.assertIsNone(find_task(task_id, self.data_dir))
        log = (self.data_dir / "logs" / "worker.log").read_text(encoding="utf-8")
        self.assertIn(f"ignored result for deleted task {task_id}", log)

    def test_worker_runs_tasks_concurrently_up_to_worker_concurrency(self) -> None:
        import threading
        import time
        from tb.dsh import ExecutionResult
        from tb.worker import run_worker_loop

        config = json.loads(json.dumps(DEFAULT_CONFIG))
        config["auto_start_workers"] = False
        config["idle_timeout_seconds"] = 0.05
        config["poll_interval_seconds"] = 0.01
        config["worker_concurrency"] = 3
        save_config(config, self.data_dir / "config.yaml")

        task_ids = [
            enqueue_task("mid", f"Concurrent {idx}", "do work", self.data_dir)["id"]
            for idx in range(5)
        ]

        lock = threading.Lock()
        in_flight = 0
        max_in_flight = 0
        barrier = threading.Barrier(3, timeout=3.0)
        barrier_used = False

        def slow_execute(_task, _config, _data_dir):
            nonlocal in_flight, max_in_flight, barrier_used
            with lock:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                should_wait = not barrier_used
            if should_wait:
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass
                with lock:
                    barrier_used = True
            else:
                time.sleep(0.02)
            with lock:
                in_flight -= 1
            return ExecutionResult(text="ok", executor="stub")

        with mock.patch("tb.worker.execute_task", side_effect=slow_execute), mock.patch(
            "tb.worker.signal.signal"
        ):
            result = run_worker_loop(self.data_dir)

        self.assertEqual(result, 0)
        self.assertEqual(max_in_flight, 3)
        for task_id in task_ids:
            stored = find_task(task_id, self.data_dir)
            assert stored is not None
            self.assertEqual(stored["status"], "done")
        state = json.loads((self.data_dir / "workers" / "worker.state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["concurrency"], 3)
        self.assertEqual(state["current_tasks"], [])


class RetryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        config = json.loads(json.dumps(DEFAULT_CONFIG))
        config["auto_start_workers"] = False
        save_config(config, self.data_dir / "config.yaml")

    def test_retry_switches_model_and_pipeline_skips_done_steps(self) -> None:
        pipeline = submit_pipeline({
            "title": "retry",
            "workspace": str(self.workspace),
            "steps": [
                {"id": "keep", "title": "Keep", "queue": "low", "prompt": "done already"},
                {"id": "again", "title": "Again", "queue": "high", "prompt": "failed once", "needs": ["keep"]},
            ],
        }, self.data_dir)
        keep_id = pipeline["steps"][0]["task_id"]
        claimed = claim_next("low", "worker", self.data_dir)
        assert claimed is not None
        from tb.store import finish_task
        from tb.pipeline import on_task_settled

        finish_task(claimed["id"], "ok", self.data_dir, attempt_id=claimed["attempt_id"])
        on_task_settled(claimed["id"], self.data_dir)
        pipeline = load_pipeline(pipeline["id"], self.data_dir)
        again_id = pipeline["steps"][1]["task_id"]
        again = claim_next("high", "worker", self.data_dir)
        assert again is not None
        fail_task(again["id"], "usage limit", self.data_dir, attempt_id=again["attempt_id"])
        on_task_settled(again["id"], self.data_dir)

        switched = requeue_task(again_id, self.data_dir, tier="mid")
        self.assertEqual(switched["status"], "pending")
        self.assertEqual(switched["tier"], "mid")
        self.assertIsNone(switched["error"])
        self.assertEqual(find_task(keep_id, self.data_dir)["status"], "done")

        failed_again = claim_next("mid", "worker", self.data_dir)
        assert failed_again is not None
        fail_task(failed_again["id"], "still limited", self.data_dir, attempt_id=failed_again["attempt_id"])
        on_task_settled(failed_again["id"], self.data_dir)
        rerun = retry_pipeline(pipeline["id"], self.data_dir, tier="low")
        statuses = {step["id"]: step["status"] for step in rerun["steps"]}
        self.assertEqual(statuses["keep"], "done")
        self.assertEqual(statuses["again"], "queued")
        self.assertEqual(rerun["steps"][1]["tier"], "low")
        self.assertEqual(rerun["steps"][1]["task_id"], again_id)
        self.assertEqual(find_task(again_id, self.data_dir)["status"], "pending")
        running = claim_next("low", "worker", self.data_dir)
        assert running is not None
        with self.assertRaises(ValueError):
            requeue_task(running["id"], self.data_dir)


if __name__ == "__main__":
    unittest.main()
