"""Unit and end-to-end coverage for the supplement channel.

The cases in this file intentionally cross module boundaries:

* storage: round-trip, malformed lines, and concurrent append;
* CLI: ``supplement add`` / ``list`` / ``answer`` against a real process;
* executor: a native ``input_request`` parks the task and a CLI answer
  resumes it with a fresh attempt;
* consumption: a step-scoped note reaches only its step and a retry does not
  inject it twice;
* revision: every write still directly covers all prior steps and later
  reads still wait for the write;
* end-to-end: missing plan information -> executor question -> user answer ->
  incremental revision -> all remaining steps finish.

Run with: ``PYTHONPATH=. python3 -m unittest tests.test_supplement_channel -v``
"""

from __future__ import annotations

import json
import multiprocessing
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from tb import pipeline, store, supplements, worker
from tb.config import DEFAULT_CONFIG, save_config
from tb.dsh import execute_dsh
from tb.plan_revision import revise_pipeline
from tb.task_policy import build_execution_prompt

ROOT = Path(__file__).resolve().parents[1]
PLAN_ID = "tb-20261209-120000-cafe01"


def _append_many(plan_dir: str, prefix: str, count: int) -> None:
    for index in range(count):
        supplements.append(
            plan_dir,
            "plan-concurrent",
            kind="note",
            content=f"{prefix}-{index}",
            id=f"{prefix}-{index}",
            created_at="2026-12-09T04:00:00+00:00",
        )


def _step(step_id, needs=None, mode="read", title=None, prompt=None, accept=None, **extra):
    base_prompt = (
        "只读任务；不要修改文件或外部状态。" if mode == "read"
        else "仅在获准的工作目录和下述范围内操作。"
    )
    return {
        "id": step_id,
        "title": title or step_id,
        "prompt": prompt or f"{base_prompt}{step_id}",
        "queue": "mid",
        "needs": needs or [],
        "mode": mode,
        "accept": accept or {"type": "text"},
        **extra,
    }


