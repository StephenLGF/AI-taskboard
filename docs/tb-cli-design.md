# TB CLI 单队列设计（v2）

> 状态：定稿，作为 TB CLI、任务存储、Worker 配置与插件契约的唯一规范源。
> 适用范围：`tb` 命令、`~/.tb/` 数据目录、Pipeline/Plan 字段、`tb api` 与 DSH 控制台插件。
> 版本：v2。CLI、存储与插件 API 按 v2 硬切；规划/流水线输入保留唯一的 `queue` 档位别名（见第 9 章）。

---

## 1. 定位、范围与术语

### 1.1 TB 只统一任务交接

TB 只统一任务交接，不统一 Agent 怎么执行、怎么使用工具、怎么回复。一个任务被创建、认领、执行、提交产物并通过验收，TB 的职责就结束；具体推理过程、工具调用、上下文管理和最终回复格式由执行 Agent 自行决定。

因此本设计把边界钉在以下四件事上：

1. **任务描述**：目标、工作目录、允许修改的范围、依赖、产物位置、验收条件。
2. **任务流转**：单队列、按到达顺序认领、原子状态迁移、Attempt 校验。
3. **独立验收**：执行结束不等于验收通过；有验收条件时以验收结果决定 `done` 还是 `failed`。
4. **交接产物**：大产物落文件，任务只保存路径和摘要，下游按需读取。

TB 不提供全局回复格式，不为某一种 Agent 单独做结构化结果接口，也不复制 DSH 内部的任务板或子 Agent 编排。

### 1.2 本文覆盖的范围

本文是以下内容的唯一规范源：

- `tb` 的最终命令表、参数、默认值、输出与退出码。
- 任务 JSON 字段、状态机、`tier` 语义与执行快照。
- `~/.tb/` 的目录布局、路径函数、原子迁移与计数语义。
- 单 Worker 的并发模型、配置结构、自动启动与失败语义。
- 规划（plan）与流水线（pipeline）的字段、输入别名与产物传递。
- 旧数据迁移和旧命令迁移表。
- 插件 API v2 的 action、响应形状、前端字段映射与错误码。

README、DESIGN、AGENTS、插件文档只保留快速开始和摘要，并链接到本文；它们不再各自维护命令表。

### 1.3 非目标

- Agent 执行协议、模型提示词、工具权限模型。
- DSH 模型目录、Provider 发现、模型能力路由。
- 控制台视觉设计、页面布局与动效。
- Lease、心跳续租、分布式重试调度器。
- 跨机器队列、多租户、远程鉴权与配额。
- 对旧命令提供透明 shim，或对旧字段做双读双写。

### 1.4 术语

| 术语 | 定义 |
| --- | --- |
| **Task（任务）** | 一次可独立验收的交接单元，落盘为 `tasks/<status>/<task_id>.json`。 |
| **queue（队列）** | 唯一的物理任务队列，即 `~/.tb/tasks/<status>/` 这套目录。它不按 high/mid/low 分片，也不表示优先级。 |
| **tier（档位）** | `high`、`mid`、`low` 三选一的模型档位，只决定任务执行时读取哪套模型路由。 |
| **Worker** | 一个进程加 `worker.concurrency` 个并发槽；所有档位的任务共用这些槽。 |
| **Attempt** | 一次认领产生的执行尝试，由 `attempt_id` 标识；迟到结果按 Attempt 拒绝。 |
| **Plan（规划）** | 先以 `tier=high` 运行规划任务，验收通过后把规划结果编译成 Pipeline。 |
| **Pipeline（流水线）** | 带依赖关系的步骤图；每个步骤有自己的 `tier`，通过后放行下游。 |
| **Factory（工厂）** | 已删除的产品概念，只在迁移章节作为历史数据出现。 |
| **`queue` 别名** | 仅指规划/流水线输入文档中的档位字段别名，语义等于 `tier`，不是第二条队列。 |

high/mid/low 是模型档位不是队列或优先级。`tier` 只负责选择模型路由，不参与领取排序，也不构成 priority。

### 1.5 六条硬性不变量

- **I1** 一个任务文件在 `pending`、`running`、`done`、`failed`、`canceled` 中恰好出现一次。
- **I2** `task.status` 必须与所在目录名一致。
- **I3** `task.tier` 必须是 `high`、`mid`、`low` 之一；新任务禁止出现 `queue` 字段。
- **I4** 领取顺序只按 `created_at`、`id` 排序，`tier` 不参与排序。
- **I5** 任何新代码路径都不得创建 `queues/` 或 `factories/` 目录。
- **I6** 插件契约只暴露 v2 字段；旧字段请求以 `LEGACY_FIELD` 拒绝。

### 1.6 版本策略

- **CLI 硬切**：旧位置参数（`tb enqueue mid ...` 等）不静默解释为 `--tier`，统一退出码 2。
- **存储硬切**：只写 `tasks/<status>/`，不再读取 `queues/`；旧布局必须先迁移。
- **插件硬切**：Host 与 Client 同版本发布，只返回 `worker`、`tiers`、`tasks`、`tasks_by_tier` 等 v2 字段。
- **唯一对外的字段软边界**：规划 JSON 与 `tb pipeline submit` 文档继续接受 `queue` 作为 `tier` 的别名，读入后立即归一化；落盘和输出只产生 `tier`。迁移期内部关键字别名见 14.3。

---

## 2. 设计决策摘要（ADR）

### 2.1 决策表

| ID | 主题 | 决策 | 理由 |
| --- | --- | --- | --- |
| D1 | 队列模型 | 单队列：`~/.tb/tasks/<status>/`，取消 high/mid/low 三层物理目录。 | 旧 `queues/` 同时承担优先级、目录分片、Worker 维度和插件分桶，是全部硬阻塞的根因；逻辑领取本来就应按到达顺序。 |
| D2 | 任务字段 | `task.queue` 改名为 `task.tier`；取值 `high/mid/low`，默认 `mid`。 | high/mid/low 的真实语义是模型档位，不是队列；改名让存储、API、UI 共用同一词汇。 |
| D3 | Worker 模型 | 一个 Worker 进程 + `worker.concurrency` 个并发槽；每个任务按自身 `tier` 读取 `tiers.<tier>`。 | 不再需要三个按档位运行的 Worker 进程；档位只影响执行时选哪套模型路由。 |
| D4 | Factory | 删除 `tb factory add/run/list`、`tb list factory`、`~/.tb/factories`、`tb/factory.py` 与全部文档入口。 | Factory 只是 CLI + 本地 JSON，没有插件 API、没有测试覆盖，也没有独立调度语义；模板场景用 `tb enqueue` 直接覆盖。 |
| D5 | 插件契约 | `orchestration/plugin-contract.json` 升到 version 2：`worker` 单对象、`tiers` 映射、`tasks_by_tier`、`counts.task_status/by_tier`。 | 旧 `workers` 三档映射与 `tasks_by_queue` 是测试硬断言，也是控制台三份 Worker 表单、三张档位 card 的数据源。 |
| D6 | 迁移策略 | 显式 `tb migrate` 一次性迁移；检测到旧布局时除 `help/version/migrate` 外的命令退出码 3。 | 双读双写会让 queue/tier 长期并存；先备份、再迁移、可回滚更适合本地单用户工具。 |
| D7 | 档位语义 | `tier` 不是优先级、不做隐式降级；失败按 `failed` 处理，重试时显式指定目标 `tier`。 | 自动 high→mid→low 降级会违背调用方对模型档位的明确选择。 |
| D8 | 文档结构 | 本文为规范源；README、DESIGN、AGENTS、插件文档改为摘要 + 链接。 | 审计发现大量重复/过期表述，单一事实源才能避免再次漂移。 |

