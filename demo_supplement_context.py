#!/usr/bin/env python3
"""Demo: user notes/answers are read once before each pipeline step starts."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from tb import pipeline, store, supplements, supplement_context
from tb.task_policy import build_execution_prompt


def show(task):
    values = [
        f"{item['scope']}:{item['kind']}={item['content']}"
        for item in task.get("supplement_context", [])
    ]
    print(f"   step={task['step_id']} status={task['status']} context={values}")


def main():
    with tempfile.TemporaryDirectory() as temp:
        data = Path(temp)
        (data / "config.yaml").write_text("auto_start_workers: false\n")
        plan = pipeline.submit_pipeline({
            "title": "supplement-consumption-demo",
            "steps": [
                {"id": "render", "title": "渲染", "prompt": "渲染结果。"},
                {"id": "publish", "title": "发布", "prompt": "发布结果。"},
            ],
        }, data)
        plan_id = plan["id"]
        channel_dir = data / "supplements" / plan_id

        print("1) 用户在步骤开始前注入一条计划级 note 和一条 publish 专用 note。")
        plan_note = supplements.append(
            channel_dir, plan_id, None, "note", "所有步骤：结果使用蓝色。", status="answered",
        )
        step_note = supplements.append(
            channel_dir, plan_id, "publish", "note", "publish：标题写两行。", status="answered",
        )
        print(f"   note={plan_note['id']} scope=plan")
        print(f"   note={step_note['id']} scope=step:publish")

        print("2) 第一个步骤被认领：执行器在组装 prompt 前读取未消费记录。")
        first = store.claim_next(None, "demo-worker", data)
        show(first)
        print(f"   prompt includes plan note: {'结果使用蓝色' in build_execution_prompt(first)}")
        plan_row = next(row for row in supplements.list(channel_dir, plan_id=plan_id)
                        if row["id"] == plan_note["id"])
        print(f"   plan note before all targets consume: status={plan_row['status']}")

        print("3) 第二个步骤被认领：计划级 note 继续交付，专用 note 只进入 publish。")
        second = store.claim_next(None, "demo-worker", data)
        tasks = {first["step_id"]: first, second["step_id"]: second}
        show(tasks["publish"])
        show(tasks["render"])
        print(f"   publish prompt includes step note: {'标题写两行' in build_execution_prompt(tasks['publish'])}")
        print(f"   render prompt includes step note: {'标题写两行' in build_execution_prompt(tasks['render'])}")

        print("4) 两个目标步骤都已注入后，记录才原子地写入 consumed_at。")
        for row in supplements.list(channel_dir, plan_id=plan_id):
            print(f"   {row['id']} status={row['status']} consumed_at={row['consumed_at']}")

        print("5) 完成两个步骤，再对第一个步骤执行 retry：读取已绑定快照。")
        for task in (first, second):
            store.finish_task(task["id"], "done", data)
            pipeline.on_task_settled(task["id"], data)
        supplements.append(
            channel_dir, plan_id, None, "note", "retry 之后才注入的说明", status="answered",
        )
        store.requeue_task(first["id"], data)
        retry = store.claim_next(None, "demo-worker", data)
        show(retry)
        print(f"   new note absent: {'retry 之后才注入的说明' not in build_execution_prompt(retry)}")

        path = supplement_context.watermark_path(channel_dir)
        watermark = json.loads(path.read_text(encoding="utf-8"))
        entry = watermark["records"][plan_note["id"]]
        print("6) 持久化消费水位：")
        print(f"   file={path.name} schema={watermark['schema_version']} generation={watermark['generation']}")
        print(f"   plan note status={entry['status']} consumed_by={sorted(entry['consumed_by'])}")
        print("结果：每个步骤开始前读取未消费 note/answer，原子更新 consumed_at，重启后不重复注入。")


if __name__ == "__main__":
    main()
