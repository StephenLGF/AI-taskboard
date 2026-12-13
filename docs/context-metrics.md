# 上下文收益记录与可复跑对照

本步骤只记录**可比较的标量事实**，不保存父级摘要正文、prompt、结果或原始错误。历史任务记录仍然可读：缺失指标统一为 `null`。

## 记录位置

任务记录中的 `context_metrics`（`schema_version: 1`）：

```json
{
  "schema_version": 1,
  "injection": {
    "source": "caller_structured",
    "chars": 312,
    "truncated": false
  },
  "execution": {
    "executor": "dsh",
    "model": "deepseek-v4",
    "tool_calls": 7,
    "usage": {
      "input_tokens": 1200,
      "cache_read_tokens": 0,
      "cache_write_tokens": 0,
      "output_tokens": 300,
      "total_tokens": 1500,
      "steps": 4
    }
  },
  "acceptance": {
    "first": {"status": "rejected", "error": "验收命令退出码 1"},
    "final": {"status": "passed", "error": null}
  },
  "duration_seconds": 42.5
}
```

- `injection.source/chars/truncated` 来自 `parent_context_source`、`parent_context_injected_chars`、`parent_context_truncated`；已完成的基线任务没有注入上下文时记为 `chars: 0`。
- `execution.tool_calls`、`usage` 来自执行器返回的 metadata；执行器未提供即为 `null`。
- `acceptance.first` 是自动验收重试前首次尝试的结论，`acceptance.final` 是最终结论；未验收或旧记录为 `null`。
- `duration_seconds = finished_at - started_at`，时间戳不全为 `null`。
- `error` 只保留脱敏后的验收原因（最长 500 字符），不写上下文正文。

写入时机：任务状态迁移时由 `tb/store.py` 重算；Pipeline 在 `on_task_settled` 确定验收结论后再次落盘。读取旧任务时 `tb/plugin_api.py` 会按同一 schema 补出 `null` 字段。

## 自动化验收

```bash
python3 -m unittest tests.test_parent_context_metrics -v
```

该测试在隔离数据目录中让一对“结构化摘要开启/关闭”的模拟委派走真实 Worker 执行、验收命令、任务落盘和报告读取路径，并校验：

- 同一模型下两条任务记录的指标可并排比较；
- 注入来源/字符数、工具调用、token、首次/最终验收、用时均被记录；
- `context_metrics` 中不含父级正文；
- 旧记录缺字段时为 `null`；
- 报告包含样本数与指标，且 `conclusion` 恒为 `null`。

## 后续真实 A/B 命令

每个样本 = 一个完整的代表性委派，两个 cell 必须使用同一模型、同一任务 prompt、同一工作区基线，只改变是否注入结构化摘要。

```bash
export TB_DATA_DIR=/tmp/tb-context-ab/data
export TB_AB_WS=/tmp/tb-context-ab/workspace

# 用产品侧实际的 enqueue 入口派发，title 使用同一 family 前缀；
# with 组附加 --parent-context "$(cat brief.json)"，without 组不附加。
bin/tb enqueue --tier mid --title "ctx-ab::with" \
  --prompt-file task.md --workspace "$TB_AB_WS" \
  --parent-context "$(cat brief.json)"

bin/tb enqueue --tier mid --title "ctx-ab::without" \
  --prompt-file task.md --workspace "$TB_AB_WS"

# 跑完队列（真实执行；不要在其他负载下混跑）
TB_DATA_DIR="$TB_DATA_DIR" bin/tb worker run

# 生成同模型同基线的描述性对照报告
python3 -m tb.context_metrics \
  --data-dir "$TB_DATA_DIR" \
  --model "<与两组任务完全一致的模型名>" \
  --family ctx-ab \
  --json > /tmp/tb-context-ab/report.json
```

约束：

- 每组先积累 **至少 2 个**代表性委派；样本不足时报告只给描述性统计并给出 warning。
- `--model` 必须与执行器记录到 `execution.model` 的值一致；混模型调用会返回错误。
- 报告只输出 `samples`、均值/范围、缺失数和描述性 `delta`，`conclusion` 固定为 `null`；不得据此宣称因果收益。
- 报告基于已完成任务；未完成或缺少 `finished_at` 的任务不进入样本。
- 不重复运行生产任务；先用隔离数据目录和模拟执行验证流程，再按团队审批执行真实委派。
