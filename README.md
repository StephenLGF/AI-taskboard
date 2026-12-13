# TB 2.0

TB 统一任务交接：描述任务及依赖，管理认领、状态和验收；Agent 负责执行并提交产物。设计边界见 [DESIGN](<DESIGN.md>)；单队列命令面与字段迁移见 [CLI 单队列设计](<docs/tb-cli-design.md>)。

任务只有一条队列，空闲 Worker 按到达顺序领取。high / mid / low 是分派时选定的模型档位，不是优先级：high 处理特别困难的任务和评审，mid 处理普通日常任务，low 处理简单小任务。已结束的任务可以原档重跑，或换一个模型档位再跑；流水线重跑会跳过已经成功的步骤。数据目录默认在 `~/.tb/`，代码和状态分开存放。

## 命令

```
tb plan submit GOAL [--workspace DIR] [--executor EXECUTOR]
                                         # 交给高档规划
tb plan list [--json]                    # 最近的规划目标与规划状态
tb plan show TASK_ID [--json]
tb plan revise PIPELINE_ID [--prompt | --candidate FILE] [--apply] [--json]
                                         # 增量修订：保留已完成/已消费步骤
tb supplement add PLAN_ID CONTENT        # 随时注入一条计划级 note
tb supplement list PLAN_ID [--json]      # 查看 note / question / answer 状态
tb supplement answer PLAN_ID QUESTION_ID CONTENT  # 回答执行中的提问
tb pipeline submit FILE                  # 直接提交步骤图，跳过规划
tb pipeline pause ID [--note TEXT]       # 停止派发；运行中的尝试结算后暂停
tb pipeline resume ID                    # 解除暂停并继续待执行步骤
tb enqueue --tier high|mid|low --title TITLE --prompt PROMPT [--file FILE]
                         [--workspace DIR] [--timeout SECONDS]
                         [--executor dsh|claude_cli] [--manual] [--accept-command COMMAND]
tb available [--tier high|mid|low] [--json]
tb claim [--tier high|mid|low] --agent NAME [--json]
tb submit TASK_ID --attempt ATTEMPT_ID --artifact LOCATION [--result TEXT | --result-file FILE]
tb fail TASK_ID --attempt ATTEMPT_ID --error TEXT
tb status
tb watch
tb tasks [--tier high|mid|low] [--status STATUS] [--limit N] [--since DURATION] [--all] [--once]
                                   # 单队列时间线；默认近 10 分钟
tb list [worker|task] [--once]     # 单 Worker / 单队列视图；加 --once 只输出一次
tb pipeline list|show ID|resume ID|delete ID
tb pipeline check ID [--ack] [--note TEXT] [--json]
                                   # 只读目标偏离报告；--ack 记录一次人工核对，不重跑也不放行
tb logs [task-id]
tb cancel TASK_ID
tb worker start|stop|restart      # 唯一的 Worker，不按档位拆分
tb setup                         # 可选：配置 DSH Agent Worker 的 Profile 和模型
tb config show
tb config set KEY VALUE
```

普通任务入队后如果开启了 `auto_start_workers`（默认开），唯一的 Worker 会自动拉起。队列空了并空闲超过 `idle_timeout_seconds`（默认 120 秒）后自动退出。`--manual` 任务不会触发自动 Worker，也只会被外部 `tb claim` 领取。

## 旧命令迁移

命令面已切换到单队列；旧命令不再兼容，脚本和文档按下面调整：

| 旧命令或用法 | 新用法 | 说明 |
| --- | --- | --- |
| `tb factory add` / `tb factory run ID` / `tb factory list` | 无 | Factory 已删除；模板场景直接用 `tb enqueue --tier ...` 重新入队。 |
| `tb queue [high\|mid\|low]` | `tb tasks [--tier ...]` | 任务只有一条队列；`queue` 命令和三列队列视图均已移除。 |
| `tb list queue\|factory` | `tb list task` | `tb list` 只保留 `worker`（单 Worker）和 `task`（单队列计数）。 |
| `tb enqueue high\|mid\|low ...` | `tb enqueue --tier high\|mid\|low ...` | 档位改成 `--tier` 选项，默认 `mid`；旧位置参数退出码 2。 |
| `tb worker start\|stop\|restart high\|mid\|low` | `tb worker start\|stop\|restart` | 只保留一个 Worker；档位不再作为 Worker 维度。 |

## 选择执行器和模型档位

控制台「配置」中的 DSH 和 Claude Code CLI 各有独立的 High / Mid / Low 配置。现有 DSH 档位继续保存在 `workers`，Claude 档位保存在 `claude_cli`，默认分别使用 Opus、Sonnet、Haiku。任务缺省沿用 DSH 路由，流水线步骤可用 `"executor": "claude_cli"` 选择 Claude。两种执行器共用队列和 Worker。