### 2.2 与上游审计的对应关系

| 审计结论 | 本设计的处理 |
| --- | --- |
| 三套物理队列与三份 Worker 状态导致重复、空目录和启动歧义。 | D1 + D3：单目录、单 Worker 状态、单日志。 |
| `queue` 字段在 CLI、存储、API、前端四处含义漂移。 | D2：统一改名 `tier`，只在规划/流水线输入保留窄别名。 |
| Factory 无测试、无插件消费方、无独立调度语义。 | D4：整体删除，迁移只归档。 |
| 旧契约的 `workers` 映射和 `tasks_by_queue` 是测试/控制台硬依赖。 | D5：一次性升到 v2，Host 与 Client 同步改。 |
| 文档中命令表、目录树、字段名多处过期。 | D8：本文唯一规范，其他文档只链接。 |

### 2.3 被否决的方案

- 保留 `queues/`，只把 `--queue` 改叫 `--tier`：存储、计数和 Worker 仍按队列分片。
- 保留 `task.queue`，同时新增 `task.tier`：双字段会长期不一致。
- 保留 Factory 作为兼容入口：没有测试和插件消费方，维护成本大于价值。
- 把 Worker 拆成三个按档位运行的进程：与单队列、单 Worker 的目标冲突。
- 自动把 high 失败任务降级到 mid：会让 `tier` 变成建议值而不是契约。
- 对旧命令提供透明 shim：用户会误以为旧语法仍然有效，状态与文档继续漂移。

---

## 3. 任务数据模型

### 3.1 Task 字段表

任务是一个 JSON 对象，至少包含以下字段：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 总是 | `tb-YYYYMMDD-HHMMSS-xxxxxx`；目录内唯一，跨状态唯一。 |
| `tier` | enum(`high\|mid\|low`) | 总是 | 原 `queue` 字段改名；默认 `mid`；运行中不可变。 |
| `title` | string | 总是 | 非空、单行。 |
| `prompt` | string | 总是 | 非空；作者填写部分最多 4000 字符。 |
| `status` | enum | 总是 | `pending\|running\|done\|failed\|canceled`；必须与所在目录一致。 |
| `created_at` | ISO8601 string | 总是 | 带时区；领取排序的第一键。 |
| `updated_at` | ISO8601 string | 总是 | 每次状态迁移更新。 |
| `workspace` | absolute path | 总是 | 入队时的 cwd 或 `--workspace`。 |
| `worker` | string \| null | 可选 | 认领者名称；外部 Agent 使用 `--agent` 的值。 |
| `attempt_id` | string \| null | 可选 | 每次认领生成的新 ID。 |
| `started_at` | ISO8601 \| null | 可选 | 进入 `running` 时写入。 |
| `finished_at` | ISO8601 \| null | 可选 | 进入 `done/failed/canceled` 时写入。 |
| `result` | string \| null | 可选 | 验收输入文本。 |
| `error` | string \| null | 可选 | 失败或验收错误。 |
| `artifact` | string \| null | 可选 | 产物位置自由文本。 |
| `accept` | object | 总是 | 默认 `{"type":"text"}`；类型 `text\|contains\|fields\|command`。 |
| `manual` | boolean | 总是 | 默认 `false`；`true` 时 Worker 不自动认领，外部 Agent 仍可 `tb claim`。 |
| `timeout_seconds` | number \| null | 可选 | 执行超时。 |
| `pipeline_id` | string \| null | 可选 | Pipeline 任务关联。 |
| `step_id` | string \| null | 可选 | Pipeline 步骤关联。 |
| `plan` | object \| null | 可选 | 规划状态；规划任务 `tier` 固定 `high`。 |
| `acceptance` | object \| null | 可选 | 最近一次验收结果。 |
| `execution` | object \| null | 可选 | 不可变执行快照；含 `tier`，不含 `queue`/`priority`。 |

### 3.2 被删除的字段

queue→tier 字段迁移：旧任务上的 `task.queue` 值写入 `task.tier`，随后删除 `queue` 字段。

| 旧字段 | 处置 |
| --- | --- |
| `task.queue` | 迁移时把旧队列目录名写入 `task.tier`，然后删除该字段。新任务不再写。 |
| `priority` | 删除。`tier` 不是优先级，`PRIORITIES` 常量一并删除。 |

### 3.3 状态机

| 从 | 到 | 触发 | 副作用 |
| --- | --- | --- | --- |
| `pending` | `running` | `tb claim` / Worker 领取 | 写 `worker`、`attempt_id`、`started_at`，移动文件到 `tasks/running/`。 |
| `running` | `done` | `tb submit` 且验收通过 | 写 `result`、`artifact`、`finished_at`，移动文件到 `tasks/done/`。 |
| `running` | `failed` | 验收失败或 `tb fail` | 写 `error`、`finished_at`，移动文件到 `tasks/failed/`。 |
| `pending\|running` | `canceled` | `tb cancel` | 写 `finished_at`，移动文件到 `tasks/canceled/`；迟到提交被拒绝。 |
| `done\|failed\|canceled` | `pending` | `task_retry` / `pipeline_retry` | 清空执行字段，允许修改 `tier`，移动文件回 `tasks/pending/`。 |

### 3.4 校验、默认值与不变量

- `create_task` 强制写入 `tier`；缺省为 `mid`。
- 读取端不静默猜测 `tier`；缺 `tier` 的任务视为损坏，在 `tb status` 或迁移诊断中报告。
- `status` 由所在目录决定；读取时发现两者不一致，按损坏处理。
- `tier` 只在 `retry` 时允许修改；`running` 任务的 `tier` 不可变。
- 状态迁移保留未知扩展字段，但不保留 `queue`。
- `prompt` 超长、`title` 为空、`accept` 非法、`tier` 非枚举值均在使用层拒绝，退出码 2。
- `created_at` 必须带时区；排序时解析为时间戳，不能只做字符串比较。
- `workspace` 必须绝对化；相对路径在入口处解析为绝对路径。

### 3.5 execution 快照

任务进入执行时写入不可变快照，字段固定为：

```
tier, provider, model, executor, profile, base_url,
dsh_command, dsh_profile, dsh_provider, dsh_timeout_seconds,
resources, retry, timeout_seconds
```

快照用于复现“当时用了哪套模型路由”，不随当前配置变化；重试生成新快照。快照中禁止出现 `queue`、`priority`。

---

## 4. 单队列存储

### 4.1 目标目录树

```
$TB_DATA_DIR/（默认 ~/.tb/）
├── config.yaml
├── .lock
├── tasks/
│   ├── pending/<task_id>.json
│   ├── running/<task_id>.json
│   ├── done/<task_id>.json
│   ├── failed/<task_id>.json
│   └── canceled/<task_id>.json
├── workers/
│   ├── worker.state.json
│   └── worker.pid
├── logs/
│   └── worker.log
├── pipelines/<pipeline_id>.json
├── artifacts/<pipeline_id>/<step_id>.txt
├── runs/<task_id>/<attempt_id>.events.jsonl
├── runs/<task_id>/<attempt_id>.stderr.log
├── runs/<task_id>/runtime.json
├── attachments/
├── backups/pre-single-queue-<UTC>/
└── migration.json
```

### 4.2 路径与查找语义

| 路径 | 说明 |
| --- | --- |
| `tasks/<status>/<task_id>.json` | 唯一的任务存储路径；没有 tier 层级。 |
| `workers/worker.state.json` | 单个 Worker 的运行状态，含 `current_tasks` 数组。 |
| `workers/worker.pid` | 单个 Worker PID。 |
| `logs/worker.log` | 单个 Worker 日志；不再有 `worker-high/mid/low.log`。 |
| `pipelines/<pipeline_id>.json` | 步骤字段为 `tier`。 |
| `artifacts/<pipeline_id>/<step_id>.txt` | 超过 1000 字符的上游产物全文。 |
| `runs/<task_id>/` | 每次 Attempt 的事件、stderr 和运行时信息。 |

