#!/usr/bin/env python3
"""Minimal end-to-end demo: missing input -> question -> answer -> continue."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from tb import pipeline, store, supplements, worker
from tb.dsh import ExecutionResult, execute_dsh

ROOT = Path(__file__).resolve().parent
REQUEST = {
    "field": "label",
    "question": "要使用哪个标签？",
    "reason": "产物需要标签，现有上下文无法确定",
    "expected_answer": "一个标签",
}


def run_cli(data: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "TB_DATA_DIR": str(data), "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, "-m", "tb", *args], capture_output=True,
                          text=True, env=env, check=False)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="tb-step-input-demo-") as tmp:
        data = Path(tmp)
        (data / "config.yaml").write_text("auto_start_workers: false\n", encoding="utf-8")
        fake = data / "fake_dsh.py"
        fake.write_text(
            "import json, sys\n"
            "prompt = sys.stdin.read()\n"
            "if 'Step question and answer data' in prompt:\n"
            "    print(json.dumps({'type': 'final', 'text': '回答后继续：蓝色'}))\n"
            "else:\n"
            f"    print(json.dumps({{'type': 'input_request', **{REQUEST!r}}}))\n",
            encoding="utf-8",
        )
        config = {"dsh_command": f"{shlex.quote(sys.executable)} {shlex.quote(str(fake))}"}

        plan = pipeline.submit_pipeline({
            "title": "step-input-demo",
            "steps": [
                {
                    "id": "make-label", "title": "生成带标签的结果",
                    "prompt": "生成带标签的结果。", "input_enabled": True,
                    "accept": {"type": "contains", "values": ["回答后继续"]},
                },
                {"id": "consume", "title": "读取上游产物", "prompt": "读取上游产物。",
                 "needs": ["make-label"]},
            ],
        }, data)
        plan_id = plan["id"]

        print("== 步骤执行器提问闭环最小演示 ==")
        print("1) 缺信息：执行器在生成结果前判断缺少标签。")
        task = store.claim_next(None, "demo-worker", data)
        result = execute_dsh(task, config, data)
        status = worker._finish_execution(task, result, data)
        pipeline.on_task_settled(task["id"], data)
        current = store.find_task(task["id"], data)
        wait = current["input_wait"]
        print(f"   task={current['id']} status={status} worker={current['worker']} result={current['result']}")

        question = next(row for row in supplements.list(data / "supplements" / plan_id)
                        if row["kind"] == "question")
        payload = json.loads(question["content"])
        print("2) 提问：写入 question 记录并进入等待，不判失败。")
        print(f"   question={question['id']} step={question['step_id']} status={question['status']}")
        print(f"   question={payload['question']} expires_at={payload['expires_at']}")
        print("   计划视图:")
        print("\n".join("   " + line for line in pipeline.format_pipeline(
            pipeline.load_pipeline(plan_id, data), data).splitlines()))

        print("3) 回答：通过既有 CLI 把 answer 绑定到该问题。")
        cli = run_cli(data, "supplement", "answer", plan_id, wait["id"], "蓝色")
        print(f"   exit={cli.returncode} stdout={cli.stdout.strip()}")
        if cli.returncode != 0:
            print(cli.stderr.strip(), file=sys.stderr)
            return 1

        print("4) 回答后继续：重新认领为新 attempt，把问答带入该步骤上下文。")
        resumed = store.claim_next(None, "demo-worker", data)
        assert resumed is not None and resumed["id"] == task["id"]
        print(f"   old_attempt={task['attempt_id']}")
        print(f"   new_attempt={resumed['attempt_id']}")
        print(f"   input_context={json.dumps(resumed['input_context'], ensure_ascii=False)}")
        final = execute_dsh(resumed, config, data)
        assert worker._finish_execution(resumed, final, data) == "done"
        pipeline.on_task_settled(resumed["id"], data)
        print(f"   final={final.text}")

        downstream = store.claim_next(None, "demo-worker", data)
        assert downstream is not None and downstream["step_id"] == "consume"
        assert "input_context" not in downstream
        worker._finish_execution(downstream, ExecutionResult("下游完成", "dsh"), data)
        pipeline.on_task_settled(downstream["id"], data)
        print("   downstream_prompt_without_input_context=yes")
        print("   records=" + json.dumps([{"id": row["id"], "status": row["status"]}
                                          for row in supplements.list(data / "supplements" / plan_id)],
                                         ensure_ascii=False))
        print(f"   pipeline={pipeline.load_pipeline(plan_id, data)['status']}")
        print("\n结果：缺信息 → 提问（needs_input，worker 释放）→ 回答（CLI）→ "
              f"{final.text}（新 attempt）")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
