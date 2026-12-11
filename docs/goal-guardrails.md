# 目标核对、执行日志与中间产物

本说明对应首页对话和目标详情中的目标可见性能力。它只描述现有的只读展示、手动核对和脱敏边界，不新增调度或阻断规则。

## 1. 手动核对一个流水线

在仓库根目录执行：

```text
python3 -m tb pipeline check <ID>
python3 -m tb pipeline check <ID> --json
python3 -m tb pipeline check <ID> --ack --note "目标一致，继续"
```

- 默认输出流水线 ID、目标、状态、checkpoints、drift signals（级别、步骤、说明）以及最近一次 `goal_check`。
- `--json` 输出 `{"drift": ..., "goal_check": ...}`；`drift` 包含 `goal`、`title`、`status`、`summary`、`checkpoints` 和 `signals`。
- `--ack` 才会写入核对记录，并回显 `acknowledged at <时间>`；`--note` 可选，最长 200 字，未提供时记录空字符串。
- 未使用 `--ack` 时，`--note` 不会落盘。未知流水线 ID 返回退出码 1，并在 stderr 输出 `pipeline not found: <ID>`。
- 核对记录只有 `at`、`note`、`status`、`signals` 四个字段；重复核对覆盖上一条记录。

核对是人工确认动作，不是验收命令：**不阻断**后续步骤、门禁或下游任务，也不会把 failed/rejected/waiting 步骤改成 done。目标核对只记录当时的漂移信号和状态，供后续追溯。

## 2. 首页对话展示的范围与长度上限

首页只在计划已经关联 Pipeline 时显示「交付产物」和「目标核对」两块内容；普通任务或尚未生成 Pipeline 的计划不显示这两块。

| 展示项 | 范围 | 上限 |
| --- | --- | --- |
| 交付产物步骤 | 只取 `status=done` 且有 Pipeline 的步骤 | API 最多 20 个步骤；首页最多显示 6 个，超出显示「还有 N 项」 |
| 每步文件 | 只读 API 规范化的 `path` 和 `size` | 每步最多 20 个文件；不读取工作区文件内容 |
| 变更统计 | `changes.counts` 的新增/修改/删除计数 | 计数完整显示；各变更路径列表在 API 侧最多 20 条，首页只显示计数 |
| 目标偏离信号 | 只显示 `warning`、`critical`，critical 排在前面 | API 最多 50 条信号，单条消息最多 200 字；首页摘要再截到 160 字 |
| 最近核对 | 最新一条 `goal_check` 的时间和 note | note 最多 200 字 |
| 阻塞步骤摘要 | 失败、拒绝、取消、等待输入等 | API 最多 5 条（门禁失败时为 4 条加门禁），错误摘要 200 字 |

首页的「标记已核对」按钮等价于调用 `pipeline_check` 的 `ack=true`。按钮成功后只提示“已记录核对，不会阻断流水线”，不会触发重跑、复核或放行。

## 3. 任务详情展示的范围与长度上限

「执行情况」和「中间产物」只在任务关联到现存 Pipeline 步骤（`step`）时出现。没有关联步骤时，任务详情仍显示原有任务字段，但不会凭空生成这两个区块。

### 执行日志

- 优先读取当前 `attempt_id` 对应的 `<attempt>.events.jsonl`；当前尝试文件不存在时，回退到任务运行目录中最新的事件文件。
- 读取全部可解析的 JSONL 事件用于统计事件类型、事件数和工具调用数；无法解析的行直接跳过。
- API 默认返回最近 20 条事件；界面再收窄为最近 10 条，并显示未展示数量。
- 单条事件摘要最多 200 字，超过即标记截断；`stderr_tail` 最多保留末尾 4000 字。
- 日志目录或文件缺失、尝试 ID 为空、文件损坏时返回 `found=false`，界面显示「没有执行日志」，不会让任务详情整体失败。
- 界面只渲染脱敏后的 `summary`，不把原始事件对象逐条铺开。

### 中间产物

- 数据来自 Pipeline 步骤快照的 `files`、`changes`、`artifact`、`deliverables`；只读声明信息，不读取本地文件内容。
- 文件、每种变更路径在详情界面各最多显示 10 条，超出显示剩余数量；变更计数取计数与路径数的较大值。
- 兼容 `created/changed/removed` 等旧变更字段别名。
- `prompt`、临时字段和敏感命名键不会进入步骤快照；任务自身的既有字段仍按原有任务详情范围展示。