**任务只有一条队列**，因此：

- `find_task(id)` 依次扫描 5 个 status 目录，共 5 次路径检查，不做 tier 目录遍历。
- `iter_tasks(status=None, tier=None)` 先遍历 status 目录，再按 `task.tier` 过滤；status 目录是权威来源。
- 任何查询都不以 tier 作为路径片段；tier 只在任务对象上过滤。
- 计数在一次遍历中完成，避免为了三个档位各扫一遍目录。

### 4.3 计数形状

```json
{
  "task_status": {"pending": 0, "running": 0, "done": 0, "failed": 0, "canceled": 0},
  "by_tier": {
    "high": {"pending": 0, "running": 0, "done": 0, "failed": 0, "canceled": 0},
    "mid":  {"pending": 0, "running": 0, "done": 0, "failed": 0, "canceled": 0},
    "low":  {"pending": 0, "running": 0, "done": 0, "failed": 0, "canceled": 0}
  }
}
```

`by_tier` 只是同一批任务的分组统计，不是三份队列。

### 4.4 原子性

- 所有状态迁移、认领和迁移操作都在同一把 `$TB_DATA_DIR/.lock` 文件锁内完成。
- 迁移采用“先写新路径临时文件，`os.replace` 原子落位，再删除旧文件”的顺序。
- 锁内先校验 `attempt_id` 与当前状态，再执行写入；不匹配的迟到结果直接拒绝。
- 崩溃恢复时，启动诊断检查重复 ID、非法 JSON、status 与目录不一致；发现即报告，不静默合并。
- 临时文件必须与目标同目录，避免跨文件系统 `os.replace` 失败。

### 4.5 被删除的路径

以下路径在迁移后不存在，也不允许新代码创建：

- 旧的按档位/状态分片的物理队列目录：迁移后不存在，也不再允许创建。
- `factories/*.json`：仅归档到备份，不导入。
- `workers/<tier>.state.json` 与 `workers/<tier>.pid`：归档并删除。
- `logs/worker-<tier>.log`：归档；新 Worker 只写 `logs/worker.log`。

---

## 5. CLI 命令面

### 5.1 设计原则

1. 位置参数只保留实体：`GOAL`、`FILE`、`TASK_ID`、`PIPELINE_ID`；所有档位选择一律用 `--tier`。
2. 不再有以 `high|mid|low` 为位置参数的旧语法；旧写法退出码 2，并打印可直接复制的新命令。
3. `tb enqueue` 与 Pipeline step 的 `tier` 默认 `mid`；`tb plan submit` 固定 `high`，不暴露 `--tier`。
4. 文本输出与 `--json` 输出分离；摘要不包含 `prompt`、`workspace`、`result`。
5. `task_retry`、`pipeline_retry` 仍为 API-only，不新增 CLI 子命令。
6. 任务（task）不设 `tb task` 父命令；任务动词直接挂在 `tb` 下，`tb queue` 是任务组内的单队列时间线。

### 5.2 最终命令表

命令面由 **plan / pipeline / task / worker / config / setup** 六组构成，另有 `migrate`、`api` 与帮助命令。命令面 plan/pipeline/task/worker/config/setup 的具体命令如下。

#### plan

| 命令 | 参数 | 行为 |
| --- | --- | --- |
| `tb plan submit GOAL... [--workspace DIR]` | `GOAL` 必填；`--workspace` 可选 | 创建 `tier=high` 的规划任务；规划验收通过后生成 Pipeline。 |
| `tb plan list [--json]` | `--json` 可选 | 列出最近规划目标及状态。 |
| `tb plan show TASK_ID [--json]` | `TASK_ID` 必填 | 显示单个规划任务；已生成 Pipeline 时同时打印完整步骤图，`--json` 返回 `pipeline`。 |

#### pipeline

| 命令 | 参数 | 行为 |
| --- | --- | --- |
| `tb pipeline submit FILE` | `FILE` 必填 | 直接提交步骤图，跳过规划；步骤字段 `queue` 作为 `tier` 别名读入。 |
| `tb pipeline list` | 无 | 列出 Pipeline。 |
| `tb pipeline show ID [--json]` | `ID` 必填 | 显示 Pipeline 与步骤状态。 |
| `tb pipeline pause ID [--note TEXT]` | `ID` 必填 | 标记 `pause` 并撤销尚未认领的任务；运行中的 attempt 结算后进入 `paused`，暂停期间可补充证据并 `tb plan revise`。 |
| `tb pipeline resume ID` | `ID` 必填 | 解除暂停、重新入队等待步骤，并继续等待中的任务。 |

#### task

| 命令 | 参数 | 行为 |
| --- | --- | --- |
| `tb enqueue --title TITLE --prompt PROMPT [--file FILE] [--tier high\|mid\|low] [--workspace DIR] [--timeout SECONDS] [--manual] [--accept-command COMMAND]` | `--title` 必填；`--prompt` 或 `--file` 至少一个；`--tier` 默认 `mid`；`--manual` 不自动拉起 Worker | 原子写入 `tasks/pending/`；文本输出 `enqueued <id> on <tier>`。 |
| `tb available [--tier high\|mid\|low] [--json]` | `--tier` 可选过滤；`--json` 可选 | 只读列出 pending；默认全部 tier。 |
| `tb claim [--tier high\|mid\|low] --agent NAME [--json]` | `--agent` 必填；`--tier` 可选过滤 | 原子 `pending→running`；无任务退出码 1，`--json` 输出 `null`。 |
| `tb submit TASK_ID --attempt ATTEMPT_ID --artifact LOCATION [--result TEXT \| --result-file FILE]` | `TASK_ID/ATTEMPT/ARTIFACT` 必填；`result` 与 `result-file` 互斥 | 保存产物位置并执行验收；通过才 `done`。 |
| `tb fail TASK_ID --attempt ATTEMPT_ID --error TEXT` | 全部必填 | 显式失败当前 Attempt。 |
| `tb status` | 无 | 显示单队列状态、按 tier 分桶计数、单 Worker 与进行中任务。 |
| `tb watch` | 无 | 1 秒刷新的 `status` 视图。 |
| `tb queue [--tier high\|mid\|low] [--status STATUS] [--limit N] [--since DURATION] [--all] [--once]` | `--limit` 为全局条数；`--since` 默认 `10m`；`--all` 与 `--since` 互斥 | 单列按 `running→pending→已结束` 排序；`--tier` 过滤；不再按三档并排。 |
| `tb list [worker\|queue] [--once]` | 默认 `all`；`--once` 单次输出 | `worker` 视图为单 Worker；`queue` 视图为单队列状态计数 + tier 分桶。 |
| `tb logs [TASK_ID]` | `TASK_ID` 可选 | 带 ID 显示任务详情；不带 ID 显示 `logs/worker.log` 末尾。 |
| `tb cancel TASK_ID` | `TASK_ID` 必填 | 标记 `canceled` 并终止对应执行。 |

#### worker

| 命令 | 参数 | 行为 |
| --- | --- | --- |
| `tb worker start\|stop\|restart` | 无 tier 参数 | 操作唯一的 Worker。 |
| `tb worker run` | 内部命令；无参数 | 前台运行单 Worker 循环；带 tier 参数退出码 2。 |

#### config