先在本机完成 Claude Code CLI 登录。若从桌面启动时找不到 `claude`，在对应档位填写其可执行文件绝对路径，也可用 `tb config set claude_cli.low.claude_command "$(command -v claude)"` 配置 Low。模型与可选的推理档位也可通过 `claude_cli.<档位>.model` 和 `claude_cli.<档位>.reasoning_effort` 设置。

```bash
tb enqueue --tier low --executor claude_cli --title '修复空值判断' \
  --workspace /path/to/repo \
  --prompt '只修改 normalize.py，保留现有字符串行为。' \
  --accept-command 'python3 -m unittest test_normalize'
```

Claude 在任务工作目录启动新会话，使用读写文件与搜索工具。任务说明约定修改范围。独立验收命令由 TB 在工作目录执行，命令失败时任务记录验收失败及退出码。

## Task 拆分与上下文预算（强制）

**一个 Task 只做一个可独立验收的交付物。** 多个独立交付物先拆成多个 Task 或 Pipeline 步骤；不要创建“排查并修复整个模块”这种长跑任务。

- prompt 只写目标、工作目录、修改范围、必要路径和验收条件，**作者填写的 prompt 最多 4,000 字符**；超限时 CLI、控制台 API 和 Pipeline 都会拒绝，必须先拆分。
- 不粘贴完整聊天记录、长日志、大文件或整份报告；保存成文件后只传路径与简短摘要。
- 每个 Task 启动独立的新 Agent 会话，不继承提交者聊天历史，也不扩展做相邻需求。
- 上游产物引用超过 1,000 字符时，完整内容自动保存到 `~/.tb/artifacts/PIPELINE_ID/STEP_ID.txt`，下游 prompt 只接收该路径，按需读取。

完整规则见 [AGENTS](<AGENTS.md>)。

## 让便宜模型干活：`tb run`、`tb wait` 与 `tb pipeline wait`

主要用 Codex / Antigravity 这类贵模型时，最省额度的方式是把它们留在「判断与规划」，把多文件调研、跑测试和小改动交回 TB 的便宜档位：

```bash
# 一条命令：只读调研 + 限工具预算，完整结果自动落盘到 ~/.tb/artifacts/tasks/<id>.md
tb run --tier low --readonly --max-tool-calls 40 --title '梳理调用链' \
  --prompt '阅读 config/worker 相关文件，梳理任务路由链路，返回 5 条以内结论与 file:line' \
  --workspace /path/to/repo --timeout 600 --json

# 分两步：先并行入队（需在配置中调高 worker_concurrency），再用 wait 批量收结果
tb enqueue --tier low --readonly --title '跑单测' --prompt '运行单测并只列出失败项' \
  --workspace /path/to/repo --accept-command 'python3 -m unittest discover -s tests' --json
tb enqueue --tier low --readonly --title '核对依赖' --prompt '汇总运行时依赖和外部 CLI 依赖' \
  --workspace /path/to/repo --json
tb wait TASK_ID_1 TASK_ID_2 --timeout 300 --json

# 流水线：提交后直接等整条结束并拿到 gate 结论
tb pipeline submit /tmp/fix.json --json
tb pipeline wait PIPELINE_ID --timeout 900 --json
```

完整用法（含给 Codex / Antigravity 的提示词片段、知识落盘索引与委派门槛）见 [cheap-model-delegation](<docs/cheap-model-delegation.md>)。

