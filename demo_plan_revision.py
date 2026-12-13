"""Demo: one supplement merges two remaining steps instead of rewriting the plan."""

from __future__ import annotations

import json
import tempfile
from copy import deepcopy
from pathlib import Path

from tb import supplements
from tb.config import DEFAULT_CONFIG, save_config
from tb.pipeline import format_pipeline, load_pipeline, on_task_settled, submit_pipeline
from tb.plan_revision import format_context, format_revision, revise_pipeline, revision_context
from tb.store import claim_next, finish_task


def step(step_id, needs, mode, queue, prompt):
    return {
        "id": step_id,
        "title": step_id,
        "prompt": prompt,
        "queue": queue,
        "needs": needs,
        "mode": mode,
        "accept": {"type": "fields", "fields": ["summary"]},
    }


def settle(data: Path, pipeline_id: str, step_id: str) -> None:
    current = next(item for item in load_pipeline(pipeline_id, data)["steps"] if item["id"] == step_id)
    claimed = claim_next(current["queue"], "demo", data)
    assert claimed is not None and claimed["id"] == current["task_id"]
    finish_task(claimed["id"], '{"summary":"done"}', data, attempt_id=claimed["attempt_id"])
    on_task_settled(claimed["id"], data)


def main() -> None:
    root = Path(tempfile.mkdtemp(prefix="tb-revision-demo-"))
    data = root / "data"
    workspace = root / "workspace"
    workspace.mkdir()
    (workspace / "README.md").write_text("demo\n", encoding="utf-8")

    config = deepcopy(DEFAULT_CONFIG)
    config["auto_start_workers"] = False
    save_config(config, data / "config.yaml")

    steps = [
        step("scan", [], "read", "low", "只读任务；不要修改文件或外部状态。扫描现有说明。"),
        step("patch", ["scan"], "write", "mid", "仅在获准的工作目录和下述范围内操作。修改安装脚本。"),
        step("docs-mac", ["patch"], "write", "low", "仅在获准的工作目录和下述范围内操作。编写 macOS 说明。"),
        step("docs-linux", ["docs-mac"], "write", "low", "仅在获准的工作目录和下述范围内操作。编写 Linux 说明。"),
        step("verify", ["docs-linux"], "read", "low", "只读任务；不要修改文件或外部状态。核对说明。"),
    ]
    pipeline = submit_pipeline({"title": "安装脚本与说明", "workspace": str(workspace), "steps": steps}, data)
    print(f"1) 基线计划 {pipeline['id']}：{len(steps)} 步")
    print(format_pipeline(pipeline, data))

    settle(data, pipeline["id"], "scan")
    settle(data, pipeline["id"], "patch")
    print("\n2) scan、patch 已完成；docs-mac、docs-linux 尚未开始")

    supplements.append(
        data / "supplements" / pipeline["id"],
        pipeline["id"],
        step_id=None,
        kind="note",
        content="请不要把 macOS 和 Linux 拆成两节：合并成一份跨平台安装说明，并只保留一份验收。",
        status="answered",
        id="sup-merge-docs",
    )
    print("\n3) 用户补充信息：合并 macOS 与 Linux 两节")

    context = revision_context(pipeline["id"], data)
    print("\n" + format_context(context))

    # Refuse to delete a completed step before showing the accepted revision.
    bad = {
        "reason": "错误候选：删除已完成步骤",
        "base_revision": 0,
        "steps": [item for item in steps if item["id"] != "scan"],
    }
    try:
        revise_pipeline(pipeline["id"], bad, data, apply=True)
    except ValueError as exc:
        print(f"\n4) 护栏拒绝删除已完成步骤：{exc}")

    candidate = {
        "reason": "补充信息要求合并两节说明",
        "base_revision": 0,
        "merges": [{
            "from": ["docs-mac", "docs-linux"],
            "into": "docs",
            "reason": "两节合并为一份跨平台说明",
        }],
        "steps": [
            {"id": "scan"},
            {"id": "patch"},
            {
                "id": "docs",
                "title": "跨平台安装说明",
                "prompt": "仅在获准的工作目录和下述范围内操作。合并 macOS 与 Linux 差异，写一份跨平台安装说明。",
                "queue": "mid",
                "needs": ["scan", "patch"],
                "mode": "write",
                "accept": {"type": "fields", "fields": ["summary"]},
            },
            {"id": "verify", "needs": ["scan", "patch", "docs"]},
        ],
    }
    result = revise_pipeline(pipeline["id"], candidate, data, apply=True)
    print("\n5) 应用修订：")
    print(format_revision(result))
    print("\n6) 修订后的计划：")
    print(format_pipeline(load_pipeline(pipeline["id"], data), data))
    print("\n7) 修订记录：")
    print(json.dumps({
        "revision": result["revision"],
        "base_revision": result["base_revision"],
        "protected": result["protected"],
        "diff": result["diff"],
        "artifact": result["artifact"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