| 命令 | 参数 | 行为 |
| --- | --- | --- |
| `tb config show` | 无 | 脱敏显示配置；密钥只显示“已设置/未设置”。 |
| `tb config set KEY VALUE` | `KEY` 使用 `worker.*`、`tiers.<tier>.*` 或顶层运行时键 | 写入配置；旧 `workers.*` 报错并提示改用 `tiers.*`。 |

#### setup

| 命令 | 参数 | 行为 |
| --- | --- | --- |
| `tb setup` | 无 | 配置单 Worker 的并发与 high/mid/low 三套模型路由。 |

#### 辅助命令

| 命令 | 参数 | 行为 |
| --- | --- | --- |
| `tb api` | stdin 一个 JSON 请求；stdout 一个 JSON envelope | 插件 Host 的唯一入口；字段按契约 v2。 |
| `tb migrate [--apply] [--json]` | 默认 dry-run；`--apply` 执行写入；`--json` 输出报告 | 检测、备份并迁移旧 queues/factories/config。 |
| `tb help` / `-h` / `--help` | 无 | 打印 v2 USAGE。 |
| `tb -V` / `--version` | 无 | 打印版本。 |

### 5.3 已删除命令

| 旧命令 | 替代 |
| --- | --- |
| `tb factory add --id ID --title TITLE --prompt PROMPT [--queue high\|mid\|low]` | `tb enqueue --title TITLE --prompt PROMPT [--tier high\|mid\|low]` |
| `tb factory run ID` | 无直接替代；需要时用 `tb enqueue` 重新创建任务。 |
| `tb factory list` / `tb factory` | 无。 |
| `tb list factory` / `tb list factories` / `tb list 任务工厂` | `tb list queue`。 |
| `tb worker setup\|init\|config` | `tb setup`。 |
| `tb config setup\|init` | `tb setup`。 |

### 5.4 退出码

| 码 | 含义 |
| --- | --- |
| `0` | 成功；`tb migrate` 的 dry-run 也返回 0。 |
| `1` | 领域失败：无可用任务、验收拒绝、状态冲突、迁移中止。 |
| `2` | 用法错误、未知命令、已删除命令、旧位置参数、非法字段。 |
| `3` | 检测到旧布局或契约 v1 数据；必须先运行 `tb migrate --apply`。 |

### 5.5 输出约定

- `claim` 文本输出包含 `tier: high|mid|low`，不再输出 `queue:`。
- `available` 行格式为 `<id> [<tier>] <title>`。
- `status` 的 tier 分桶只展示计数，不把 tier 写成队列。
- 所有 `--json` 输出保持单一 JSON 值，不混入日志或进度文本。
- 默认摘要不输出 `prompt`、`workspace`、`result` 全文；需要详情用 `tb logs TASK_ID`。
- 错误信息写到 stderr；成功数据写到 stdout。
- 退出码与文本/JSON 输出必须稳定，便于脚本和插件消费。

### 5.6 典型用法

```bash
# 创建任务，默认 mid 档
tb enqueue --title "修复失败测试" --prompt "复现并修复 tests/test_x.py::test_y" \
  --workspace "$PWD" --tier mid --accept-command "PYTHONPATH=. python3 -m unittest tests.test_x"

# 外部 Agent 只领 high 档，且仍是该档内最早到达的任务
tb claim --tier high --agent codex

# 提交产物位置；验收通过才 done
tb submit tb-20261208-120000-abcd12 \
  --attempt <attempt_id> --artifact /path/to/patch.diff --result-file /path/to/summary.md

# 单队列状态；tier 只是分桶计数
tb status
```

---

## 6. 单队列语义与认领顺序

### 6.1 一条物理队列

**任务只有一条队列**：所有任务只按 `status` 分目录，不按 `tier` 分目录。逻辑上不存在“high 队列”“mid 队列”“low 队列”，也不存在三个 Worker 各自消费一条队列。`high/mid/low` 是模型档位不是队列或优先级。

这样设计的直接结果：

- 入队只写 `tasks/pending/<id>.json` 一个位置。
- 一个 Worker 进程可以同时执行不同 `tier` 的任务。
- `status`、`counts`、`queue` 视图都基于同一份任务集合。
- 三份 Worker 状态、三份日志、三套 PID 不再存在。
- 目录本身不再编码调度策略，调度策略只在任务字段和认领参数上表达。

### 6.2 按到达顺序认领

`claim_next(tier=None)` 在文件锁内执行：

1. 读取 `tasks/pending/` 的全部任务。
2. 如传入 `tier`，只保留 `task.tier == tier` 的候选；过滤只缩小候选集，不改变排序规则。
3. 按 `(created_at, id)` 升序排序；`created_at` 相同时用 `id` 稳定决胜。
4. 取第一条，生成新的 `attempt_id`，写入 `worker`、`started_at`。
5. 原子移动到 `tasks/running/`。
6. 没有候选时返回 `None`；CLI 退出码 1，`--json` 输出 `null`。

Worker 默认跳过 `manual=true` 的任务；外部 Agent 的 `tb claim` 可以领 manual 任务。两条路径共用同一个锁内的 `pending→running` 迁移，避免两个执行者同时领到同一条任务。

### 6.3 tier 不参与排序

- `tier` 不进入排序键，不参与“先 high 再 mid 再 low”的扫描。
- 不存在隐式 priority；`PRIORITIES` 常量删除。
- `--tier` 是可选过滤器，不是优先级选择器。
- 过滤后领取的是该档内最早到达的任务；全局最早的任务可能属于其他档位。
- 不做自动提升或降级；调用方若只领 high，就明确接受其他档位可能等待。

### 6.4 原子性与 Attempt

- 认领、提交、失败、取消、重试都在同一把 `.lock` 下完成。
- 提交时必须带 `attempt_id`；与任务当前值不一致即 `STATE_CONFLICT`，迟到结果不覆盖新 Attempt。
- 取消后的迟到提交被拒绝；Worker 停止时终止当前执行，迟到结果同样按 Attempt 拒绝。
- 崩溃恢复只做诊断和报告，不静默猜测任务状态。

### 6.5 公平性说明

单队列 + 到达顺序意味着没有严格优先级。某个执行者长期只领 high 档，会让 mid/low 任务等待；这是调用方的显式选择，不是调度器偷偷调整。需要公平消费时，使用不带 `--tier` 的 `tb claim` / 默认 Worker，它会按全局到达顺序领取。

---

## 7. 档位、Worker 与配置

### 7.1 配置结构：`worker` + `tiers`

```yaml
config_revision: 1
auto_start_workers: true
poll_interval_seconds: 2
idle_timeout_seconds: 120

worker:
  concurrency: 3

tiers:
  high:
    provider: dsh
    model: ""
    dsh_provider: deepseek-official
    dsh_profile: tb-agent
    dsh_home: /path/to/dsh-home
    dsh_command: ""
    dsh_timeout_seconds: 900
    resources: {concurrency: 1}
    retry: {max_attempts: 1}
  mid:
    # 同名键，值由用户配置
  low:
    # 同名键，值由用户配置
```

### 7.2 配置规则

- `worker.concurrency` 是唯一并发池大小；不再有 `workers.<tier>.concurrency` 的运行含义。
- `tiers.<tier>` 是模型/执行路由，不是 Worker 实例；`tiers.<tier>.resources` 只保留执行器资源提示，不构成独立并发池。
- `tier_config(config, tier)` 返回该档路由并补 `tier` 字段；不再返回 `queue`/`priority`。
- `execution_snapshot(config, tier)` 按第 3.5 节写入快照。
- `PRIORITIES` 常量删除，tier 顺序不参与调度。
- `tb config set` 只接受 `worker.*`、`tiers.<tier>.*` 和顶层键；`workers.*` 报错并提示 `tiers.*`。
- 未知顶层字段在 `tb setup` 保存时保留；密钥引用只增不删。

