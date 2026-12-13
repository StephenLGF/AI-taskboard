from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tb.brain import normalize_proposal
from tb.handoff import claim_task, submit_task
from tb.pipeline import load_pipeline, retry_pipeline, submit_pipeline, validate_pipeline
from tb.plan_revision import revise_pipeline


class HostDeliveryPhaseTests(unittest.TestCase):
    """Exercise Host delivery with temporary Git and a local fake publisher."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="tb-host-delivery-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data_dir = self.root / "tb-data"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        # Some host shells provide an incomplete GIT_CONFIG_COUNT tuple.
        self.git_config_count = os.environ.pop("GIT_CONFIG_COUNT", None)
        if self.git_config_count is not None:
            self.addCleanup(
                lambda: os.environ.__setitem__("GIT_CONFIG_COUNT", self.git_config_count)
            )
        self.git("init", "-b", "main")
        self.git("config", "user.name", "TB Delivery Test")
        self.git("config", "user.email", "tb-delivery@example.test")
        self.git("config", "commit.gpgsign", "false")
        (self.workspace / "base.txt").write_text("base\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-m", "base")
        self.base = self.output("rev-parse", "HEAD")
        autostart = mock.patch("tb.pipeline._autostart", lambda *_args: None)
        autostart.start()
        self.addCleanup(autostart.stop)
        self.events = self.root / "events.jsonl"
        self.publisher_state = self.root / "publisher-state.json"
        self.publisher_calls = self.root / "publisher-calls.jsonl"
        self._write_local_commands()

    def git(
        self, *args: str, cwd: Path | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", "-C", str(cwd or self.workspace), *args],
            text=True,
            capture_output=True,
            check=False,
        )
        if check and result.returncode != 0:
            raise AssertionError(result.stderr or result.stdout)
        return result

    def output(self, *args: str, cwd: Path | None = None) -> str:
        return self.git(*args, cwd=cwd).stdout.strip()

    def _write_local_commands(self) -> None:
        self.recorder = self.root / "record_phase.py"
        self.recorder.write_text(
            """from pathlib import Path
import json, os, sys
phase = os.environ['TB_DELIVERY_PHASE']
if phase in {'pre_merge', 'post_merge'}:
    assert Path('result.txt').read_text(encoding='utf-8') == 'accepted\\n'
event = {
    'phase': phase,
    'cwd': os.getcwd(),
    'target': os.environ['TB_DELIVERY_TARGET'],
}
with Path(sys.argv[1]).open('a', encoding='utf-8') as handle:
    handle.write(json.dumps(event, sort_keys=True) + '\\n')
print(phase + ' ok')
""",
            encoding="utf-8",
        )
        self.regression = self.root / "regression.py"
        self.regression.write_text(
            """from pathlib import Path
import json, os, sys
with Path(sys.argv[1]).open('a', encoding='utf-8') as handle:
    handle.write(json.dumps({'phase': 'post_merge', 'cwd': os.getcwd()}) + '\\n')
counter = Path(sys.argv[2])
count = int(counter.read_text()) if counter.exists() else 0
count += 1
counter.write_text(str(count))
if count <= int(sys.argv[3]):
    print('regression rejected', file=sys.stderr)
    raise SystemExit(9)
assert Path('result.txt').read_text(encoding='utf-8') == 'accepted\\n'
print('post_merge ok')
""",
            encoding="utf-8",
        )
        self.publisher = self.root / "fake_publisher.py"
        self.publisher.write_text(
            """from pathlib import Path
import json, os, sys, time
state_path = Path(sys.argv[1])
calls_path = Path(sys.argv[2])
key = os.environ['TB_DELIVERY_IDEMPOTENCY_KEY']
target = os.environ['TB_DELIVERY_TARGET']
with calls_path.open('a', encoding='utf-8') as handle:
    handle.write(json.dumps({'phase': 'publish', 'key': key, 'target': target}) + '\\n')
state = json.loads(state_path.read_text()) if state_path.exists() else {}
if key in state:
    print('publisher replay: ' + key)
    raise SystemExit(0)
# Persist the fake remote write before sleeping: a timeout therefore means the
# Host cannot know whether its previous publish completed.
state[key] = {'target': target}
state_path.write_text(json.dumps(state, sort_keys=True))
print('publisher accepted: ' + key)
if len(sys.argv) > 3:
    marker = Path(sys.argv[3])
    if not marker.exists():
        marker.write_text('slept')
        time.sleep(5)
