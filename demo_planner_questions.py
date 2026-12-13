#!/usr/bin/env python3
"""Minimal demo: planner emits assumptions/open_questions -> Host materializes them.

The planner is a deterministic fake DSH process so the demo is reproducible and
does not spend a model call.  Everything after the planner result uses the real
``submit_goal`` / worker settlement / ``settle_plan`` / supplement CLI path.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from tb import pipeline, store
from tb.brain import settle_plan, submit_goal
from tb.dsh import execute_dsh
from tb.worker import _finish_execution

ROOT = Path(__file__).resolve().parent
GOAL = "给项目增加一键安装脚本，并补全 macOS 与 Linux 的差异说明；输出中文。"

PLAN = {
    "title": "一键安装脚本与跨平台说明",
    "supplement_summary": {
        "text": "2 条假设，2 个待确认问题：安装源是否允许 GitHub 之外的镜像，以及 README 是否保留源码编译章节。",
        "assumptions": 2,
        "open_questions": 2,
    },
    "assumptions": [
        "安装脚本只覆盖 POSIX shell（macOS 与 Linux），不处理 Windows PowerShell。",
        "现有 README 是主文档，不新增第二份安装文档。",
    ],
    "open_questions": [
        {
            "id": "q-1",
            "step_id": "script",
            "question": "安装脚本是否允许从 GitHub Releases 之外的镜像下载？",
            "reason": "下载源会改变脚本参数、失败回退与验收方式。",
            "expected_answer": "仅 GitHub / 允许指定镜像",
            "default": "仅 GitHub Releases",
        },
        {
            "id": "q-2",
            "step_id": "readme",
            "question": "README 是否仍保留源码编译安装章节？",
            "reason": "决定是否删除现有章节，影响文档验收内容。",
            "expected_answer": "保留 / 删除",
            "default": "保留",
        },
    ],
    "steps": [
        {
            "id": "inventory",
            "title": "盘点现有安装文档",
            "prompt": "读取 README 和现有脚本，列出当前安装方式与平台差异。",
            "queue": "low",
            "needs": [],
            "mode": "read",
            "accept": {"type": "fields", "fields": ["summary"]},
        },
        {
            "id": "script",
            "title": "新增一键安装脚本",
            "prompt": "新增 POSIX shell 安装脚本，处理 macOS 与 Linux 的下载差异。",
            "queue": "mid",
            "needs": ["inventory"],
            "mode": "write",
            "accept": {"type": "contains", "values": ["安装脚本"]},
        },
        {
            "id": "readme",
            "title": "补全跨平台安装说明",
            "prompt": "更新 README 的一键安装与 macOS/Linux 差异说明。",
            "queue": "mid",
            "needs": ["script"],
            "mode": "write",
            "accept": {"type": "contains", "values": ["macOS", "Linux"]},
        },
    ],
}


def run_cli(data: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "TB_DATA_DIR": str(data), "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, "-m", "tb", *args], capture_output=True,
                          text=True, env=env, check=False)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="tb-planner-questions-demo-") as tmp:
        data = Path(tmp)
        workspace = data / "workspace"
        workspace.mkdir()
        (data / "config.yaml").write_text("auto_start_workers: false\n", encoding="utf-8")

        plan_file = data / "planner-result.json"
        plan_file.write_text(json.dumps(PLAN, ensure_ascii=False), encoding="utf-8")
        fake = data / "fake_dsh.py"
        fake.write_text(
            "import json, os\n"
            "text = open(os.environ['DEMO_PLAN_FILE'], encoding='utf-8').read()\n"
            "print(json.dumps({'type': 'final', 'text': text}))\n",
            encoding="utf-8",
        )
        os.environ["DEMO_PLAN_FILE"] = str(plan_file)
        config = {
            "model": "demo-planner",
            "dsh_command": f"{shlex.quote(sys.executable)} {shlex.quote(str(fake))}",
            "dsh_provider": "demo",
        }

        print("== 规划器显式输出假设与待确认问题：端到端演示 ==")
        print(f"样例目标：{GOAL}")
        task = submit_goal(GOAL, str(workspace), data)
        print(f"1) 已提交规划任务：{task['id']}")

        claimed = store.claim_next("high", "demo-worker", data)
        assert claimed is not None and claimed["id"] == task["id"]
        result = execute_dsh(claimed, config, data)
        _finish_execution(claimed, result, data)
        settle_plan(task["id"], data)
        stored = store.find_task(task["id"], data)
        plan = stored["plan"]
        assert plan["status"] == "dispatched", plan
        pipeline_id = plan["pipeline_id"]
        print(f"2) 规划完成并生成流水线：{pipeline_id}")

        print("3) 计划头部：")
        shown = run_cli(data, "plan", "show", task["id"])
        print("\n".join("   " + line for line in shown.stdout.strip().splitlines()))
        if shown.returncode != 0:
            print(shown.stderr, file=sys.stderr)
            return 1

        channel = data / "supplements" / pipeline_id / "supplement.jsonl"
        rows = [json.loads(line) for line in channel.read_text(encoding="utf-8").splitlines()]
        print("4) Host 落盘的 open_questions：")
        print("   " + json.dumps([
            {"id": row["id"], "step_id": row["step_id"], "kind": row["kind"],
             "status": row["status"]}
            for row in rows
        ], ensure_ascii=False))

        print("5) `tb supplement list` 列出待确认问题：")
        listed = run_cli(data, "supplement", "list", pipeline_id)
        print("\n".join("   " + line for line in listed.stdout.strip().splitlines()))
        if listed.returncode != 0:
            print(listed.stderr, file=sys.stderr)
            return 1

        loaded = pipeline.load_pipeline(pipeline_id, data)
        print("6) 流水线仍按原约束创建：")
        print(f"   steps={len(loaded['steps'])} max=16 write_serial=yes "
              f"supplements_ref={loaded.get('supplements_ref')}")

        print("\n结果：规划器显式输出 assumptions 与待确认问题，"
              "Host 写入补充信息通道，`tb supplement list` 可直接查看。")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