### 7.3 单 Worker 生命周期

- `worker_status()`、`start_worker()`、`stop_worker()`、`run_worker_loop()` 均不接收 tier 参数。
- `maybe_autostart()` 只看全局 pending 数与 Worker 是否运行；入队、Pipeline、retry 后各调用一次。
- 每个任务认领后按 `task.tier` 选择 `tiers.<tier>` 的 provider/model/profile；同一 Worker 可并行执行不同 tier 的任务。
- 删除 high→mid→low 的隐式降级链；某档执行失败就是 `failed`，由调用方显式 retry 到目标档。
- `worker.state.json` 增加 `concurrency` 与 `current_tasks` 数组；每项含 `id`、`title`、`tier`。
- 停止 Worker 仍终止当前执行；迟到结果由 `attempt_id` 校验拒绝。
- 只存在一个 PID 文件和一个日志文件；`worker start` 不因档位不同而启动不同进程。

### 7.4 状态文件形状

```json
{
  "running": true,
  "starting": false,
  "pid": 12345,
  "concurrency": 3,
  "current_tasks": [
    {"id": "tb-20261208-120000-abcd12", "title": "修复测试", "tier": "mid"}
  ],
  "heartbeat_at": "2026-12-08T12:00:05+08:00",
  "idle_since": null,
  "stopped_at": null
}
```

### 7.5 自动启动

- `auto_start_workers: true` 且存在非 manual 的 pending 任务时，`maybe_autostart()` 启动唯一 Worker。
- Worker 已在运行但并发槽已满时，不重复启动。
- Worker 因空闲超时退出后，下一次入队/重试会再次拉起。
- `manual=true` 的任务不计入自动启动判断，但外部 Agent 可以用 `tb claim` 领取。

---

## 8. 工厂移除

**不再保留工厂概念**。Factory 不是 TB v2 的产品概念、命令面、目录、插件字段或文档入口。

具体删除项：

| 类别 | 删除内容 |
| --- | --- |
| 命令 | `tb factory add`、`tb factory run`、`tb factory list`、裸 `tb factory`。 |
| 列表视图 | `tb list factory`、`tb list factories`、`tb list 任务工厂`。 |
| 代码 | `tb/factory.py`。 |
| 数据目录 | `~/.tb/factories/`；`ensure_layout()` 不再创建。 |
| 插件 | 工厂相关字段、入口和前端视图。 |
| 文档 | README、DESIGN、AGENTS、插件文档中的工厂入口。 |

替代路径：

- 需要“模板”时，用 `tb enqueue` 直接入队；模板内容由调用方自己保存和复用，TB 不再维护 `factories/*.json`。
- 旧 Factory 数据在迁移时只归档到备份，不自动生成新任务；`migration.json` 列出 `factories_archived`（`id/title/queue`）供人工重建。
- 不建立新的 `factories/` 目录；任何新代码路径创建该目录都视为回归。

**命名边界**：`dsh-plugin/client.js` 中的 `window.__ModuleLoader__.factory(require)` 是 DSH 模块加载器 API，不是 TB 任务 Factory；该调用必须保留，禁止误删。

---

## 9. 规划与流水线

### 9.1 规划

- `tb plan submit GOAL...` 创建 `tier=high` 的规划任务；规划任务不允许通过 CLI 改档位。
- 规划状态为 `planning → dispatching → dispatched`，失败/拒绝为 `failed`/`rejected`。
- 规划验收通过后，才把产出编译成 Pipeline；未通过的规划不放行下游。
- 规划产出的普通步骤默认 `mid`；评审或困难步骤可由规划显式指定 `high`。
- `plan` 对象保存在任务字段 `plan` 中；插件 overview 的 `plans` 返回最近 40 条。

### 9.2 Pipeline 步骤字段

| 字段 | 说明 |
| --- | --- |
| `id` | 步骤 ID，Pipeline 内唯一。 |
| `title` | 步骤标题。 |
| `prompt` | 步骤提示词。 |
| `tier` | 原 `queue`，默认 `mid`；取值 `high/mid/low`。 |
| `needs` | 依赖步骤 ID 列表。 |
| `accept` | 验收条件；沿用任务验收类型。 |
| `workspace` | 执行工作目录。 |
| `timeout_seconds` | 执行超时。 |
| `status` | `waiting/queued/running/done/failed/rejected/canceled`。 |
| `task_id` | 关联任务。 |
| `artifact` | 产物位置。 |
| `error` | 失败或验收错误。 |

### 9.3 规划与流水线输入沿用 `queue` 作为档位别名

**规划与流水线输入沿用 queue 作为档位别名。** 具体边界如下：

- 规划器产出的 plan JSON、以及 `tb pipeline submit FILE` 的提交文档，步骤对象可以写 `"queue": "high|mid|low"`。
- 读入时立即归一化：`tier = queue`；后续编译、入队、落盘、状态引用、格式化输出全部只使用 `tier`。
- 如果同一步骤同时给出 `tier` 与 `queue`，且值不一致，拒绝并报用法错误；值相同则接受。
- 别名只允许出现在**输入文档**；任务对象、Pipeline 持久化 JSON、`tb api` 响应、日志和 CLI 输出一律不出现 `queue`。
- `queue` 在这里的值只能是 `high/mid/low`，不能是目录名、Worker 名或任意字符串。
- 别名不会创建 `queues/` 目录，也不会产生第二条队列。
- 这是 v2 唯一的字段别名例外；命令行仍不接受旧位置参数，插件 API 仍按 v2 严格校验。

示例（输入可用旧键，落盘统一为新键）：

```json
{
  "steps": [
    {"id": "build", "queue": "mid", "prompt": "实现并留下补丁", "needs": []},
    {"id": "review", "tier": "high", "prompt": "评审补丁", "needs": ["build"]}
  ]
}
```

归一化后，两个步骤在 `pipelines/<id>.json` 中都只有 `tier`。

### 9.4 入队、自动启动与重跑

- Pipeline 提交文档中的 `steps[*].queue` 归一化为 `steps[*].tier`；`_compile_step` 读取 `tier`，缺省 `mid`，校验枚举。
- `_enqueue_ready` 使用 `step.tier` 创建任务。
- `_autostart` 只调用一次 `maybe_autostart()`，不再收集 queued 步骤的档位集合。
- `pipeline_retry` 的 `tier` 同时更新失败步骤的 `step.tier` 与重排任务的 `task.tier`。
- `mark_step_requeued` 写回 `tier`，不写 `queue`。
- `pipeline pause` 撤销 `queued` 步骤中尚未认领的 pending 任务并回到 `waiting`；`running` 尝试不改写，状态先为 `pausing`，结算后为 `paused`。暂停期间 `_enqueue_ready` 与 `_autostart` 都不放行新工作。
- `pipeline resume` 清除 `pause` 并记录 `pause_history`，只继续等待中的步骤，不重复已成功步骤。
- 暂停状态允许 `plan revise --apply` 只替换等待中的步骤；修订完成后仍保持暂停，直到显式 resume。

### 9.5 产物传递

- 单个上游产物引用超过 1000 字符时，完整内容保存到 `~/.tb/artifacts/<pipeline_id>/<step_id>.txt`。
- 下游 prompt 只注入路径和简短说明，不注入全文。
- `artifact` 引用和下游注入逻辑不变；本次只改档位字段和队列语义。
- 大补丁、日志、报告留在工作区或 artifacts 目录，任务结果只带路径和摘要。

---

## 10. 旧数据迁移

### 10.1 检测与命令守卫

旧布局标记满足任一条件：