## 4. 脱敏边界

- API 的公开化入口会递归移除以下划线开头的内部字段，以及 `password`、`secret`、`token`、`api_key`、`authorization`、`cookie` 等敏感命名键的值。
- 执行日志摘要先按敏感键名脱敏，再对自由文本清理 `Bearer`、`token=...`、URL 内嵌密码、私钥块以及 `sk-*`、`ghp_*`、`xoxb-*`、`AKIA*`、`AIza*`、JWT 等常见令牌形态；`stderr_tail` 走同一文本脱敏。
- 展示层不读取工作区文件内容，也不把完整执行日志、完整 prompt 或任意任务元数据拼进新接口字段。
- 任务详情 API 的 `execution.events` 仍保留原始事件对象供诊断，调用方不应把它当作脱敏数据；控制台只渲染其中的 `summary` 和 `stderr_tail`。
- 脱敏是展示层的尽力而为，不是对所有编码、压缩或自定义格式的完整 DLP。磁盘上的原始执行日志仍可能包含执行器写入的敏感内容，需按既有日志权限保护。
- `tb pipeline check --note` 的文本会原样写入 Pipeline JSON；不要在 note 中填写密钥、令牌或凭证。控制台也不会对 note 再做额外脱敏。

## 5. 只记录不阻断的语义

- 漂移信号是诊断信息，不是任务状态机的一部分；`critical` 只影响显示排序和颜色，不会自动取消、重试或阻塞步骤。
- 核对记录写在 Pipeline 的旁路字段 `goal_check` 上，不改变 `steps`、`status`、`gate`、任务队列和 worker 调度。
- 首页「标记已核对」与 `tb pipeline check <ID> --ack` 走同一个 `record_goal_check`，不会调用 `pipeline_retry`、`step_review` 或验收命令。
- 真正决定流水线能否继续的仍是既有步骤状态和收尾验收；核对记录只回答“谁在什么状态下确认过目标”。
- 即使存在 critical 信号，手动 check 命令在成功读取流水线时仍返回 0；需要机器判断时应读取 `--json` 的 `drift.signals`。

## 6. 旧流水线与缺失数据兼容

- 旧 Pipeline 没有 `goal_check` 时，首页显示「尚未核对」，检查命令显示 `(none)`；首次 `--ack` 直接补上该旁路字段，不需要迁移步骤或改写旧计划。
- 目标为空时依次回退到 `plan.goal`、关联任务的 `plan.goal`，仍为空则显示 `-` 或空字符串。
- 旧步骤没有 `mode` 时，从关联任务或旧 prompt 前缀推断 read/write；无法推断时跳过依赖 mode 的信号，而不是报错。
- 缺少完成时间时 checkpoint 的 `completed_at` 为 `null`；缺少 checkpoints、signals 或 outputs 时按空列表展示。
- 旧变更记录没有 `counts` 时，用路径列表长度补齐计数；首页 API 同时接受 `added/modified/deleted`，任务详情额外接受 `created/changed/removed`。
- 旧任务没有 `pipeline_id` 或 `step_id` 时，任务详情不显示执行/产物区块；步骤关联的 Pipeline 文件缺失或 JSON 损坏时，`step` 返回 `null`，执行信息仍尽力读取。
- 旧日志没有当前 attempt 文件时回退到最新文件；完全没有日志时显示空状态，不影响旧任务打开详情。

## 7. 收尾验收

在仓库根目录运行：

```text
python3 orchestration/goal_visibility_acceptance.py
```

脚本会逐个加载以下测试模块，任一失败即退出码 1：

```text
tests.test_drift
tests.test_runlog
tests.test_task_detail_api
tests.test_plan_outputs_api
tests.test_plan_timeline_ui
tests.test_task_detail_ui
tests.test_pipeline_check_cli
tests.test_plugin_api
tests.test_home_conversations
```

随后，环境中有 `node` 时执行 `node --check dsh-plugin/client.js`；没有 `node` 时打印跳过且不改变退出码。最后检查本文件存在，并包含「目标核对」「执行日志」「中间产物」「不阻断」四个标记。
