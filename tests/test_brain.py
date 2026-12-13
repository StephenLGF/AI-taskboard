import base64
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tb.brain import normalize_proposal
from tb.config import DEFAULT_CONFIG, save_config
from tb.handoff import claim_task, submit_task
from tb.paths import worker_pid_path
from tb.pipeline import list_pipelines, on_task_settled, submit_pipeline
from tb.plugin_api import dispatch
from tb.config import worker_config
from tb.paths import task_path
from tb.store import claim_next, enqueue_task, find_task, finish_task, iter_tasks
from tb.task_policy import build_execution_prompt


PLAN_ACCEPT = {"type": "command", "argv": ["python3", "-m", "unittest"]}
WRITE_ACCEPT = {"type": "command", "argv": ["python3", "-c", "print('ok')"]}


def step(step_id, needs=None, mode="read", queue="low", deliverables=None, scope=None):
    return {
        "id": step_id,
        "title": step_id,
        "prompt": "Return the agreed summary, using only the permitted scope.",
        "queue": queue,
        "mode": mode,
        "needs": needs or [],
        "accept": deepcopy(WRITE_ACCEPT) if mode == "write" else {"type": "fields", "fields": ["summary"]},
        "scope": scope if scope is not None else (["notes/"] if mode == "write" else []),
        "deliverables": deliverables if deliverables is not None else (["notes/" + step_id + ".md"] if mode == "write" else []),
    }


def proposal(*steps, **extra):
    return {"title": "Plan", "accept": deepcopy(PLAN_ACCEPT), "steps": list(steps), **extra}


class SupervisorDefaultTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="tb-supervise-default-")
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name) / "work"
        self.workspace.mkdir()

    def test_planned_pipelines_supervise_by_default(self) -> None:
        result = normalize_proposal(proposal(step("a")), str(self.workspace))
        self.assertTrue(result["document"]["supervise"])

    def test_planner_can_switch_supervision_off(self) -> None:
        result = normalize_proposal(
            proposal(step("a"), supervise=False), str(self.workspace)
        )
        self.assertFalse(result["document"]["supervise"])


class BrainProposalTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="tb-brain-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        self.data = self.root / "data"

    def normalize(self, *steps):
        return normalize_proposal(proposal(*steps), str(self.workspace))

    def test_plan_requires_pipeline_accept(self):
        with self.assertRaisesRegex(ValueError, "计划必须给出整条流水线的 accept（可执行命令或文件清单）"):
            normalize_proposal({"title": "Plan", "steps": [step("a")]}, str(self.workspace))
        with self.assertRaises(ValueError):
            normalize_proposal(proposal(step("a"), accept={"type": "text"}), str(self.workspace))
        files = normalize_proposal(
            proposal(step("a"), accept={"type": "files", "paths": ["reports/final.md"]}),
            str(self.workspace),
        )
        self.assertEqual(files["document"]["accept"], {"type": "files", "paths": ["reports/final.md"]})
        self.assertEqual(files["proposal"]["accept"], files["document"]["accept"])

    def test_write_step_must_declare_the_files_it_leaves_behind(self):
        with self.assertRaisesRegex(ValueError, "write 步骤必须声明 deliverables"):
            self.normalize(step("a"), step("w", ["a"], mode="write", queue="mid", deliverables=[]))
        result = self.normalize(step("a"), step("w", ["a"], mode="write", queue="mid",
                                          deliverables=["tb/x.py"], scope=["tb/"]))
        write = next(item for item in result["document"]["steps"] if item["id"] == "w")
        self.assertEqual(write["deliverables"], ["tb/x.py"])
        self.assertEqual(write["accept"], WRITE_ACCEPT)
        self.assertEqual(write["scope"], ["tb/"])

    def test_write_step_requires_command_accept_and_scope(self):
        with self.assertRaisesRegex(ValueError, "write 步骤的验收必须是 command"):
            self.normalize({**step("w", mode="write"),
                            "accept": {"type": "fields", "fields": ["summary"]}})
        with self.assertRaisesRegex(ValueError, "command 验收必须给出非空 argv"):
            self.normalize({**step("w", mode="write"), "accept": {"type": "command", "argv": []}})
        with self.assertRaisesRegex(ValueError, "write 步骤必须声明 scope"):
            self.normalize({**step("w", mode="write"), "scope": []})
        with self.assertRaisesRegex(ValueError, "工作目录内的相对路径前缀"):
            self.normalize({**step("w", mode="write"), "scope": ["../escape"]})
        read = self.normalize(step("r", scope=["src/"]))
        self.assertEqual(read["document"]["steps"][0]["scope"], ["src/"])

    def test_deliverables_cannot_escape_the_workspace(self):
        for bad in ("../escape.py", "/tmp/escape.py"):
            with self.assertRaisesRegex(ValueError, "工作目录内的相对路径"):
                self.normalize(step("a", mode="write", deliverables=[bad]))

    def test_fork_join_uses_existing_queue_and_acceptance(self):
        result = self.normalize(step("left"), step("right", queue="mid"),
                                step("join", ["left", "right"], mode="write", queue="mid"))
        self.assertFalse(self.data.exists())
        self.assertEqual(result, normalize_proposal(result["proposal"], str(self.workspace)))
        self.assertIn("只读任务", result["document"]["steps"][0]["prompt"])
        self.assertIn("非空字段：summary", result["document"]["steps"][0]["prompt"])
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg["auto_start_workers"] = False
        save_config(cfg, self.data / "config.yaml")
        run = submit_pipeline(result["document"], self.data)
        self.assertEqual([s["status"] for s in run["steps"]], ["queued", "queued", "waiting"])
        tasks = list(iter_tasks(self.data))
        self.assertEqual({t["tier"] for t in tasks}, {"mid", "low"})
        self.assertEqual({t["workspace"] for t in tasks}, {str(self.workspace.resolve())})
        self.assertEqual([t["accept"] for t in tasks],
                         [{"type": "fields", "fields": ["summary"]},
                          {"type": "fields", "fields": ["summary"]}])
        self.assertEqual(run["accept"], result["document"]["accept"])

    def test_supplement_refs_are_optional_and_forward_compatible(self):
        self.quiet()
        step_refs = ["q-1", {"question_id": "q-2", "step_id": "a", "state": "open"}]
        step_supplements = {"log": "supplements/plan/events.jsonl", "schema_version": 1, "base_revision": 0}
        result = normalize_proposal(proposal(
            {
                **step("a"),
                "open_questions": step_refs,
                "supplements_ref": step_supplements,
                "future_field": {"ignored": True},
            },
            open_questions=["q-1"],
            supplements_ref="supp-1",
            future_field="ignored",
        ), str(self.workspace))
        normalized = result["proposal"]
        self.assertEqual(normalized["open_questions"], ["q-1"])
        self.assertEqual(normalized["supplements_ref"], "supp-1")
        self.assertEqual(normalized["steps"][0]["open_questions"], step_refs)
        self.assertEqual(normalized["steps"][0]["supplements_ref"], step_supplements)
        self.assertNotIn("future_field", normalized)
        self.assertNotIn("future_field", normalized["steps"][0])
        run = submit_pipeline(result["document"], self.data)
        self.assertEqual(run["open_questions"], ["q-1"])
        self.assertEqual(run["supplements_ref"], "supp-1")
        self.assertEqual(run["steps"][0]["open_questions"], step_refs)
        self.assertEqual(run["steps"][0]["supplements_ref"], step_supplements)

        plain = self.normalize(step("a"))
        self.assertEqual(plain["proposal"]["open_questions"], [])
        self.assertIsNone(plain["proposal"]["supplements_ref"])
        self.assertEqual(plain["document"]["steps"][0]["open_questions"], [])
        self.assertIsNone(plain["document"]["steps"][0]["supplements_ref"])
        with self.assertRaisesRegex(ValueError, "数组"):
            normalize_proposal(proposal(step("a"), open_questions="q-1"), str(self.workspace))
        with self.assertRaisesRegex(ValueError, "正文"):
            normalize_proposal(
                proposal(step("a"), supplements_ref={
                    "log": "supplements/plan/events.jsonl", "payload": "secret"}),
                str(self.workspace),
            )
        with self.assertRaisesRegex(ValueError, "open"):
            normalize_proposal(proposal({**step("a"), "open_questions": [
                {"question_id": "q-3", "state": "answered"}]}), str(self.workspace))

    def test_bad_or_unbounded_plans_do_not_dispatch(self):
        for bad_step in (
            step("a", ["missing"]),
            {**step("a"), "accept": {"type": "command", "argv": ["anything"]}},
            {**step("a"), "accept": {"type": "contains", "values": []}},
            {**step("a"), "prompt": "x" * 4001},
        ):
            with self.subTest(bad_step=bad_step), self.assertRaises(ValueError):
                self.normalize(bad_step)
        with self.assertRaisesRegex(ValueError, "有环"):
            self.normalize(step("a", ["b"]), step("b", ["a"]))
        with self.assertRaisesRegex(ValueError, "不能在同一工作区并行"):
            self.normalize(step("a"), step("b", mode="write", queue="mid"))
        self.assertFalse(self.data.exists())

    def test_write_and_transitively_ordered_read_steps_can_share_workspace(self):
        self.normalize(step("a", mode="write", queue="mid"), step("b", ["a"]), step("c", ["b"]))

    def test_model_tier_is_independent_of_read_or_write(self):
        self.normalize(step("read", queue="high"), step("write", ["read"], mode="write", queue="low"))
        with self.assertRaisesRegex(ValueError, "不能在同一工作区并行"):
            self.normalize(step("read", queue="low"), step("write", mode="write", queue="high"))

    def quiet(self):
        cfg = deepcopy(DEFAULT_CONFIG)
        cfg["auto_start_workers"] = False
        save_config(cfg, self.data / "config.yaml")

    def test_attachments_reach_planner_and_downstream_without_expanding_prompt(self):
        self.quiet()
        content = b"fixture contents"
        attachment = {"name": "test report.md", "data": base64.b64encode(content).decode("ascii")}
        view = dispatch({"action": "plan_submit", "goal": "Summarize", "workspace": str(self.workspace),
                         "attachments": [attachment]}, self.data)
        task = claim_task("high", "test", self.data)
        inputs = Path(task["plan"]["input_dir"])
        self.assertEqual(view["attachments"], [{"name": attachment["name"], "size": len(content)}])
        self.assertEqual(view["workspace"], str(self.workspace.resolve()))
        self.assertEqual((inputs / "01-test report.md").read_bytes(), content)
        self.assertIn(str(inputs), task["prompt"])
        self.assertNotIn(attachment["data"], task["prompt"])
        submit_task(task["id"], task["attempt_id"], "plan.json",
                    json.dumps(proposal(step("read"), step("verify", ["read"]))),
                    self.data)
        downstream = claim_task("low", "test", self.data)
        self.assertIn(str(inputs), downstream["prompt"])
        self.assertEqual(downstream["workspace"], view["workspace"])
        submit_task(downstream["id"], downstream["attempt_id"], "result", '{"summary":"checked"}', self.data)
        later = claim_task("low", "test", self.data)
        self.assertIn(str(inputs), later["prompt"])

    def test_one_queue_claims_by_arrival_and_keeps_each_model(self):
        self.quiet()
        config_path = self.data / "config.yaml"
        from tb.config import load_config, save_config

        config = load_config(config_path)
        config["workers"]["high"].update(provider="dsh", model="review-model", dsh_provider="chatgpt-siwc")
        config["workers"]["low"].update(provider="dsh", model="small-model", dsh_provider="moark")
        save_config(config, config_path)
        loaded = load_config(config_path)
        self.assertEqual(worker_config(loaded, "low")["model"], "small-model")
        self.assertEqual(worker_config(loaded, "high")["model"], "review-model")
        first = enqueue_task("low", "earlier", "wait", self.data, meta={"manual": True})
        second = enqueue_task("high", "later", "go", self.data, meta={"manual": True})
        self._stamp(first, "2026-01-01T00:00:00+08:00")
        self._stamp(second, "2026-01-01T00:00:02+08:00")
        self.assertEqual(claim_next(None, "worker", self.data, external=True)["id"], first["id"])

    def _stamp(self, task, created_at):
        path = task_path(task["id"], "pending", self.data)
        stored = json.loads(path.read_text(encoding="utf-8"))
        stored["created_at"] = created_at
        path.write_text(json.dumps(stored), encoding="utf-8")

    def test_plan_without_a_workspace_is_refused_instead_of_inventing_one(self):
        self.quiet()
        with self.assertRaisesRegex(ValueError, "工作目录必填"):
            dispatch({"action": "plan_submit", "goal": "只写目标"}, self.data)
        self.assertEqual(list(iter_tasks(self.data)), [])
        self.assertFalse((self.data / "attachments").exists())

        view = dispatch({"action": "plan_submit", "goal": "只写目标", "workspace": str(self.workspace)}, self.data)
        task = find_task(view["task_id"], self.data)
        self.assertEqual(task["workspace"], str(self.workspace.resolve()))
        self.assertEqual(view["workspace"], str(self.workspace.resolve()))
        self.assertEqual(view["attachments"], [])
        self.assertNotIn("本次用户附件", task["prompt"])

    def test_invalid_attachment_name_does_not_create_a_task_or_files(self):
        self.quiet()
        with self.assertRaises(ValueError):
            dispatch({"action": "plan_submit", "goal": "Test",
                      "attachments": [{"name": "../escape.txt", "data": "eA=="}]}, self.data)
        self.assertEqual(list(iter_tasks(self.data)), [])
        self.assertFalse((self.data / "attachments").exists())

    def test_external_plan_submission_dispatches_once_and_bad_plan_does_not(self):
        self.quiet()
        with self.assertRaises(ValueError):
            dispatch({"action": "plan_submit", "goal": "x", "workspace": str(self.root / "missing")}, self.data)
        self.assertEqual(list(iter_tasks(self.data)), [])

        plan = proposal(
            step("read-a"), step("read-b"),
            step("write", ["read-a", "read-b"], mode="write", queue="mid"),
        )
        view = dispatch({"action": "plan_submit", "goal": "写一段说明", "workspace": str(self.workspace)}, self.data)
        stored = find_task(view["task_id"], self.data)
        self.assertNotIn("Do not request", build_execution_prompt(stored, queue_level="high"))
        claimed = claim_task("high", "codex", self.data)
        self.assertEqual(claimed["id"], view["task_id"])
        submit_task(claimed["id"], claimed["attempt_id"], "plan.json", json.dumps(plan), self.data)
        on_task_settled(view["task_id"], self.data)
        pipelines = list_pipelines(self.data)
        self.assertEqual(len(pipelines), 1)
        self.assertEqual({step["id"]: step["status"] for step in pipelines[0]["steps"]},
                         {"read-a": "queued", "read-b": "queued", "write": "waiting"})
        self.assertEqual({step["tier"] for step in pipelines[0]["steps"]}, {"low", "mid"})
        overview = dispatch({"action": "overview"}, self.data)
        self.assertEqual(overview["plans"][0]["status"], "dispatched")
        self.assertEqual(overview["plans"][0]["pipeline_id"], pipelines[0]["id"])

        rejected = dispatch({"action": "plan_submit", "goal": "再写一段", "workspace": str(self.workspace)}, self.data)
        task = claim_next("high", "worker", self.data)
        self.assertEqual(task["id"], rejected["task_id"])
        finish_task(task["id"], "not-json", self.data, attempt_id=task["attempt_id"])
        on_task_settled(task["id"], self.data)
        self.assertEqual(len(list_pipelines(self.data)), 1)
        self.assertEqual(find_task(task["id"], self.data)["plan"]["status"], "rejected")
        for queue in ("high", "mid", "low"):
            self.assertFalse(worker_pid_path(queue, self.data).exists())

    def test_homepage_plan_records_quota_fallback(self):
        self.quiet()
        plan = proposal(step("read-a"))
        view = dispatch({"action": "plan_submit", "goal": "写一段说明", "workspace": str(self.workspace)}, self.data)
        task = claim_next("high", "worker", self.data)
        finish_task(
            task["id"],
            json.dumps(plan),
            self.data,
            attempt_id=task["attempt_id"],
            execution={"executor": "dsh", "fallback_from": "chatgpt-siwc/gpt-6.2-sol", "fallback_to": "wanxiang/kimi-k3.1-pro"},
        )
        on_task_settled(view["task_id"], self.data)
        saved = dispatch({"action": "overview"}, self.data)["plans"][0]
        self.assertEqual(saved["status"], "dispatched")
        self.assertEqual(saved["fallback"], {"from": "chatgpt-siwc/gpt-6.2-sol", "to": "wanxiang/kimi-k3.1-pro"})