- `$TB_DATA_DIR/queues/` 存在。
- `config.yaml` 含 `workers` 映射。
- 任一任务 JSON 或 Pipeline JSON 含 `queue` 字段。

处理规则：

- `main()` 在 `ensure_layout()` 之前检查标记。
- 检测到旧布局时，除 `help`、`version`、`migrate` 外的命令一律退出码 3。
- `queues/` 与已非空的 `tasks/` 同时存在视为混合状态：拒绝自动合并，输出冲突清单。
- 检测到旧 Worker PID 仍存活时拒绝 `--apply`，要求先停止旧 Worker，避免任务在迁移中被执行。

### 10.2 迁移步骤

| 步骤 | 动作 | 细节 |
| --- | --- | --- |
| 1 | 加锁并盘点 | 对 `queues/<tier>/<status>/*.json` 建立清单；检查重复 task id 与非法 JSON。 |
| 2 | 预检失败即中止 | 重复 ID、损坏 JSON、status 与目录不一致、未知 tier 均列为冲突；`--apply` 不写任何文件。 |
| 3 | 全量备份 | 复制 `queues/`、`factories/`、`pipelines/`、`workers/`、`logs/`、`config.yaml` 到 `backups/pre-single-queue-<UTC>/`，写 `manifest.json`。 |
| 4 | 生成新任务树 | 逐个读取旧任务：`tier=旧队列目录`；删除 `queue`；`status=目录名`；写入 `tasks/<status>/<id>.json`。 |
| 5 | 校验后切换 | 新树计数与旧树一致才切换；失败则删除新树，保留 `queues/` 与备份。 |
| 6 | 重写 Pipeline | 所有 `steps[*].queue` 改为 `steps[*].tier`；步骤 tier 必须是 `high/mid/low`。 |
| 7 | 重写配置 | `workers.<tier>` 路由迁移到 `tiers.<tier>`；共享运行时字段提升到 `worker`；`config_revision += 1`。 |
| 8 | 归档 Factory | `factories/*.json` 只进入备份与报告，不自动生成新任务；报告给出 `tb enqueue` 示例。 |
| 9 | 清理旧路径 | 删除 `queues/`、`factories/`、`workers/<tier>.state.json|pid`、`logs/worker-<tier>.log`；备份保留。 |
| 10 | 写报告 | 写 `~/.tb/migration.json`，含 `applied_at`、`backup`、任务计数、Pipeline 数、警告与冲突。 |

### 10.3 存储映射

| 旧路径/字段 | 新路径/字段 | 说明 |
| --- | --- | --- |
| `queues/<tier>/<status>/<id>.json` | `tasks/<status>/<id>.json` | 每个任务恰好移动一次。 |
| `task.queue` | `task.tier` | 旧队列目录名写入 tier，然后删除旧字段。 |
| `step.queue` | `step.tier` | Pipeline 步骤字段。 |
| `workers/<tier>.state.json` | `workers/worker.state.json` | 三份状态合并为一个对象。 |
| `workers/<tier>.pid` | `workers/worker.pid` | 三份 PID 合并为一个。 |
| `logs/worker-<tier>.log` | `logs/worker.log` | 旧日志归档，新日志单文件。 |
| `factories/*.json` | 仅备份 | 不导入、不自动建任务。 |

### 10.4 配置映射

| 旧配置 | 新配置 | 规则 |
| --- | --- | --- |
| `workers.<tier>.{model,provider,base_url,api_key_env,dsh_command,dsh_profile,dsh_provider,dsh_timeout_seconds,resources,retry}` | `tiers.<tier>` 同名键 | 保留原值。 |
| `workers.<tier>.concurrency`（或 `resources.concurrency`） | `worker.concurrency` | 三档求和，最小为 1；保留旧三档并发总容量。 |
| `auto_start_workers`、`poll_interval_seconds`、`idle_timeout_seconds` | 同名顶层键 | 保持不变。 |
| `workers.<tier>.priority` | 删除 | tier 顺序不再表示优先级。 |
| 旧 `provider` 值（`stub`、`openai_compatible`、`dsh`） | 原值保留 | 迁移不强制改 `dsh`。 |
| 未知顶层字段与密钥引用 | 保留 | 只增补 `tiers`/`worker`，不删除未知字段。 |

### 10.5 Factory 处置

- 不建立 `factories/` 新目录。
- 不把 Factory 模板自动转成任务，避免重复入队或误触发。
- 备份中保留原 JSON；`migration.json` 的 `factories_archived` 列出 `id/title/queue` 供人工重建。
- 迁移报告为每个归档项给出对应的 `tb enqueue` 示例。

### 10.6 回滚、幂等与报告

- `--apply` 前必须完成备份；备份目录只增不删。
- 迁移失败时删除未完成的新树，旧 `queues/` 保持原样。
- 若 `queues/` 不存在且 `tasks/` 已存在，视为已迁移：退出码 0，输出 `already-migrated`。
- `migration.json` 只保留最近一次结果，历史报告随备份保存。
- 回滚方式：停止 Worker，删除 `tasks/`，将备份中的 `queues/`、`config.yaml`、`pipelines/` 复制回数据目录。
- `tb migrate` 默认 dry-run：不创建 `tasks/`、不改 config，报告列出全部待迁移任务。
- `--json` 输出单一 JSON 报告，不混入进度文本。

### 10.7 迁移验收用例

- dry-run 不创建 `tasks/`、不改 config，报告列出全部待迁移任务。
- apply 后任务计数、状态、tier 与旧树一致；`queues/` 消失。
- 重复执行 apply 为幂等 no-op。
- 重复 task id、损坏 JSON、存活旧 PID 三种情况均中止且零写入。
- config 三档并发求和、路由保留、priority 删除。
- Factory 仅归档、不生成任务。

---

## 11. 旧命令迁移与弃用策略

### 11.1 映射总表

