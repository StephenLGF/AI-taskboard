# 外部 Agent 通用任务交接实现

## 实现范围

按 `DESIGN.md` 打通了“列出可领任务 → 原子认领 → 执行并提交产物位置 → 独立验收 → 更新状态、放行下游”。没有引入插件协议、控制台、三档调度、Lease、重试或 Agent 内部编排，也没有新增队列目录或任务状态。

变更文件：

- `tb/store.py`：Worker/外部共用的原子 `claim_next`；manual 过滤；提交暂存与验收后二次 Attempt 围栏。
- `tb/handoff.py`：执行器无关的 available、claim、submit、fail 实现。
- `tb/pipeline.py`：把每步 `accept` 随任务交接；消费外部验收结果；保留 `rejected` 步骤语义并传递 artifact。
- `tb/worker.py`：自动启动判断忽略 manual 任务，普通任务行为保持不变。
- `tb/cli.py`：新增命令与入队参数。
- `tests/test_handoff.py`：临时目录单元、并发和 CLI 端到端测试。
- `README.md`：外部 Agent 使用说明。

未修改 `tb/setup.py`、`tb/dsh.py`、`tb/dsh_catalog.mjs`、`tb/config.py` 及其配置流程。

## 实际 CLI 与用法

在仓库根目录运行，已安装 `tb` 时可将 `PYTHONPATH=. python3 -m tb` 换成 `tb`。

### 1. 入队外部专用任务

```bash
PYTHONPATH=. python3 -m tb enqueue mid \
  --title '修复测试' \
  --prompt '修复失败测试并留下补丁' \
  --workspace /path/to/repo \
  --manual \
  --accept-command 'python3 -m unittest discover -s tests -v'
```

- `--manual` 写入任务的 `manual: true`；不会自动启动 Worker，Worker 的认领也会跳过它。
- 普通 `enqueue` 仍会自动接 Worker；外部 Agent 也可以认领普通 pending 任务。
- `--accept-command` 使用 `shlex.split` 得到 argv，保存为 `accept: {type: command, argv: [...]}`。`check_accept` 直接用 argv 启动，不经过 shell。

### 2. 只列出当前可领任务

```bash
PYTHONPATH=. python3 -m tb available --json
PYTHONPATH=. python3 -m tb available mid --json
```

只返回 pending 快照，不写 task、不生成 Attempt、不改变状态。省略队列时按 high、mid、low 顺序列出。普通任务和 manual 任务都可由外部领取。

### 3. 原子认领

```bash
PYTHONPATH=. python3 -m tb claim mid --agent agent-a --json
```

返回 task `id`、`attempt_id`、`title`、`prompt`、`workspace`、`accept`、`queue` 等交接信息。`available`/`claim` 的非 JSON 形式也可用于人工操作。没有可领任务时退出码为 1，JSON 输出为 `null`。

Worker 与外部 claim 都调用 `store.claim_next`，在同一个 `FileLock` 内完成唯一的 pending → running 转换并生成 Attempt ID。

### 4. 提交产物并独立验收

```bash
PYTHONPATH=. python3 -m tb submit TASK_ID \
  --attempt ATTEMPT_ID \
  --artifact 'branch:agent-a/fix；或 /path/to.patch；或自由说明' \
  --result '执行结果或验收输入'

# 也可从 UTF-8 文件读取 result；两种方式互斥。
PYTHONPATH=. python3 -m tb submit TASK_ID \
  --attempt ATTEMPT_ID \
  --artifact /path/to/artifact.md \
  --result-file /path/to/result.txt
```

artifact 是自由文本位置/分支/补丁说明，不要求存在为某种统一文件，也不规定 Agent 的全局回复格式。省略 result 时，以 artifact 文本作为默认 `text` 验收的结果。

提交过程：

1. 在锁内确认任务仍为 running 且 Attempt ID 完全匹配，保存 artifact 和 result。
2. 调用现有 `check_accept`；command 的工作目录是 `task.workspace`，result 通过 stdin 传入，默认超时 120 秒。
3. 验收后再次在锁内检查 Attempt，防止验收期间 cancel/fail 后被迟到提交覆盖。
4. 成功将任务置为 `done`，失败将 standalone 任务置为 `failed`，保留 artifact、result、`acceptance` 和错误；CLI 对验收拒绝返回退出码 1。
5. 调用 `on_task_settled`。Pipeline 验收失败仍为步骤 `rejected`，Pipeline 变为 blocked，不入队下游；成功才把步骤置为 `done`，将 artifact 位置写入下游 prompt 并入队下游。

### 5. 外部执行者明确失败

```bash
PYTHONPATH=. python3 -m tb fail TASK_ID \
  --attempt ATTEMPT_ID \
  --error '无法完成：具体原因'
```

只有当前 running Attempt 可以失败。成功后任务为 `failed`，不会遗留在 running；Pipeline 按原有执行失败语义处理。旧 Attempt、已取消或已结束任务的 submit/fail 都被 `TaskStateConflict` 拒绝。

取消仍使用：

```bash
PYTHONPATH=. python3 -m tb cancel TASK_ID
```

## 测试与隔离

实际执行命令：

```bash
PYTHONPATH=. python3 -m unittest discover -s tests -v
```

结果：**Ran 27 tests，OK**（15 个原有测试 + 12 个新增交接测试）。

新增测试覆盖：

- available 只读且不改变 pending/Attempt 或任务文件；
- 两个外部 claim 仅一个成功；外部与 Worker 竞争也只有一个赢家；
- manual 不触发/不被 Worker 领取，普通任务仍可被 Worker 领取；
- submit 的 stale/cancel 围栏，包括验收执行期间取消后的二次围栏；
- standalone command 在 workspace 验收成功，以及失败时保留 artifact/result/error；
- 当前 Attempt 显式 fail，旧 Attempt 不能 fail/submit；
- Pipeline 验收后放行下游并传递 artifact，拒绝时不放行且步骤为 rejected；
- 使用临时 `TB_DATA_DIR` 和 `HOME` 的真实 `python3 -m tb` 入队、available、claim、result-file submit、空 claim、fail 端到端流程；测试不读写真实 `~/.tb`。