""",
            encoding="utf-8",
        )

    @staticmethod
    def command(argv: list[str], timeout: float = 5) -> dict:
        return {"type": "command", "argv": argv, "timeout_seconds": timeout}

    def phase(self, script: Path, *args: object, timeout: float = 5) -> dict:
        return self.command(
            [sys.executable, str(script), *(str(arg) for arg in args)], timeout
        )

    def python(self, code: str, timeout: float = 5) -> dict:
        return self.command([sys.executable, "-c", code], timeout)

    def delivery(
        self, *, pre: dict | None = None, post: dict | None = None,
        publish: dict | None = None,
    ) -> dict:
        return {
            "pre_merge": pre or self.phase(self.recorder, self.events),
            "post_merge": post or self.phase(self.recorder, self.events),
            **({"publish": publish} if publish is not None else {}),
        }

    def document(self, delivery: dict | None = None, *, accept: dict | None = None) -> dict:
        doc = {
            "title": "retryable Host delivery",
            "workspace": str(self.workspace),
            "isolation": "shared_worktree",
            "steps": [{
                "id": "write",
                "title": "write accepted result",
                "prompt": "write result",
                "mode": "write",
                "scope": ["result.txt"],
                "deliverables": ["result.txt"],
                "accept": self.python(
                    "from pathlib import Path; Path('result.txt').write_text('accepted\\n')"
                ),
            }],
        }
        if delivery is not None:
            doc["delivery"] = delivery
        if accept is not None:
            doc["accept"] = accept
        return doc

    def settle(self, doc: dict) -> dict:
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            pipeline = submit_pipeline(doc, self.data_dir)
            claimed = claim_task("mid", "delivery-test", self.data_dir)
            assert claimed is not None
            submit_task(claimed["id"], claimed["attempt_id"], "ok", "ok", self.data_dir)
            return load_pipeline(pipeline["id"], self.data_dir)

    def retry(self, pipeline_id: str) -> dict:
        with mock.patch("tb.pipeline._autostart", lambda *_args: None):
            return retry_pipeline(pipeline_id, self.data_dir)

    def read_jsonl(self, path: Path) -> list[dict]:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line]

    def install_fail_once_merge_hook(self) -> Path:
        hook = self.workspace / ".git" / "hooks" / "pre-merge-commit"
        hook.write_text(
            "#!/bin/sh\n"
            'count_file="$(git rev-parse --git-path tb-delivery-hook-count)"\n'
            "count=0\n"
            'if [ -f "$count_file" ]; then count=$(cat "$count_file"); fi\n'
            "count=$((count + 1))\n"
            'printf "%s\\n" "$count" > "$count_file"\n'
            'if [ "$count" -eq 1 ]; then\n'
            '  echo "delivery merge rejected once" >&2\n'
            "  exit 1\n"
            "fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        hook.chmod(0o755)
        return hook

    def test_successful_delivery_persists_receipt_and_skips_all_on_retry(self) -> None:
        saved = self.settle(self.document(
            self.delivery(publish=self.phase(
                self.publisher, self.publisher_state, self.publisher_calls
            )),
            accept={"type": "files", "paths": ["result.txt"]},
        ))

        self.assertEqual(saved["status"], "done")
        self.assertEqual(saved["gate"]["status"], "passed")
        receipt = saved["delivery_receipt"]
        self.assertEqual(receipt["status"], "passed")
        for name in ("pre_merge", "merge", "post_merge", "publish"):
            self.assertEqual(receipt["phases"][name]["status"], "passed", name)
            self.assertEqual(receipt["phases"][name]["exit_code"], 0, name)
            self.assertTrue(receipt["phases"][name]["summary"], name)
            self.assertEqual(receipt["phases"][name]["attempts"], 1, name)
        self.assertEqual(receipt["phases"]["post_merge"]["accept"]["status"], "passed")
        key = receipt["idempotency_key"]
        self.assertTrue(key.startswith(f"tb-delivery-{saved['id']}-"))
        events = self.read_jsonl(self.events)
        self.assertEqual([item["phase"] for item in events], ["pre_merge", "post_merge"])
        self.assertNotEqual(events[0]["cwd"], str(self.workspace))
        self.assertEqual(events[1]["cwd"], str(self.workspace))
        publish_calls = self.read_jsonl(self.publisher_calls)
        self.assertEqual([item["key"] for item in publish_calls], [key])
        self.assertEqual(
            publish_calls[0]["target"], receipt["phases"]["merge"]["target"]
        )

        retried = self.retry(saved["id"])
        phases = retried["delivery_receipt"]["phases"]
        self.assertEqual(retried["status"], "done")
        self.assertEqual(retried["delivery_receipt"]["idempotency_key"], key)
        for name in ("pre_merge", "merge", "post_merge", "publish"):
            self.assertEqual(phases[name]["attempts"], 1, name)
            self.assertEqual(phases[name]["skips"], 1, name)
            self.assertTrue(phases[name]["skipped"], name)
        self.assertEqual(len(self.read_jsonl(self.events)), 2)
        self.assertEqual(len(self.read_jsonl(self.publisher_calls)), 1)

    def test_merge_failure_blocks_downstream_then_retries_without_revalidating(self) -> None:
        self.install_fail_once_merge_hook()
        publish = self.phase(self.publisher, self.publisher_state, self.publisher_calls)
        saved = self.settle(self.document(self.delivery(publish=publish)))

        self.assertEqual(saved["status"], "blocked")
        phases = saved["delivery_receipt"]["phases"]
        self.assertEqual(phases["pre_merge"]["status"], "passed")
        self.assertEqual(phases["merge"]["status"], "failed")
        self.assertEqual(phases["merge"]["exit_code"], 1)
        self.assertIn("delivery merge rejected once", phases["merge"]["summary"])
        self.assertEqual(phases["post_merge"]["status"], "pending")
        self.assertEqual(phases["publish"]["status"], "pending")
        self.assertFalse((self.workspace / "result.txt").exists())
        self.assertFalse(self.publisher_state.exists())

        retried = self.retry(saved["id"])
        phases = retried["delivery_receipt"]["phases"]
        self.assertEqual(retried["status"], "done")
        self.assertEqual(phases["pre_merge"]["attempts"], 1)
        self.assertEqual(phases["pre_merge"]["skips"], 1)
        self.assertEqual(phases["merge"]["attempts"], 2)
        self.assertEqual(phases["merge"]["status"], "passed")
        self.assertEqual(phases["post_merge"]["status"], "passed")
        self.assertEqual(phases["publish"]["status"], "passed")
        self.assertEqual((self.workspace / "result.txt").read_text(), "accepted\n")
        self.assertEqual(
            (self.workspace / ".git" / "tb-delivery-hook-count").read_text(), "2\n"
        )

    def test_regression_failure_blocks_publish_and_retry_skips_successful_merge(self) -> None:
        counter = self.root / "regression-count"
        post = self.phase(self.regression, self.events, counter, 1)
        publish = self.phase(self.publisher, self.publisher_state, self.publisher_calls)
        saved = self.settle(self.document(self.delivery(post=post, publish=publish)))

        self.assertEqual(saved["status"], "blocked")
        phases = saved["delivery_receipt"]["phases"]
        self.assertEqual(phases["merge"]["status"], "passed")
        self.assertEqual(phases["post_merge"]["status"], "failed")
        self.assertEqual(phases["post_merge"]["exit_code"], 9)
        self.assertEqual(phases["publish"]["status"], "pending")
        self.assertFalse(self.publisher_state.exists())
        merge_target = phases["merge"]["target"]

        retried = self.retry(saved["id"])
        phases = retried["delivery_receipt"]["phases"]
        self.assertEqual(retried["status"], "done")
        self.assertEqual(phases["merge"]["target"], merge_target)
        self.assertEqual(phases["merge"]["attempts"], 1)
        self.assertEqual(phases["merge"]["skips"], 1)
        self.assertEqual(phases["pre_merge"]["skips"], 1)
        self.assertEqual(phases["post_merge"]["attempts"], 2)
        self.assertEqual(phases["post_merge"]["exit_code"], 0)
        self.assertEqual(phases["publish"]["status"], "passed")
        self.assertEqual(counter.read_text(), "2")
        self.assertEqual(len(self.read_jsonl(self.publisher_calls)), 1)

    def test_unknown_publish_completion_uses_same_key_and_marks_needs_check(self) -> None:
        slept = self.root / "publisher-slept"
        publish = self.phase(
            self.publisher, self.publisher_state, self.publisher_calls, slept,
            timeout=0.1,
        )
        saved = self.settle(self.document(self.delivery(publish=publish)))

        self.assertEqual(saved["status"], "blocked")
        self.assertEqual(saved["delivery_receipt"]["status"], "needs_check")
        phases = saved["delivery_receipt"]["phases"]
        self.assertEqual(phases["publish"]["status"], "needs_check")
        self.assertIsNone(phases["publish"]["exit_code"])
        self.assertIn("待核对", saved["error"])
        self.assertIn("待核对", phases["publish"]["summary"])
        key = saved["delivery_receipt"]["idempotency_key"]
        self.assertEqual(list(json.loads(self.publisher_state.read_text())), [key])

        retried = self.retry(saved["id"])
        phases = retried["delivery_receipt"]["phases"]
        self.assertEqual(retried["status"], "done")
        self.assertEqual(retried["delivery_receipt"]["idempotency_key"], key)
        self.assertEqual(phases["publish"]["status"], "passed")
        self.assertEqual(phases["publish"]["attempts"], 2)
        self.assertEqual(phases["publish"]["previous_status"], "needs_check")
        self.assertEqual(phases["pre_merge"]["skips"], 1)
        self.assertEqual(phases["merge"]["skips"], 1)
        self.assertEqual(phases["post_merge"]["skips"], 1)
        calls = self.read_jsonl(self.publisher_calls)
        self.assertEqual([item["key"] for item in calls], [key, key])
        self.assertEqual(len(json.loads(self.publisher_state.read_text())), 1)

    def test_pre_merge_failure_blocks_merge_and_publish(self) -> None:
        pre = self.python("import sys; sys.stderr.write('preflight failed\\n'); raise SystemExit(4)")
        publish = self.phase(self.publisher, self.publisher_state, self.publisher_calls)
        saved = self.settle(self.document(self.delivery(pre=pre, publish=publish)))

        phases = saved["delivery_receipt"]["phases"]
        self.assertEqual(saved["status"], "blocked")
        self.assertEqual(phases["pre_merge"]["exit_code"], 4)
        self.assertEqual(phases["merge"]["status"], "pending")
        self.assertEqual(phases["post_merge"]["status"], "pending")
        self.assertEqual(phases["publish"]["status"], "pending")
        self.assertEqual(self.output("rev-parse", "HEAD"), self.base)
        self.assertFalse(self.publisher_state.exists())

    def test_only_direct_trusted_submission_can_declare_delivery(self) -> None:
        delivery = self.delivery()
        with self.assertRaisesRegex(ValueError, "可信的直接提交方"):
            submit_pipeline(self.document(delivery), self.data_dir, trusted=False)
        with self.assertRaisesRegex(ValueError, "规划模型"):
            normalize_proposal({
                "title": "planner cannot publish",
                "accept": {"type": "files", "paths": ["base.txt"]},
                "delivery": delivery,
                "steps": [{
                    "id": "read", "title": "read", "prompt": "read",
                    "tier": "low", "mode": "read", "needs": [],
                    "accept": {"type": "contains", "values": ["ok"]},
                }],
            }, str(self.workspace))

        pipeline = submit_pipeline({
            "title": "revision boundary",
            "workspace": str(self.workspace),
            "steps": [{
                "id": "read", "title": "read", "prompt": "read", "mode": "read",
                "accept": {"type": "contains", "values": ["ok"]},
            }],
        }, self.data_dir)
        with self.assertRaisesRegex(ValueError, "生成修订"):
            revise_pipeline(pipeline["id"], {
                "steps": [{"id": "read"}], "delivery": delivery,
            }, self.data_dir)
        # The same document remains valid through the direct trusted API.
        validate_pipeline(self.document(delivery))

    def test_legacy_gate_still_reruns_accept_without_delivery_receipt(self) -> None:
        counter = self.root / "legacy-count"
        accept = self.python(
            "from pathlib import Path; "
            f"p=Path({str(counter)!r}); "
            "n=int(p.read_text()) if p.exists() else 0; "
            "p.write_text(str(n+1)); print('legacy accept')"
        )
        saved = self.settle(self.document(accept=accept))
        self.assertEqual(saved["status"], "done")
        self.assertNotIn("delivery", saved)
        self.assertNotIn("delivery_receipt", saved)
        retried = self.retry(saved["id"])
        self.assertEqual(retried["gate"]["status"], "passed")
        self.assertEqual(counter.read_text(), "2")
        self.assertNotIn("delivery_receipt", retried)


if __name__ == "__main__":
    unittest.main()