class ChannelTestCase(unittest.TestCase):
    """Shared temporary data directory and real CLI runner."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-channel-tests-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        config = deepcopy(DEFAULT_CONFIG)
        config["auto_start_workers"] = False
        save_config(config, self.data / "config.yaml")

    def environment(self) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(self.home)
        env["TB_DATA_DIR"] = str(self.data)
        env["PYTHONPATH"] = str(ROOT)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    def cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "tb", *args],
            cwd=self.root,
            env=self.environment(),
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )

    def submit(self, steps, **header):
        document = {
            "title": "supplement channel test",
            "workspace": str(self.workspace),
            "steps": steps,
            **header,
        }
        self.plan = pipeline.submit_pipeline(document, self.data)["id"]
        return self.plan

    def claim(self):
        return store.claim_next(None, "channel-test-worker", self.data)

    def finish(self, task, result):
        state = worker._finish_execution(task, result, self.data)
        pipeline.on_task_settled(task["id"], self.data)
        return state

    def records(self):
        return supplements.list(self.data / "supplements" / self.plan, plan_id=self.plan)

    def channel_dir(self):
        return self.data / "supplements" / self.plan

    def fake_executor(self, body: str) -> dict[str, str]:
        path = self.root / "fake_executor.py"
        path.write_text(body, encoding="utf-8")
        return {"dsh_command": f"{shlex.quote(sys.executable)} {shlex.quote(str(path))}"}


class SupplementStorageTests(ChannelTestCase):
    def test_round_trip_snapshots_and_malformed_lines(self) -> None:
        plan_dir = self.root / "channels" / "plan-storage"
        note = supplements.append(
            plan_dir,
            "plan-storage",
            kind="note",
            content="验收以 README 为准",
            id="note-1",
            status="answered",
            created_at="2026-12-09T04:00:00+00:00",
        )
        question = supplements.append(
            plan_dir,
            "plan-storage",
            step_id="step-a",
            kind="question",
            content="需要哪个 Python 版本？",
            id="q-1",
            created_at="2026-12-09T04:01:00+00:00",
        )
        self.assertEqual(
            set(note),
            {"id", "plan_id", "step_id", "kind", "content", "status", "created_at", "consumed_at"},
        )
        self.assertEqual(note["kind"], "note")
        self.assertEqual(question["step_id"], "step-a")
        self.assertIsNone(question["consumed_at"])

        path = supplements.supplement_path(plan_dir)
        with path.open("a", encoding="utf-8") as handle:
            handle.write("this is not json\n")
            handle.write('{"id":"truncated"\n')
            handle.write('["a list, not a record"]\n')
            handle.write(
                '{"id":"bad-kind","plan_id":"p","step_id":null,"kind":[],'
                '"content":"x","status":"open","created_at":"2026-12-09T04:00:00+00:00",'
                '"consumed_at":null}\n'
            )
            handle.write('{"id":"missing-fields"}\n')
            handle.write(
                '{"id":"bad-terminal","plan_id":"p","step_id":null,"kind":"note",'
                '"content":"x","status":"consumed","created_at":"2026-12-09T04:00:00+00:00",'
                '"consumed_at":null}\n'
            )
            handle.write("\n")
            # Leave a partial final line without a newline: the writer must isolate
            # it before appending the next complete record.
            handle.write('{"id":"partial"')

        later = supplements.append(
            plan_dir,
            "plan-storage",
            kind="note",
            content="后面追加的记录仍可读",
            id="note-2",
            status="answered",
            created_at="2026-12-09T04:02:00+00:00",
        )
        records = supplements.list(plan_dir, plan_id="plan-storage")
        self.assertEqual([item["id"] for item in records], ["note-1", "q-1", "note-2"])
        self.assertEqual(later["status"], "answered")
        raw = supplements.list(plan_dir, deduplicated=False)
        self.assertEqual([item["id"] for item in raw], ["note-1", "q-1", "note-2"])

        consumed = supplements.mark_consumed(
            plan_dir, "note-1", plan_id="plan-storage",
            consumed_at="2026-12-09T04:03:00+00:00",
        )
        self.assertEqual(consumed["status"], "consumed")
        self.assertEqual(consumed["consumed_at"], "2026-12-09T04:03:00+00:00")
        # Status changes are append-only snapshots; public reads collapse them.
        snapshots = [item for item in supplements.list(plan_dir, deduplicated=False)
                     if item["id"] == "note-1"]
        self.assertEqual(len(snapshots), 2)
        self.assertEqual(supplements.dedupe(plan_dir)[0]["status"], "consumed")
        self.assertEqual(supplements.list(plan_dir, status="consumed")[0]["id"], "note-1")

    def test_concurrent_appends_are_not_lost_or_interleaved(self) -> None:
        plan_dir = self.root / "channels" / "plan-concurrent"
        context = multiprocessing.get_context("fork")
        processes = [
            context.Process(target=_append_many, args=(str(plan_dir), f"worker-{index}", 15))
            for index in range(4)
        ]
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=30)
            self.assertEqual(process.exitcode, 0)

        records = supplements.list(plan_dir, plan_id="plan-concurrent")
        self.assertEqual(len(records), 60)
        self.assertEqual(len({record["id"] for record in records}), 60)
        path = supplements.supplement_path(plan_dir)
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 60)
        for line in lines:
            json.loads(line)


class SupplementCliTests(ChannelTestCase):
    def test_add_list_and_answer_share_one_jsonl(self) -> None:
        plan_dir = self.data / "supplements" / PLAN_ID
        supplements.append(
            plan_dir,
            PLAN_ID,
            step_id="step-readme",
            kind="question",
            content="需要支持哪个 Python 版本？",
            id="q-1",
            created_at="2026-12-09T04:00:00+00:00",
        )

        added = self.cli("supplement", "add", PLAN_ID, "验收以 README 为准")
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertIn("added supplement note", added.stdout)
        self.assertIn("supplement.jsonl", added.stdout)

        listed = self.cli("supplement", "list", PLAN_ID, "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        first = json.loads(listed.stdout)
        self.assertEqual({row["id"] for row in first}, {"q-1", next(
            row["id"] for row in first if row["kind"] == "note"
        )})
        note = next(row for row in first if row["kind"] == "note")
        self.assertEqual(note["status"], "answered")
        self.assertIsNone(note["step_id"])

        answered = self.cli("supplement", "answer", PLAN_ID, "q-1", "Python 3.9 及以上")
        self.assertEqual(answered.returncode, 0, answered.stderr)
        self.assertIn("answer-q-1", answered.stdout)
        self.assertIn("question status: answered", answered.stdout)

        current = json.loads(self.cli("supplement", "list", PLAN_ID, "--json").stdout)
        by_id = {row["id"]: row for row in current}
        self.assertEqual(by_id["q-1"]["status"], "answered")
        self.assertEqual(by_id["answer-q-1"]["kind"], "answer")
        self.assertEqual(by_id["answer-q-1"]["step_id"], "step-readme")
        self.assertEqual(by_id["answer-q-1"]["content"], "Python 3.9 及以上")

        # The deterministic answer id makes an identical retry a no-op.
        again = self.cli("supplement", "answer", PLAN_ID, "q-1", "Python 3.9 及以上")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(len(by_id), len(current))
        conflict = self.cli("supplement", "answer", PLAN_ID, "q-1", "Python 3.11")
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("已有不同的回答", conflict.stderr)


class ExecutorQuestionLoopTests(ChannelTestCase):
    def test_question_parks_then_cli_answer_resumes_a_new_attempt(self) -> None:
        self.submit([{
            "id": "a",
            "title": "label",
            "prompt": "生成带标签的结果。",
            "queue": "mid",
            "needs": [],
            "input_enabled": True,
            "accept": {"type": "contains", "values": ["回答后继续"]},
        }])
        task = self.claim()
        self.assertEqual(task["step_id"], "a")
        config = self.fake_executor(
            "import json, sys\n"
            "prompt = sys.stdin.read()\n"
            "if 'Step question and answer data' in prompt:\n"
            "    print(json.dumps({'type': 'final', 'text': '回答后继续：蓝色'},"
            " ensure_ascii=False))\n"
            "else:\n"
            "    print(json.dumps({'type': 'input_request', 'field': 'label',"
            " 'question': '要使用哪个标签？', 'reason': '产物需要标签',"
            " 'expected_answer': '一个标签'}, ensure_ascii=False))\n"
        )

        state = self.finish(task, execute_dsh(task, config, self.data))
        self.assertEqual(state, "needs_input")
        current = store.find_task(task["id"], self.data)
        wait = current["input_wait"]
        self.assertIsNone(current["worker"])
        self.assertIsNone(current["result"])
        self.assertEqual(pipeline.load_pipeline(self.plan, self.data)["status"], "waiting_input")
        self.assertIsNone(self.claim())

        listed = self.cli("supplement", "list", self.plan, "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout)[0]["id"], wait["id"])
        answered = self.cli("supplement", "answer", self.plan, wait["id"], "蓝色")
        self.assertEqual(answered.returncode, 0, answered.stderr)
        self.assertIn("step requeued", answered.stdout)

        resumed = self.claim()
        self.assertEqual(resumed["id"], task["id"])
        self.assertNotEqual(resumed["attempt_id"], task["attempt_id"])
        self.assertEqual(resumed["input_context"][0]["source"], "user")
        self.assertEqual(resumed["input_context"][0]["answer"], "蓝色")
        result = execute_dsh(resumed, config, self.data)
        self.assertEqual(self.finish(resumed, result), "done")
        self.assertEqual(result.text, "回答后继续：蓝色")
        self.assertEqual(pipeline.load_pipeline(self.plan, self.data)["status"], "done")
        self.assertEqual({row["status"] for row in self.records()}, {"consumed"})
        self.assertNotEqual(self.cli(
            "supplement", "answer", self.plan, wait["id"], "红色"
        ).returncode, 0)
        print("提问 → needs_input（worker 释放）→ CLI 回答 → 新 attempt → 回答后继续")


class StepBoundaryInjectionTests(ChannelTestCase):
    def test_step_scope_and_retry_inject_once(self) -> None:
        self.submit([
            _step("a", title="A", accept={"type": "contains", "values": ["A done"]}),
            _step("b", needs=["a"], title="B", accept={"type": "contains", "values": ["B done"]}),
            _step("c", needs=["b"], title="C", accept={"type": "contains", "values": ["C done"]}),
        ])
        supplements.append(
            self.channel_dir(), self.plan, kind="note", content="全局说明：输出使用蓝色",
            id="n-plan", status="answered", created_at="2026-12-09T04:00:00+00:00",
        )
        supplements.append(
            self.channel_dir(), self.plan, "b", "note", "只给 B 的说明",
            id="n-b", status="answered", created_at="2026-12-09T04:01:00+00:00",
        )

        first = self.claim()
        self.assertEqual(first["step_id"], "a")
        self.assertEqual([item["id"] for item in first["supplement_context"]], ["n-plan"])
        self.finish(first, self.fake_result("A done"))

        second = self.claim()
        self.assertEqual(second["step_id"], "b")
        ids = [item["id"] for item in second["supplement_context"]]
        self.assertEqual(ids.count("n-plan"), 1)
        self.assertEqual(ids.count("n-b"), 1)
        prompt = build_execution_prompt(second)
        self.assertEqual(prompt.count("全局说明：输出使用蓝色"), 1)
        self.assertEqual(prompt.count("只给 B 的说明"), 1)

        # A normal retry reuses the frozen snapshot and must not duplicate rows.
        store.fail_task(second["id"], "boom", self.data)
        store.requeue_task(second["id"], self.data)
        retry = self.claim()
        self.assertEqual(retry["id"], second["id"])
        self.assertEqual(retry["supplement_context"], second["supplement_context"])
        self.assertEqual(
            sum(row["status"] == "consumed"
                for row in supplements.list(self.channel_dir(), deduplicated=False)
                if row["id"] == "n-b"),
            1,
        )
        self.finish(retry, self.fake_result("B done"))

        third = self.claim()
        self.assertEqual(third["step_id"], "c")
        self.assertEqual([item["id"] for item in third["supplement_context"]], ["n-plan"])
        self.assertNotIn("只给 B 的说明", build_execution_prompt(third))
        self.finish(third, self.fake_result("C done"))
        self.assertEqual(pipeline.load_pipeline(self.plan, self.data)["status"], "done")
        self.assertEqual({row["status"] for row in self.records()}, {"consumed"})

    @staticmethod
    def fake_result(text):
        from tb.dsh import ExecutionResult

        return ExecutionResult(text, "test")


class RevisionWriteSerialTests(ChannelTestCase):
    def test_revision_keeps_writes_serial_after_inserting_a_read(self) -> None:
        self.submit([
            _step("r1", mode="read", accept={"type": "text"}),
            _step("r2", mode="read", accept={"type": "text"}),
            _step("w", needs=["r1"], mode="write", accept={"type": "command", "argv": [sys.executable, "-c", "pass"]}),
            _step("after", needs=["w"], mode="read", accept={"type": "text"}),
        ])
        candidate = {
            "reason": "在执行前增加一项只读检查",
            "base_revision": 0,
            "steps": [
                {"id": "r1"},
                {"id": "r2"},
                _step("r3", mode="read", title="R3",
                      accept={"type": "contains", "values": ["r3 done"]}),
                {"id": "w"},
                {"id": "after"},
            ],
        }
        result = revise_pipeline(self.plan, candidate, self.data, apply=True)
        self.assertTrue(result["applied"])
        plan = pipeline.load_pipeline(self.plan, self.data)
        by_id = {step["id"]: step for step in plan["steps"]}
        self.assertEqual([step["id"] for step in plan["steps"]], ["r1", "r2", "r3", "w", "after"])
        # The unchanged write is normalized to directly cover the inserted read.
        self.assertEqual(by_id["w"]["needs"], ["r1", "r2", "r3"])
        self.assertEqual(by_id["after"]["needs"], ["w"])
        self.assertEqual(plan["revision"], 1)

        # Only the three reads are claimable; the write is not released early.
        claimed = []
        for _ in range(3):
            task = self.claim()
            self.assertIn(task["step_id"], {"r1", "r2", "r3"})
            claimed.append(task["step_id"])
            self.finish(task, self.fake_result(f"{task['step_id']} done"))
        self.assertEqual(len(set(claimed)), 3)
        write_task = self.claim()
        self.assertEqual(write_task["step_id"], "w")
        self.finish(write_task, self.fake_result("w done"))
        after_task = self.claim()
        self.assertEqual(after_task["step_id"], "after")
        self.finish(after_task, self.fake_result("after done"))
        self.assertEqual(pipeline.load_pipeline(self.plan, self.data)["status"], "done")

    def test_revision_rejects_a_later_read_that_skips_the_write(self) -> None:
        self.submit([
            _step("r1"),
            _step("w", needs=["r1"], mode="write", accept={"type": "command", "argv": [sys.executable, "-c", "pass"]}),
            _step("after", needs=["w"]),
        ])
        with self.assertRaisesRegex(ValueError, "未依赖该 write"):
            revise_pipeline(
                self.plan,
                {"reason": "错误的并行化", "steps": [
                    {"id": "r1"}, {"id": "w"},
                    {"id": "after", "needs": [], "accept": {"type": "contains", "values": ["after done"]}},
                ]},
                self.data,
            )

    @staticmethod
    def fake_result(text):
        from tb.dsh import ExecutionResult

        return ExecutionResult(text, "test")


class EndToEndChannelTests(ChannelTestCase):
    def test_plan_question_answer_revision_and_complete_run(self) -> None:
        self.submit([
            _step(
                "scan", mode="read", title="scan",
                prompt="扫描工作区并确认文档组织方式。",
                accept={"type": "contains", "values": ["扫描完成"]},
                input_enabled=True,
            ),
            _step(
                "patch", needs=["scan"], mode="write", title="patch",
                prompt="仅在获准的工作目录和下述范围内操作。准备文档目录。",
                accept={"type": "command", "argv": [sys.executable, "-c", "pass"]},
            ),
            _step(
                "docs-mac", needs=["patch"], mode="write", title="docs-mac",
                prompt="仅在获准的工作目录和下述范围内操作。写 macOS 文档。",
                accept={"type": "command", "argv": [sys.executable, "-c", "pass"]},
            ),
            _step(
                "docs-linux", needs=["docs-mac"], mode="write", title="docs-linux",
                prompt="仅在获准的工作目录和下述范围内操作。写 Linux 文档。",
                accept={"type": "command", "argv": [sys.executable, "-c", "pass"]},
            ),
            _step(
                "verify", needs=["docs-linux"], mode="read", title="verify",
                prompt="验证文档。",
                accept={"type": "contains", "values": ["验证完成"]},
            ),
        ], supplement_summary={"text": "计划缺少文档组织方式，仍需确认。"})

        executor = self.fake_executor(
            "import json, sys\n"
            "prompt = sys.stdin.read()\n"
            "title = next((line[6:].strip() for line in prompt.splitlines()"
            " if line.startswith('Task: ')), '')\n"
            "if title == 'scan' and 'Step question and answer data' not in prompt:\n"
            "    print(json.dumps({'type': 'input_request', 'field': 'docs_layout',"
            " 'question': '文档按平台分开还是合并？', 'reason': '计划缺少文档组织方式',"
            " 'expected_answer': '合并或分平台'}, ensure_ascii=False))\n"
            "elif title == 'scan':\n"
            "    print(json.dumps({'type': 'final', 'text': '扫描完成：按回答合并文档'},"
            " ensure_ascii=False))\n"
            "elif title == 'patch':\n"
            "    print(json.dumps({'type': 'final', 'text': '补丁完成'}, ensure_ascii=False))\n"
            "elif title == 'docs':\n"
            "    print(json.dumps({'type': 'final', 'text': json.dumps("
            "{'summary': '文档完成'}, ensure_ascii=False)}, ensure_ascii=False))\n"
            "elif title == 'verify':\n"
            "    print(json.dumps({'type': 'final', 'text': '验证完成'}, ensure_ascii=False))\n"
            "else:\n"
            "    print(json.dumps({'type': 'final', 'text': '完成'}, ensure_ascii=False))\n"
        )

        scan = self.claim()
        self.assertEqual(scan["step_id"], "scan")
        self.assertEqual(self.finish(scan, execute_dsh(scan, executor, self.data)), "needs_input")
        report = pipeline.load_pipeline(self.plan, self.data)
        self.assertEqual(report["status"], "waiting_input")
        question_id = store.find_task(scan["id"], self.data)["input_wait"]["id"]
        self.assertIn(question_id, report["open_questions"])

        listed = self.cli("supplement", "list", self.plan, "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout)[0]["id"], question_id)
        answered = self.cli(
            "supplement", "answer", self.plan, question_id, "合并为一份跨平台文档"
        )
        self.assertEqual(answered.returncode, 0, answered.stderr)

        candidate = {
            "reason": "用户回答要求把两个平台文档合并为一份",
            "base_revision": 0,
            "merges": [{
                "from": ["docs-mac", "docs-linux"],
                "into": "docs",
                "reason": "用户要求跨平台合并",
            }],
            "steps": [
                {"id": "scan"},
                {"id": "patch"},
                _step("docs", needs=["scan", "patch"], mode="write", title="docs",
                      prompt="仅在获准的工作目录和下述范围内操作。写跨平台文档。",
                      accept={"type": "command", "argv": [sys.executable, "-c", "pass"]}),
                {"id": "verify", "needs": ["scan", "patch", "docs"]},
            ],
        }
        candidate_path = self.root / "candidate.json"
        candidate_path.write_text(json.dumps(candidate, ensure_ascii=False), encoding="utf-8")
        revised = self.cli(
            "plan", "revise", self.plan, "--candidate", str(candidate_path), "--apply", "--json"
        )
        self.assertEqual(revised.returncode, 0, revised.stderr)
        revision = json.loads(revised.stdout)
        self.assertTrue(revision["applied"])
        self.assertEqual(revision["revision"], 1)
        self.assertEqual([step["id"] for step in revision["plan"]["steps"]],
                         ["scan", "patch", "docs", "verify"])
        by_id = {step["id"]: step for step in revision["plan"]["steps"]}
        self.assertEqual(by_id["docs"]["needs"], ["scan", "patch"])
        self.assertEqual(by_id["verify"]["needs"], ["scan", "patch", "docs"])
        self.assertEqual(revision["diff"]["merges"][0]["into"], "docs")

        final_steps = ["scan", "patch", "docs", "verify"]
        for expected in final_steps:
            task = self.claim()
            self.assertIsNotNone(task, f"missing task for {expected}")
            self.assertEqual(task["step_id"], expected)
            result = execute_dsh(task, executor, self.data)
            self.assertEqual(self.finish(task, result), "done")
        final = pipeline.load_pipeline(self.plan, self.data)
        self.assertEqual(final["status"], "done")
        self.assertEqual([step["status"] for step in final["steps"]], ["done"] * 4)
        self.assertEqual(final["revision"], 1)
        self.assertEqual({row["status"] for row in self.records()}, {"consumed"})
        removed = {task.get("step_id") for task in store.iter_tasks(self.data)
                   if task.get("pipeline_id") == self.plan}
        self.assertNotIn("docs-mac", removed)
        self.assertNotIn("docs-linux", removed)
        print("端到端用例通过：计划缺信息 → 执行中提问 → 用户回答 → 增量修订 → 跑完")


if __name__ == "__main__":
    unittest.main()