- **默认全部落盘（Obsidian 友好）**：每个结算任务都会把脱敏后的完整 Prompt/Result/Error 写成带 YAML Properties（`tags`、`aliases`、`project`、`parent`、`usage`）和双向链接（`[[INDEX]]`、`[[projects/<repo>]]`、`[[parent_task_id]]`）的 Markdown 笔记，默认落在 `~/.tb/artifacts/tasks/`，也可通过 `tb config set knowledge_dir ~/agent-memory/tasks` 直接写入独立 Obsidian 记忆库的 `tasks/` 目录。
- **护栏与安全**：`--readonly` 限制只读工具并在结算前校验工作区零脏改动；在子任务上下文（`TB_TASK_ID`）里默认禁止嵌套调用阻塞式 `tb run` 以防递归死锁；`tb run` 超时或中断时默认自动取消后台子任务。
- `tb wait` 在任务进入终态（done/failed/canceled）或需要人工介入（`needs_input`/`input_blocked`）时立即返回，超时返回 1（`--json` 模式下仍返回结构化 JSON）。档位就是价格档：`low` 适合多文件查事实、跑命令、总结日志；`mid` 适合小改动；`high` 留给必须的判断。
- **MCP 与 CLI 双管齐下**：`tb mcp` 提供零依赖的 stdio MCP Server，只暴露 5 个高内聚委派工具（`tb_explore`、`tb_delegate`、`tb_wait`、`tb_pipeline`、`tb_search_artifacts`），可在 Codex / Claude Code / Cursor / Antigravity 里直接作为原生工具挂载，免去拼 bash 与转义。配置方式见 [cheap-model-delegation](<docs/cheap-model-delegation.md#mcp-接入与-cli-双管齐下>)。

## 外部 Agent：列出、认领、提交

外部执行器不需要 DSH 配置，也不依赖特定 Agent 协议。典型流程是：

```bash
# --accept-command 按 shlex 拆成 argv；验收时不经过 shell。
tb enqueue --tier mid --title '修复测试' --prompt '修复并留下补丁' \
  --workspace /path/to/repo --manual \
  --accept-command 'python3 -m unittest discover -s tests -v'

tb available --tier mid --json           # 只看 pending，不认领
tb claim --tier mid --agent agent-a --json  # 原子 pending -> running
# 在返回的 workspace 中执行，保存 task id 和 attempt_id。
tb submit TASK_ID --attempt ATTEMPT_ID \
  --artifact 'branch:agent-a/fix；补丁说明或路径' --result-file result.txt
# 如果执行者明确失败：
tb fail TASK_ID --attempt ATTEMPT_ID --error '无法完成：原因'
```

`available` 和 `claim` 省略 `--tier` 时从唯一队列按到达顺序处理；指定 `--tier` 只过滤同一队列里的该档位任务。外部 `claim` 可以领取 manual 或普通 pending 任务，与 Worker 共用同一个 `FileLock` 原子状态转换；没有可领任务时 `claim` 退出码为 1，`--json` 输出 `null`。认领结果包含 `id`、`attempt_id`、`prompt`、`workspace` 和 `accept` 等交接字段。

`--artifact` 是自由文本，可写分支、路径或补丁说明，TB 不规定全局回复格式。`--result` 与 `--result-file` 二选一；省略时以 artifact 文本作为默认 `text` 验收的结果。提交先保存 artifact/result，再按该任务的 `accept` 独立验收。`--accept-command` 在 `task.workspace` 中运行，默认超时 120 秒，result 通过 stdin 传给命令。取消、显式失败或旧 Attempt 的提交会被拒绝。

验收成功才是 `done`。standalone 验收失败时任务为 `failed`，保留 artifact、result 和验收错误；Pipeline 步骤保持 `rejected` 语义，不放行下游。验收成功的 Pipeline 步骤会把 artifact 位置交给下游。实现细节见 [handoff-implementation](<orchestration/handoff-implementation.md>)。

## 可选：DSH Agent Worker 配置

DSH 是内置 Worker 的一种执行器，不是 TB 任务协议的一部分。`tb setup` 只是这个执行器的配置向导；其他执行器仍可配置，外部 Agent 主动接活也不依赖它。

`tb` 管任务队列、Pipeline、取消和日志；DSH 管 Agent、模型、凭据和工具。每次任务通过 `dsh --profile <profile> --json` 启动新的 Headless Agent，不接管桌面会话。

1. 运行 `tb setup`，依次配置 high / mid / low 三档的 `DSH_HOME` 和独立 Headless Profile（例如 `tb-agent`）。
2. 每档选择“跟随 Profile 默认模型”，或“从 DSH 注册的模型中选择”。向导会启动选定的 Profile 读取模型目录，不发送推理请求；读不到时可手动输入 Provider ID 和 Model ID。注册在目录中不代表凭据仍有效，切换后可试跑一条任务。
3. 确认保存。已有 Worker 可以稍后重启，避免中断手头的任务。

如果选定的 Provider 已在同一 DSH_HOME 的 Desktop Profile 中配置，但尚未写入目标 Headless Profile，CLI 和插件 Setup 保存时会同步该 Provider 的配置及凭据引用。

```bash
tb setup
tb enqueue --tier mid --title '连通性检查' --prompt '只回复 OK，不调用工具。'
```

**ChatGPT 订阅**：用基于 `@deepseek-ai/dsh-base` 和 `@deepseek-ai/dsh-headless` 的独立 Profile，启用 `credentials` 服务，并在该 Profile 安装 `dsh-chatgpt-sub`（例如 `dsh plugin --profile tb-agent add dsh-chatgpt-sub@0.11.5`）。使用已有 ChatGPT 绑定所在的 `DSH_HOME`。选择 `chatgpt-siwc` → `gpt-6.2-sol`（以账号实际目录为准）；不要复制桌面代理地址或 token。保持“跟随 Profile 默认模型”不会因为装了插件而自动切到 GPT。

DSH 命令默认自动查找；也可通过 `TB_DSH_COMMAND` 或 `workers.<tier>.dsh_command` 指定。旧的 `openai_compatible`、`stub` 和 DSH 密钥映射仍可运行；向导不会再配置 Chat Completions URL 或 API key，也不会删除旧的密钥文件。其他执行器继续通过 `tb config set` 配置。

与执行器无关的列出、认领和提交 CLI 已提供；TB 不复制 DSH 的任务板或子 Agent 编排。

每次执行都有独立 Attempt ID。事件与诊断保存在：

```
~/.tb/runs/TASK_ID/ATTEMPT_ID.events.jsonl
~/.tb/runs/TASK_ID/ATTEMPT_ID.stderr.log
~/.tb/runs/TASK_ID/runtime.json
```

`tb logs TASK_ID` 会显示 Session ID、工具调用次数及上述文件路径。`tb cancel TASK_ID` 先将任务标记为 canceled，再终止执行器进程组。Worker 收到停止信号时也会尝试终止当前执行器。

**工作区边界：** Agent 直接在 `--workspace` 指定目录中运行，默认是入队时的当前目录。`shared` 模式不复制工作区；`worktree` 模式的写步骤在独立 git worktree 中执行，收尾合并回主工作区后才算完成。临时目录也不是安全沙箱。只给 Agent 可信任务和允许修改的目录，重要仓库先提交或备份。

## 可选：DSH TB 控制台插件

`dsh-plugin/` 提供本机同源 `/api/tb-console` Host 和 Setup、Pipeline、Queue 三页控制台；Queue 页只展示唯一任务列表。插件只组合 TB 现有配置、任务文件、Worker 与 Pipeline 原语，不另建队列或调度器；纯 JavaScript，无 npm 依赖，也无需构建。

安装前确认仓库入口可执行，然后将插件目录加入 DSH Web Profile：

```bash
cd /absolute/path/to/tb
./bin/tb --version
dsh plugin --profile web add /absolute/path/to/tb/dsh-plugin
```

按 DSH 提示自行重启 Web/Desktop Profile。这里的安装与重启命令只是手动步骤，自动测试不会执行它们。

Desktop 不继承交互 shell 的 `PATH` 时，Host 按以下顺序定位 TB，并始终用 `execFile(..., ["api"], { shell: false })` 调用：

1. 非空 `TB_COMMAND`（一个可执行文件路径，不是 shell 命令片段）；
2. 相对插件包的 `../bin/tb`，且必须是可执行文件；仓库内安装即为 `/absolute/path/to/tb/bin/tb`；
3. 最后才回退到 Host `PATH` 中的 `tb`。

如果插件目录与仓库分开放置，可在 DSH Host 启动环境中显式设置 `TB_COMMAND=/absolute/path/to/tb/bin/tb`。更多故障排查见 [dsh-plugin/README](<dsh-plugin/README.md>)。

独立验收不读取或写入真实 `~/.tb`，也不需要模型凭据：

```bash
PYTHONPATH=. python3 orchestration/plugin_acceptance.py
```

该入口运行全部 Python 测试及 Host、Client 两个 Node 语法检查；真实 CLI API smoke 使用临时 `TB_DATA_DIR` 和 `HOME`。安装后的浏览器布局、交互与模型目录仍须在主会话做 GUI 验证。

## 先规划，再生成流水线

控制台首页的「创建流水线」和 CLI 的 `tb plan submit` 提交的都是**目标**，不是步骤图。目标先进入 high 档规划任务，由规划 Worker 产出规划 JSON；JSON 通过验收后，TB 才按规划生成中低档流水线并派发步骤。规划本身不执行下游任务。

规划状态：`planning`（规划中）、`dispatching`（生成流水线）、`dispatched`（已生成，带 `pipeline_id`）、`rejected`（规划未通过）、`failed`（规划执行失败）。`tb plan list` 查看最近规划，`tb plan show TASK_ID` 或 `tb logs TASK_ID` 查看详情；`tb tasks` 和 `tb available` 会把规划任务标成 `[plan]`。外部 Agent 仍可用 `tb claim` / `tb submit` 接手规划任务本身。

需要直接控制步骤图时，用 `tb pipeline submit FILE` 跳过规划；两条入口最终都进入同一个流水线调度器。

## Pipeline 与独立验收

`tb pipeline submit` 接收一张步骤图。没有未完成依赖的步骤会同时入队；某一步验收通过后，程序再入队被它解锁的步骤。验收写在每一步的 `accept` 里：`text`（结果非空）、`contains`、`fields`（JSON 字段）或 `command`（`argv` 退出码为 0）。任务跑完不等于这一步通过。

`tb pipeline delete ID` 会删除整条流水线、关联规划记录和全部步骤任务，包括已结束及旧版本未被步骤列表引用的关联任务；运行中的 DSH 任务会被取消，无关任务不受影响。控制台流水线详情页的“删除”按钮执行同一操作，并要求二次确认。

顶层 `workspace` 必填，是所有步骤的默认工作目录，步骤可以单独覆盖。TB 不再回退到 cwd，也不再为规划任务自动创建临时工作区：写文件的步骤总是落在你指定的目录里。`command` 验收默认在任务工作区运行，默认超时 120 秒；Agent 自称“测试通过”不能替代独立验收。

每一步还可以声明 `deliverables`：这一步会真实写入工作目录的文件路径（相对路径，禁止 `..` 和绝对路径）。结算时逐个检查文件是否存在，缺失就判为 `rejected`、下游不放行；通过后 `step.files` 记录已核对的文件和字节数，下游 prompt 会带上“交付文件：…”，不依赖模型自述。

用 `tb pipeline check ID` 查看目标核对报告和检查点。需要记录人工核对时使用 `--ack`，可用 `--note TEXT` 附一句说明。记录核对不会推进流水线。执行日志与交付物的入口见 [目标核对与产物](docs/goal-guardrails.md)。

### 工作区隔离与 scope

流水线支持两种工作区隔离模式，由顶层 `isolation` 字段选择，缺省 `shared`。

- `shared`：所有步骤共用主工作区。步骤结算时把 `scope` 之外的改动记入 `step.scope_outside`，控制台提示“这些路径不在声明的 scope 内 / 同目录并发写入，仅供参考”，**不判失败**，也不影响 `accept` / `deliverables` 的验收结论。
- `worktree`：要求 `workspace` 是 git 仓库，否则提交时报「worktree 隔离需要 workspace 是 git 仓库」。每个非 `read` 步骤入队时在主工作区执行 `git worktree add -b tb/<pipeline>/<step>`，任务执行目录指向该 worktree；验收通过后先提交到分支并记录 `step.commit`，失败或 `rejected` 的步骤保留 worktree、不提交。`read` 步骤与 `shared` 模式完全不变。

`worktree` 流水线收尾时必须把产物合并回主工作区，否则不算完成：

- 按拓扑顺序对每个已完成的 `write` 步骤执行 `git merge --no-ff`；冲突时 `merge --abort` 并置 `blocked`，`error` 列出冲突文件。
- 合并后在主工作区跑收尾验收（不是 worktree 里）。
- 用 `git merge-base --is-ancestor` 校验每个已完成 `write` 步骤的提交都已进入主 HEAD，漏合并即 `blocked`。
- 最后 `git worktree remove --force` 并 `prune`，分支保留；有残留时流水线同样不判完成。
- 收尾结果写入 `pipeline.merge = {merged, merged_at, leftover}`。控制台流水线详情显示隔离模式、已合并步骤数与合并时间；`leftover` 非空时醒目提示「有提交未并入主工作区」并列出残留 worktree。

独立分工的步骤可以声明 `"allow_failure": true`。这类步骤失败、被验收拒绝或取消后，会保留原状态、原因和独立 worktree。其他步骤可继续，依赖步骤会收到上游失败提示。收尾只合并通过验收的修改，保留的工作树记录在 `pipeline.merge.retained`。如果下游必须使用某个步骤的产物，让该上游步骤保持默认的必须成功。

### 流水线作为父上下文：目标、摘要与预算

一条流水线不只是步骤图，也是这条工作的**父**：它持有目标、每步的一行摘要和资源预算，把这三样东西在派发时注入子任务，而不是让每一步从零开始。

- **目标**：`goal`（缺省等于 `title`）。每个步骤的 prompt 开头都会带上「流水线目标」，子任务知道自己在为哪件事服务。
- **摘要**：步骤通过验收后，`step.summary` 只保留前 3 行、最多 300 字符；下游只拿到「已完成：a: …；b: …」这一行摘要，**不拿全文产物**。`pipeline.digest` 只保留最近 12 条，父上下文有固定上限，不会随产物膨胀。
- **预算**：`max_step_tool_calls`（缺省 200，`0` 表示不限）。预算会随任务下发给执行器：执行器在工具调用超出预算时**当场截停**进程并返回「超出工具调用预算: N > M，任务已截停」。计数只有一份：规范化 `tool_call` 事件与透传的步骤事件都按调用去重后累加，所以截停用的数和控制台显示的数一致。结算时超预算**不再覆盖验收结论**——执行本身失败的步骤用它解释原因，已通过验收的步骤保持 `done`，被拒的保留验收反馈，超预算只体现为 `tb pipeline show` 里的 `工具调用: N/M（超预算，仅提示）`。
- **上游改动文件**：某一步通过后，下游 prompt 会带上「改动文件（先读这些，不要全仓搜索）：…」，直接给到具体路径，省掉重新 grep 的轮次。
- **监督者（可选）**：流水线声明 `supervise: true` 后，每个写步骤完成后会派生一条只读判断任务（`supervise_tier`，缺省 mid），只看目标、摘要、改动文件与结果摘录，返回 `{结论: on_track|off_track, 摘要}`。判定 `off_track` 记入 `pipeline.drift`，**不改步骤状态、不自动重跑**——它是“父”的第二意见，最终仍由人确认。同一执行只会派生一次监督任务。

这样每个子任务拿到的是：目标 + 已完成的短摘要 + 自己的边界（“只完成这一步，不要重读上游产物”）。`tb pipeline show` 会显示目标、预算和每步摘要。

### 对失败步骤发起 AI 验收

界面上的「发起 AI 验收」为该次执行新建一条复核任务（默认 high 档，可在步骤详情里切到 mid/low，选择会被记住），把任务说明、结果、产物引用和原验收错误交给模型，按 `{结论, 证据, 摘要}` 返回 JSON，结论追加到 `step.reviews`。复核是第二意见，不是直接改判：`fail` 或 `inconclusive` 只留记录、步骤仍是 `rejected`；只有本次执行最新一次复核为 `pass`、复核任务与当前 attempt 匹配、且交付物齐全（worktree 步骤还需提交成功并记录 `step.commit`）时，步骤才自动改为 `done` 并放行下游，原拒绝原因保留在 `step.review_adoption.original_error`。复核任务本身是普通 TB 任务，可在队列中查看开始时间、结束时间、执行时长和日志，也可取消；Worker 因限流自动降档时，复核记录会标注实际使用的模型。依赖图的每张步骤卡片直接显示该步骤任务的执行时长，队列与任务详情同样显示开始、结束与耗时。删除流水线会一并删除复核任务；重跑失败步骤时保留历史复核记录。

```json
{
  "title": "修复并验证",
  "workspace": "/path/to/repo",
  "steps": [
    {
      "id": "fix",
      "title": "修复失败测试",
      "tier": "mid",
      "prompt": "检查代码并修复失败测试",
      "timeout_seconds": 900,
      "deliverables": ["tb/worker.py", "tests/test_worker.py"],
      "accept": {
        "type": "command",
        "argv": ["python3", "-m", "unittest", "discover", "-v"],
        "timeout_seconds": 120
      }
    }
  ]
}
```

验收命令通过 `argv` 启动，不经过 shell；只运行可信流水线中的命令。它继承 Worker 环境，不构成权限边界。

### 可重试的 Host 交付配置与回执

可信的直接提交方可以在 `tb pipeline submit` 文档中显式加入 `delivery`。`pre_merge`（合并前校验）和 `post_merge`（合并后回归）必填，`publish`（回写）可选；三者都复用 `type=command` 的 `accept` 结构。`argv` 是 1–16 个非空字符串的定长数组，不经过 shell，Host 不追加参数；每项最长 4096 字符，`timeout_seconds` 缺省 300、最大 1800。内置 Git 合并沿用现有 Host 实现，每次 Git 调用有独立超时。

```json
{
  "title": "验收后本地回写",
  "workspace": "/path/to/repo",
  "isolation": "shared_worktree",
  "accept": {"type": "files", "paths": ["result.txt"]},
  "delivery": {
    "pre_merge": {
      "type": "command",
      "argv": ["python3", "-m", "unittest", "tests.test_candidate"],
      "timeout_seconds": 300
    },
    "post_merge": {
      "type": "command",
      "argv": ["python3", "-m", "unittest", "discover", "-s", "tests"],
      "timeout_seconds": 600
    },
    "publish": {
      "type": "command",
      "argv": ["python3", "/path/to/local-fake-publisher.py", "/tmp/publish-state.json"],
      "timeout_seconds": 30
    }
  },
  "steps": [{"id": "write", "title": "写结果", "prompt": "写 result.txt"}]
}
```

执行顺序是 `pre_merge → 内置 Git merge → 原有 accept（如配置）→ post_merge → publish`。`shared_worktree` 的合并前命令在候选 worktree 中运行；单个 `worktree` 写分支也在该候选分支运行，多分支或 `shared` 模式则在主工作区做合并前检查。合并后命令与回写总在主工作区运行。只有回归成功才执行回写。`delivery` 只能来自直接提交 API/CLI；规划 proposal 和生成修订声明它会被拒绝，未配置 `delivery` 的旧流水线和 gate 行为不变。

回写命令通过环境变量接收 `TB_DELIVERY_IDEMPOTENCY_KEY`，另可读取 `TB_PIPELINE_ID`、`TB_DELIVERY_PHASE`、`TB_DELIVERY_TARGET`。幂等键由 Pipeline ID 和合并后 HEAD 决定，同一目标的重试保持不变；publisher 应按键去重。阶段结果持久化在 `pipeline.delivery_receipt`：

```json
{
  "status": "passed",
  "idempotency_key": "tb-delivery-pl-example-0123456789abcdef",
  "updated_at": "2026-12-12T00:00:00+00:00",
  "phases": {
    "pre_merge": {"status": "passed", "exit_code": 0, "summary": "pre_merge ok", "attempts": 1, "skips": 1},
    "merge": {"status": "passed", "exit_code": 0, "summary": "内置 Git 合并通过（1 项）", "attempts": 1, "skips": 1},
    "post_merge": {"status": "passed", "exit_code": 0, "summary": "post_merge ok", "attempts": 1, "skips": 1},
    "publish": {"status": "passed", "exit_code": 0, "summary": "publisher replay", "attempts": 1, "skips": 1}
  }
}
```

各阶段还保存 `target`、`started_at` / `finished_at` 和有界 `output`；合并阶段另存 `candidate`，配置了原有 `accept` 时回归阶段保存其摘要。重试时，同候选/目标已通过的校验、合并和回归会跳过，`skips` 增加而 `attempts` 不变；目标变化则重新执行。未配置回写时 `publish.status=skipped`。回写非零退出或超时无法证明外部是否已完成，因此标为 `needs_check` 并显示“待核对”；再次重试仍以原幂等键调用 publisher，已成功键应由 publisher 直接返回成功。命令无法启动标为 `failed`。每个阶段转换都会落盘，进程中断留下 `running` 时也可按同一回执恢复核对。

### 规划器输出假设与待确认问题

规划器提示词与 JSON 模板要求在每个计划头部显式输出补充信息摘要：

```json
{
  "title": "计划标题",
  "supplement_summary": {"text": "2 条假设，1 个待确认问题：…", "assumptions": 2, "open_questions": 1},
  "assumptions": ["缺少明确说明时采用的事实或边界"],
  "open_questions": [
    {"id": "q-1", "step_id": "step-id", "question": "…", "reason": "…",
     "expected_answer": "…", "default": "可选的安全默认值"}
  ]
}
```

- `supplement_summary` 必须在 `title` 之后、`assumptions` 之前，`text` 为 1–300 字，两个计数由 Host 按实际数组重算，避免摘要与内容不一致。
- `assumptions` 最多 8 条、每条 1–200 字，只写规划所依赖但目标/附件没有明确给出的事实、边界或取舍。
- `open_questions` 最多 3 个；每个问题有稳定的 `id`、`question`（≤300 字）、`reason`（≤200 字）、`expected_answer`（≤100 字），可选已有步骤 `step_id` 和安全 `default`。Host 把它写成 `kind=question`、`status=open` 的渠道记录，用户可执行 `tb supplement list <pipeline_id>` 查看，再用 `tb supplement answer` 回答。
- 计划与流水线文档只保存 `open_questions` 的 ID 引用和 `supplements_ref` 路径，不保存问题/回答正文；正文只在 `<TB_HOME>/supplements/<pipeline_id>/supplement.jsonl`。
- 步骤字段语义不变：每步仍是 `id`、`title`、`prompt`、`queue`、`needs`、`mode`、`accept`，1–16 步，`write` 步骤必须与所有其他步骤形成先后依赖。旧 proposal 缺省 `supplement_summary`/`assumptions`/`open_questions` 时分别按空摘要、`[]`、`[]` 兼容，无需迁移。

### 步骤执行前消费补充信息

每个流水线步骤被认领时，Worker 会在组装 prompt、启动子进程之前读取 `<TB_HOME>/supplements/<plan_id>/supplement.jsonl` 中尚未消费的 `note` 与 `answer`，把匹配当前 `plan_id` / `step_id` 的内容冻结到任务的 `supplement_context`。`step_id=null` 的计划级 note 会交付给首次消费时已存在且尚未启动的步骤，之后新增的步骤不继承；`step_id` 明确绑定的 note/answer 只进入该步骤。`open` 问题、已被 step 提问闭环消费的回答和已 `consumed` / `expired` 的记录不会被再次注入。

消费水位持久化在 `<TB_HOME>/supplements/<plan_id>/supplement-watermark.json`，按记录保存冻结目标、已消费 step 与 `consumed_at`。换行追加的 `consumed` 快照是渠道终态：步骤级记录在唯一目标消费后立即终态；计划级记录要等所有冻结目标都消费后才写 `consumed_at`。任务文件先保存本地快照，水位与渠道记录随后提交；若进程在两次写入之间退出，下一次认领会从任务快照修复水位，因此重启、retry 或换 Worker 都不会重复注入同一快照。没有补充文件的旧计划行为不变。

```bash
tb supplement add PLAN_ID '验收以 README 为准'   # 计划级 note
tb supplement list PLAN_ID                      # 查看 note / question / answer 状态
```

### 步骤提问与回答（可选）

流水线步骤可显式设置 `"input_enabled": true`，表示执行器在缺少关键参数时可以提问。执行器必须在任何工具调用或副作用之前，只返回一个结构化的 `input_request`（原生 DSH 事件或 terminal JSON），字段为 `field`、`question`、`reason`、`expected_answer`。Host 用真实的计划、step、task 和 attempt 标识把问题写入 `<TB_HOME>/supplements/<plan_id>/supplement.jsonl`，任务和 step 进入 `needs_input`，子进程退出并释放 Worker，不走失败或成功验收分支；依赖该 step 的下游仍保持 `waiting`。

```bash
tb supplement list PLAN_ID                 # 查看待答问题、归属 step、期限
tb supplement answer PLAN_ID QUESTION_ID '回答正文'
tb pipeline show PLAN_ID                  # 计划视图显示 needs_input 与问题
```

收到有效回答后，Host 先校验问题状态、期限和步骤契约，再把问答快照写入该步骤任务的 `input_context`；任务以新 `attempt_id` 重新入队，从步骤起点执行（不恢复旧进程）。没有回答时，默认 10 分钟到期后带显式 `【假设】` 继续（`source=assumption`）；若步骤用 `"input_defaults": {"field": "已批准的安全默认值"}` 声明了安全默认值，则使用该值并标记 `source=system_default`，不会静默放行。同一 step 同时最多一个 open 问题；每 step 最多 3 轮、每计划最多 10 轮（`轮次上限`，按计划与稳定 step ID 累计，不随 attempt、重试或修订清零）。重复问题按规范化内容哈希去重，不新增轮次；重复已消费缺口、已有工具副作用或契约变更不会自动重试。补充记录在写盘前对 password、token、api_key、Authorization 等敏感字段脱敏。旧步骤未设置 `input_enabled` 时行为完全不变，普通失败重试语义也不变。完整规则见 [guardrails](<docs/guardrails.md>)。

另一个取证示例：

```json
{
  "title": "漏洞 313",
  "steps": [
    {"id": "evidence-target", "title": "目标分支取证", "tier": "mid", "prompt": "只读目标分支", "accept": {"type": "fields", "fields": ["入口"]}},
    {"id": "evidence-pr", "title": "PR 取证", "tier": "mid", "prompt": "只读 PR", "accept": {"type": "fields", "fields": ["入口"]}},
    {"id": "judge", "title": "判定", "tier": "mid", "needs": ["evidence-target", "evidence-pr"], "prompt": "给出结论", "accept": {"type": "fields", "fields": ["结论"]}}
  ]
}
```

### 补充信息使用指南

什么时候用 note、什么时候等 question、如何回答，以及补充内容改变契约时如何触发增量修订，见 [supplement-usage](<docs/supplement-usage.md>)。其中包含三个真实场景，以及一段可从空目录复制的完整示例。

## 测试

测试使用假的 DSH JSON 进程，不需要 API key，也不会调用真实模型：

```bash
PYTHONPATH=. python3 -m unittest discover -s tests -v
```

### 暂停后补证据再修订

处理大范围任务时先把范围收敛成有界批次：规划器必须只纳入符合目标的条目（例如目标说“PR 中的记录”时排除没有 PR 的记录），单步 `items` 最多 8 项；标题会自动带上 `（N 项）`，任务 prompt 会列出本步精确 item，不再接受“共 181 条”这类无界单步。

需要补证据时，先暂停流水线，再通过补充信息通道修订剩余步骤：

```bash
tb pipeline pause PL_ID --note "补齐 PR 讨论与测试证据"
tb supplement add PL_ID "只审确有 PR 的 36 条记录，并提供 PR diff 路径"
tb plan revise PL_ID --prompt          # 打印增量重规划 prompt
tb plan revise PL_ID --candidate revise.json --apply
tb pipeline resume PL_ID
```

暂停会撤销尚未认领的任务；正在运行的 attempt 会自然结算，期间状态为 `pausing`，全部结算后为 `paused`。暂停状态下的修订只替换等待中的步骤，不会自动放行下游。

`tb plan show TASK_ID` 在规划已生成流水线时会直接打印完整步骤图；`--json` 同时返回 `pipeline` 字段。`tb plan revise PIPELINE_ID` 先读取 `<TB_HOME>/supplements/<pipeline_id>/supplement.jsonl` 中自上次修订后新到的 `note` / `answer`，输出仍可改的剩余步骤与冻结步骤；带上候选 JSON 后先做校验和差异预览，只有 `--apply` 才替换待运行任务。

```bash
tb plan revise PLAN_ID                         # 只输出修订上下文
tb plan revise PLAN_ID --candidate revise.json  # 预览修订后的计划与差异
tb plan revise PLAN_ID --candidate revise.json --apply
```

候选顶层包含 `reason`、可选 `base_revision`、`steps` 和可选 `merges`（如 `{"from":["docs-mac","docs-linux"],"into":"docs","reason":"…"}`）。已有步骤可以只写 `id` 和要改的字段；`steps` 输出的是完整计划顺序。

修订不重写整条计划：`done`、已消费补充快照、执行中/等待回答的步骤被冻结，不能删除或改写；通过已回答问题或 `confirmed_steps` 确认的步骤不能删除。其余步骤才允许增、删、改、重排。每次修订强制复用流水线校验：1–16 步；`write` 必须串行，其 `needs` 直接覆盖列表中此前所有步骤，且后续步骤必须依赖该 write；`read` 可并行；禁止 `command` 验收。应用时只删除被替换步骤的 `pending` 任务，绝不热换已认领的 attempt；补充记录推进为 `consumed`，修订差异与完整计划写入 `<TB_HOME>/artifacts/<pipeline_id>/revisions/rN.json`，并在流水线 `revisions` 历史中保留最近 20 条。旧流水线没有 `mode` 字段时按原 prompt 前缀识别读写，无需迁移。

完整规则见 [plan-revision](<docs/plan-revision.md>)。

覆盖工具事件、工作区修改、独立 Pipeline 验收、进程取消、执行与验收超时、缺失 final 事件，以及取消/过期 Attempt 的迟到结果防护。外部交接测试还覆盖无副作用的 available、并发认领唯一成功、manual 与 Worker 隔离、standalone 验收成功/失败、Pipeline 放行/拒绝下游、显式 fail，以及使用临时 `TB_DATA_DIR` 和 `HOME` 的 CLI 端到端流程。