| 旧命令 | 新命令 | 动作 | 说明 |
| --- | --- | --- | --- |
| `tb plan submit GOAL [--workspace DIR]` | `tb plan submit GOAL [--workspace DIR]` | 保留 | 规划任务固定 `tier=high`。 |
| `tb plan list [--json]` | `tb plan list [--json]` | 保留 | — |
| `tb plan show TASK_ID [--json]` | `tb plan show TASK_ID [--json]` | 保留 | — |
| `tb pipeline submit FILE` | `tb pipeline submit FILE` | 保留 | 步骤字段 `queue → tier`，输入别名见 9.3。 |
| `tb pipeline list` | `tb pipeline list` | 保留 | — |
| `tb pipeline show ID [--json]` | `tb pipeline show ID [--json]` | 保留 | — |
| `tb pipeline resume ID` | `tb pipeline resume ID` | 保留 | — |
| `tb enqueue high\|mid\|low --title TITLE --prompt PROMPT [--workspace DIR] [--timeout SECONDS] [--manual] [--accept-command COMMAND]` | `tb enqueue --title TITLE --prompt PROMPT [--file FILE] [--tier high\|mid\|low] [--workspace DIR] [--timeout SECONDS] [--manual] [--accept-command COMMAND]` | 改名 | 档位从位置参数改为 `--tier`，默认 `mid`。 |
| `tb available [high\|mid\|low] [--json]` | `tb available [--tier high\|mid\|low] [--json]` | 改名 | tier 只作过滤，默认全部。 |
| `tb claim [high\|mid\|low] --agent NAME [--json]` | `tb claim [--tier high\|mid\|low] --agent NAME [--json]` | 改名 | 领取顺序按 `created_at`，不按 tier。 |
| `tb submit TASK_ID --attempt ATTEMPT_ID --artifact LOCATION [--result TEXT \| --result-file FILE]` | 同左 | 保留 | — |
| `tb fail TASK_ID --attempt ATTEMPT_ID --error TEXT` | 同左 | 保留 | — |
| `tb status` | `tb status` | 保留 | 输出改为单队列 + tier 分桶 + 单 Worker。 |
| `tb watch` | `tb watch` | 保留 | — |
| `tb queue [high\|mid\|low] [--status STATUS] [--limit N] [--since DURATION] [--all] [--once]` | `tb queue [--tier high\|mid\|low] [--status STATUS] [--limit N] [--since DURATION] [--all] [--once]` | 改名 | 删除三列并排；`--limit` 变全局条数。 |
| `tb list [worker\|queue\|factory] [--once]` | `tb list [worker\|queue] [--once]` | 改名 | 移除 factory 视图；queue 视图为单队列 + tier 分桶。 |
| `tb logs [task-id]` | `tb logs [TASK_ID]` | 保留 | 无 ID 时只显示 `logs/worker.log`。 |
| `tb cancel TASK_ID` | `tb cancel TASK_ID` | 保留 | — |
| `tb worker start\|stop\|restart high\|mid\|low` | `tb worker start\|stop\|restart` | 改名 | 单 Worker，不再接收档位参数。 |
| `tb worker run high\|mid\|low` | `tb worker run` | 改名 | 内部命令；传 tier 退出码 2。 |
| `tb worker setup\|init\|config` | `tb setup` | 改名 | 配置入口合并到 `tb setup`。 |
| `tb config setup\|init` | `tb setup` | 改名 | — |
| `tb setup` | `tb setup` | 保留 | 改为单 Worker 并发 + 三套模型路由。 |
| `tb config show` | `tb config show` | 保留 | — |
| `tb config set KEY VALUE` | `tb config set KEY VALUE` | 保留 | 键命名空间改为 `worker.*` 与 `tiers.<tier>.*`。 |
| `tb api` | `tb api` | 保留 | 入口不变，请求/响应按契约 v2。 |
| `tb help` | `tb help` | 保留 | USAGE 更新为 v2 命令表。 |
| `tb -V` / `--version` | `tb -V` / `--version` | 保留 | — |
| （无） | `tb migrate [--apply] [--json]` | 新增 | 默认 dry-run；`--apply` 备份并迁移 queues/factories/config。 |
| `tb list factory\|factories\|任务工厂` | 无 | 删除 | 替代：`tb list queue`。 |
| `tb factory add --id ID --title TITLE --prompt PROMPT [--queue high\|mid\|low]` | 无 | 删除 | 替代：`tb enqueue --title TITLE --prompt PROMPT [--tier high\|mid\|low]`。 |
| `tb factory run ID` | 无 | 删除 | 无直接替代；需要时用 `tb enqueue` 重新创建任务。 |
| `tb factory list` / `tb factory` | 无 | 删除 | 无。 |

### 11.2 旧写法错误提示

| 旧写法 | 提示 | 退出码 |
| --- | --- | --- |
| `tb enqueue mid --title ...` | 位置参数 `high\|mid\|low` 已移除；请使用 `tb enqueue --tier mid --title ...` | 2 |
| `tb available high` | 请使用 `tb available --tier high` | 2 |
| `tb claim high --agent A` | 请使用 `tb claim --tier high --agent A` | 2 |
| `tb queue high` | 请使用 `tb queue --tier high`；队列只有一条 | 2 |
| `tb worker start high` | Worker 不再分档；请使用 `tb worker start` | 2 |
| `tb factory ...` | Factory 已移除；请使用 `tb enqueue` 直接入队 | 2 |
| `tb list factory` | factory 视图已移除；请使用 `tb list queue` | 2 |

### 11.3 不提供兼容 shim 的理由

- 旧位置参数若被静默解释为 `--tier`，脚本会以为旧语法仍有效，迁移永远无法完成。
- 双读双写会让 `queue` 与 `tier` 长期并存，计数、排序和插件字段无法保持单一事实。
- 旧命令的语义（尤其是 Factory）没有可对齐的新语义；保留入口只会制造空壳。
- v2 的选择是“明确失败 + 精确替代命令”，而不是“看似成功 + 隐式转换”。

---

## 12. 插件 API 契约 v2

### 12.1 版本与传输

- 契约版本：`version: 2`。
- HTTP：`/api/tb-console`，GET 用 `?action=...`，POST 用 JSON body。
- CLI：`tb api`，stdin 一个 JSON 请求，stdout 一个 JSON envelope。
- 成功：`{"ok": true, "data": {...}}`。
- 失败：`{"ok": false, "error": {"code": "...", "message": "..."}}`。
- Host 与 Client 同版本发布，按 v2 硬切；请求携带 `queue`/`workers` 等 v1 字段返回 `LEGACY_FIELD`。

### 12.2 overview 形状

```json
{
  "worker": {
    "running": true,
    "starting": false,
    "pid": 12345,
    "concurrency": 3,
    "current_tasks": [{"id": "tb-...", "title": "...", "tier": "mid"}],
    "heartbeat_at": "2026-12-08T12:00:05+08:00",
    "idle_since": null,
    "stopped_at": null
  },
  "tiers": {
    "high": {"provider": "dsh", "model": "", "dsh_provider": "deepseek-official", "dsh_profile": "tb-agent", "dsh_home": "/path", "dsh_timeout_seconds": 900},
    "mid": {},
    "low": {}
  },
  "tasks": [],
  "tasks_by_tier": {"high": [], "mid": [], "low": []},
  "counts": {
    "task_status": {"pending": 0, "running": 0, "done": 0, "failed": 0, "canceled": 0},
    "by_tier": {"high": {}, "mid": {}, "low": {}}
  },
  "pipelines": [],
  "plans": []
}
```

- `worker` 是单对象，不再有 `workers` 三档映射。
- `tiers` 是 high/mid/low 三套可编辑模型路由，不是 Worker 实例。
- `tasks` 是最近 100 条摘要，是唯一任务列表。
- `tasks_by_tier` 是同一任务列表的 tier 分组视图，每桶最近 100 条 + 全部 pending/running；它不产生第二队列。
- `counts.task_status` 是五个状态的全局计数；`counts.by_tier` 是分档计数。
- `pipelines` 含 steps，steps 使用 `tier`。
- `plans` 是最近 40 条规划状态。

### 12.3 action 变更表

| action | 变更 | 请求 | 响应 |
| --- | --- | --- | --- |
| `overview` | breaking | `GET ?action=overview` | 见 12.2；删除 `workers`、`tasks_by_queue`。 |
| `models` | keep | `GET ?action=models` | `routes/errors` 不变；由 Host `ctx.llm` 获取。 |
| `task` | keep | `GET ?action=task&id=ID` | 完整任务，字段为 `tier`。 |
| `pipeline` | keep | `GET ?action=pipeline&id=ID` | 完整 Pipeline，steps 为 `tier`。 |
| `save_setup` | breaking | `{action, worker?: {concurrency}, tiers?: {high\|mid\|low: {provider, model, dsh_provider, dsh_profile, dsh_home, dsh_timeout_seconds}}}` | `{worker, tiers}`。 |
| `enqueue` | breaking | `{action, tier?, title, prompt, workspace, manual, accept_command?}` | `task`；`tier` 默认 `mid`。 |
| `cancel` | keep | `{action, id}` | `task`。 |
| `worker_start` | breaking | `{action}` | 单个 `worker` 对象。 |
| `worker_stop` | breaking | `{action}` | 单个 `worker` 对象。 |
| `pipeline_submit` | keep | `{action, document}`；document 的 steps 用 `tier`；v1 的 `queue` 字段返回 `LEGACY_FIELD` | `pipeline`。 |
| `pipeline_pause` | new | `{action, id, note?}` | `pipeline`；停止派发并撤销未认领任务。 |
| `pipeline_resume` | keep | `{action, id}` | `pipeline`；解除暂停并重新派发等待步骤。 |
| `task_retry` | breaking | `{action, id, tier?}` | `task`；`tier` 省略则沿用原档。 |
| `pipeline_retry` | breaking | `{action, id, tier?}` | `pipeline`；更新步骤 `tier`。 |
| `plan_submit` | keep | `{action, goal, workspace, attachments?}` | `plan` 对象；规划任务 `tier=high`。 |

### 12.4 task_summary 字段

```text
id, tier, title, status, created_at, updated_at, worker, attempt_id,
manual, artifact, error, pipeline_id, step_id
```

摘要不包含 `prompt`、`workspace`、`result` 全文；需要详情调用 `task`。

### 12.5 save_setup 请求

```json
{
  "action": "save_setup",
  "worker": {"concurrency": 3},
  "tiers": {
    "high": {"provider": "dsh", "model": "", "dsh_provider": "deepseek-official", "dsh_profile": "tb-agent", "dsh_home": "/path", "dsh_timeout_seconds": 900},
    "mid": {},
    "low": {}
  }
}
```

- 保存后重新读取最新配置，保留未知字段与密钥引用。
- 密钥不进入响应；`config show` 只显示设置状态。
- 只接受 `worker` 和 `tiers`；请求携带 `workers`、`queue` 等 v1 字段返回 `LEGACY_FIELD`。

### 12.6 前端字段映射

| 旧 | 新 |
| --- | --- |
| `client.js` 的 `QUEUES` 常量 | `TIERS`，取值 `high/mid/low`，仅表示模型档位。 |
| `tasks_by_queue` | `tasks_by_tier`。 |
| `task.queue` / `step.queue` | `task.tier` / `step.tier`。 |
| `workers` 三档映射 | 单个 `worker` 对象。 |
| `allWorkerForms` 三份表单 | 一份 Worker 运行时表单 + 三条 tier 模型路由。 |
| `WorkerControls` 的 `queue` prop | 删除；开始/停止请求不带 `queue`。 |
| Queue 页三列并排 | 单队列时间线 + tier 过滤 chips + 单 Worker 控件 + `counts.task_status` 状态条。 |
| Setup 页三份 Worker 表单 | `worker.concurrency` 一次配置 + high/mid/low 三行模型路由。 |
| Pipeline 页档位标签/重跑选择器 | 改读 `tier`；请求参数改为 `tier`。 |
| 手工入队表单 `select name` | 改为 `tier`。 |
| locale 的 “worker queues” 复数表述 | 单数 task queue + 档位描述。 |

保留：`dsh-plugin/client.js` 的 `window.__ModuleLoader__.factory(require)`，它是 DSH 模块加载器，不是 TB 任务 Factory。

### 12.7 错误码

| 错误码 | 含义 |
| --- | --- |
| `LEGACY_FIELD` | 请求使用 `queue`/`workers` 等 v1 字段；message 指明应使用 `tier`/`worker`。 |
| `MIGRATION_REQUIRED` | 数据目录仍是 `queues/` 或 config 含 `workers`；提示 `tb migrate --apply`。 |
| `UNKNOWN_TIER` | `tier` 不是 `high/mid/low`。 |
| `BAD_REQUEST` | 缺字段、类型错误、互斥参数冲突、文档非法。 |
| `NOT_FOUND` | 任务、Pipeline、Plan 不存在。 |
| `CONFIG_CONFLICT` | 配置写入冲突或并发修改。 |
| `STATE_CONFLICT` | 状态迁移冲突、Attempt 过期、任务已结束。 |
| `IO_ERROR` | 文件读写、锁、备份失败。 |
| `UNKNOWN_ACTION` | action 不在 v2 表内。 |

---

## 13. 一致性门禁与验收

### 13.1 文档必须满足

- 原样包含 **任务只有一条队列**。
- 原样包含 **不再保留工厂概念**。
- 明确 `high/mid/low` 是模型档位，不是队列或优先级。
- 明确旧数据与旧命令的迁移路径。
- 明确插件 API v2 的 action、字段和错误码。

### 13.2 禁止词与例外

- 规范正文不得把 high/mid/low 描述为多条物理队列或按档位分片的存储。
- 不得把 `queue` 写成任务字段或 Pipeline 持久化字段；只有第 9.3 的输入别名、第 10、11 章的迁移对照和第 14.3 的内部迁移别名例外。
- 不得出现可用的 `tb factory`、`tb list factory` 命令写法；只允许在第 8、11 章的删除说明中出现。
- 不得出现旧位置参数写法作为推荐用法；只允许在第 11.2 的错误提示中出现。
- `factory(require)` 仅作为 DSH ModuleLoader 白名单出现，不得被误删。

### 13.3 实现阶段的验收方向

本文件只定义契约，不执行代码修改或测试。后续实现阶段按以下方向验收：

1. CLI 帮助只列 v2 命令；旧位置参数退出码 2。
2. `tasks/<status>/` 是唯一任务路径；不存在 `queues/`、`factories/` 新写入。
3. `tb claim` 在无 tier 过滤时按全局 `(created_at,id)` 领取；`--tier` 只过滤。
4. 单 Worker 可并行执行不同 tier 任务；失败不自动降级。
5. `tb migrate --apply` 可从备份完整回滚，重复执行为幂等 no-op。
6. 插件 overview 不返回 `workers` 映射或 `tasks_by_queue`；`tasks_by_tier` 只是分组视图。
7. 前端、locale、插件契约与本文一致；`factory(require)` 保留。

---

## 14. 附录

### 14.1 术语对照

| 旧 | 新 | 说明 |
| --- | --- | --- |
| `queue = high\|mid\|low` | `tier = high\|mid\|low` | 模型档位，不是队列。 |
| `task.queue` | `task.tier` | 任务字段。 |
| `step.queue` | `step.tier` | Pipeline 步骤字段；输入别名见 9.3。 |
| 旧版按档位/状态分片的任务文件路径 | `tasks/<status>/<id>.json` | 存储路径。 |
| `workers.high\|mid\|low` | `tiers.high\|mid\|low` | 配置路由。 |
| `workers`（三档运行状态） | `worker`（单对象） | 插件 overview。 |
| `tasks_by_queue` | `tasks_by_tier` | 插件 overview 的分组视图。 |
| `counts.high\|mid\|low` | `counts.by_tier.high\|mid\|low` | 插件计数。 |
| `worker_start/stop` 带 queue | `worker_start/stop` 无参数 | 单 Worker。 |
| Factory | 删除 | 用 `tb enqueue` 直接入队。 |

### 14.2 版本与兼容矩阵

| 版本 | 存储 | API | 状态 |
| --- | --- | --- | --- |
| v1 | `queues/<tier>/<status>` | `workers` + `tasks_by_queue` | legacy；只能由 `tb migrate` 读取。 |
| v2 | `tasks/<status>` | `worker` + `tiers` + `tasks_by_tier` | 唯一支持的新格式。 |

### 14.3 迁移期内部 API 别名

为避免旧调用和旧 plan JSON 立刻断裂，迁移期允许以下**内部**兼容：

- `enqueue_task(queue=...)`、`claim_next(queue=...)` 的旧关键字参数可映射为 `tier`，归一化后不写入 `queue`。
- Pipeline 提交文档与规划 JSON 的 `queue` 键按第 9.3 归一化为 `tier`。
- 新代码、CLI 参数、插件请求与响应必须使用 `tier`；不得新增 `queue` 字段或 `queue` 位置参数。
- 该兼容只服务于迁移，不改变单队列、到达顺序或插件硬切策略。
