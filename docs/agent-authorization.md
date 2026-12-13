# 自动授权与交互降级方案

在 TB 中调用内置或外部 Agent / CLI 执行任务时，所有内置执行器均以**无伪终端（无 TTY）的非交互子进程**方式运行。因此，一旦底层 CLI 试图弹出权限确认框、目录信任提示、登录引导或口头追问，任务就会表现为**一直卡到超时（默认 900 秒）**或**直接报错退出**。

先给出核心结论：

1. **被卡住怎么办？** 先用 `tb pipeline show <PLAN_ID>`、`tb tasks --all --once` 和 `tb logs <TASK_ID>` 区分是**真挂起（`running` 无输出）**、**等待补充信息（`needs_input`，此时 Worker 已释放）**、**护栏阻塞（`input_blocked`）**还是**权限/凭据拒绝（`failed` / `rejected`）**；确认进程挂起时用 `tb cancel <TASK_ID>` 终止进程组，再按本文四类原因定向处置。
2. **能否自动授权？** **只能在受控边界内做“预授权 + 异步降级”，不能做全局无边界自动放行：**
   - **工具权限审批**：可在**工作目录（`workspace`）、显式路径范围（scope）或固定工具白名单**内预授权自动放行；超出边界的操作必须失败或转人工（`--manual`）。
   - **缺参数提问**：不能“自动伪造用户授权”，但可通过流水线步骤的 `input_enabled`、`input_defaults` 与 **10 分钟超时显式假设（`assumption`）**把同步阻塞转为异步问答与安全降级。
   - **登录或凭据失效**：**不能**由 Agent 自动授权，必须在宿主机预先完成登录或 Profile 凭据同步，并靠短超时探测快速暴露。
   - **订阅或额度限制**：**不能**绕过服务商配额；DSH 执行器会在档位间自动降级，显式选择的 `claude_cli` 则停在明确错误。

---

## 一、问题分类

表面上同样是“任务半天不动”或“莫名中断”，在 TB 非交互执行模型下实际对应四类截然不同的根因：

| 问题类别 | 触发根因 | 外部表现（为什么像“卡住”） | 能否自动授权 / 自动化处置 |
| --- | --- | --- | --- |
| **1. 工具权限审批** | 子进程无 TTY（`stdin` 为已关闭的 `PIPE` 或 `DEVNULL`），而 CLI 试图请求目录信任、命令执行或越界写入许可；或调用了白名单/沙箱外的工具。 | - 若 CLI 等待终端输入：静默阻塞至 `timeout_seconds`（默认 900 秒）后被 `SIGTERM`/`SIGKILL`。<br>- 若 CLI 非交互直拒：立即抛 `RuntimeError`（如 `permission_denials`、`denied_actions` 或无 `final` 事件）。 | **可受限预授权**：仅限工作目录与固定工具白名单内自动放行；越界动作禁止自动放行。 |
| **2. 缺参数提问** | 任务上下文缺少影响正确性或验收的关键业务参数，模型尝试反问用户。 | - 未开 `input_enabled`：模型瞎猜致验收失败、把提问当最终文本输出，或触发 `unexpected input_request event`。<br>- 已开 `input_enabled`：子进程退出、任务停在 `needs_input`；若外部未持续推进协调器（`coordinate`），过了 10 分钟也看似停在 `needs_input`。 | **不可自动越权，但可转异步降级**：用 `input_enabled` + `input_defaults` + 10 分钟超时显式 `【假设】` 继续。 |
| **3. 登录或凭据失效** | 本机未完成 CLI 登录、OAuth 会话过期、环境变量 API Key 缺失，或 DSH Desktop Profile 凭据未同步至 Headless Profile。 | - CLI 退回交互式登录/扫码引导时，因无 TTY 一直挂起到 900 秒超时。<br>- 或直接非 0 退出，在 `<ATTEMPT_ID>.stderr.log` 留下认证错误。（注：模型出现在目录中不代表凭据仍有效。） | **不能自动授权**：必须在宿主机人工完成登录或运行 `tb setup` 同步凭据引用，靠短超时连通性任务快速失败。 |
| **4. 订阅或额度限制** | 触发 429 限流、5 小时窗口或周配额耗尽、订阅插件未绑定 `credentials` 服务，或推理网关返回 `500/503`。此外启动期目录探测慢也易误判为卡住。 | - 启动期同步调用（如 DSH 插件安装 180 秒 / 模型目录发现 15 秒 / Provider 同步 10 秒）表现为启动无输出。<br>- 执行期重试或网关挂起拖长耗时，最终报 API / 配额错误。 | **不能绕过配额，可自动降档**：DSH 执行器会按配置依次尝试 lower 档位；显式选择的 `claude_cli` 失败则停在明确错误，不暗中换执行器。 |

> **附：两类易被误判为“授权卡住”的进程管道现象**
> - **孙进程持有 `stdout` 管道**：执行器若派生出脱离进程组的后台子进程并继承了 `stdout`，TB 读取线程可能因等不到 `EOF` 而阻塞。截止时间内已经收到的完整 `final`/`result` 会保留并进入验收，只有未收到终态结果的执行才按超时失败。
> - **缺乏空闲心跳拆分**：Worker 主循环按 `0.1` 秒轮询进程状态，但仅靠总截止时间（默认 900 秒）兜底；若把 `timeout_seconds` 配置得过大（例如数小时），任何交互挂起或网络假死都会被放大为近似无限等待。

---

## 二、现状说明

当前 `tb/config.py`（`DEFAULT_CONFIG`）与 `tb/plugin_api.py` **没有跨执行器的全局自动授权配置块**；所有内置执行器都在独立进程组（`start_new_session`）中无 TTY 运行，超时按 `task.timeout_seconds` → `workers.<tier>.dsh_timeout_seconds`（或 `resources.execution_timeout_seconds`）→ 默认 `900` 秒结算，首次执行与验收重试共享同一预算，超时先发 `SIGTERM`，`0.2` 秒后仍存活则 `SIGKILL`。权限拒绝后**不会自动重试或暗中降级到其他执行器**。

### 2.1 Claude Code CLI（`claude_cli`）：`acceptEdits` 与五工具白名单

TB 调用 `claude`（读取 `claude_cli.<tier>.claude_command`、`TB_CLAUDE_COMMAND`、`PATH` 或 `~/.local/bin/claude`，启动前将可执行文件目录前置到 `PATH`）时，固定传入以下参数：

```text
--print
--output-format stream-json
--verbose
--model <opus|sonnet|haiku 或自定义模型>
--permission-mode acceptEdits
--tools Read,Edit,Write,Glob,Grep
--strict-mcp-config
--setting-sources user
--disable-slash-commands
--no-session-persistence
[可选 --effort <low|medium|high|xhigh|max>]
[可选 --add-dir <artifacts / attachments / extra_workspaces 中存在的目录>]
```

- **无 TTY 与输入关闭**：`cwd=workspace`，`stdin=PIPE`；Worker 写入组装好的 prompt 后**立即关闭 `stdin`**，不存在任何终端交互通道。
- **权限模式与工具白名单**：固定使用 `--permission-mode acceptEdits`，**不传 `--dangerously-skip-permissions`，也不启用 `bypassPermissions`**。可用工具被严格锁死在 `Read,Edit,Write,Glob,Grep` 五个文件读写与搜索工具，**没有 `Bash`、`Task`、`WebFetch`**；`--strict-mcp-config` 且不提供 MCP 配置（即关闭全部 MCP 工具）；`--setting-sources user` 仅加载用户级设置；`workspace` 之外仅 `--add-dir` 显式附加的目录可读。
- **被拒与提问表现**：
  - `result` 事件中一旦 `permission_denials` 非空，立即抛 `RuntimeError("Claude Code CLI 有工具调用未获许可")`；`is_error`、`subtype != "success"`、退出码非 0（附 `stderr` 尾部 1200 字符）或无 `result` 事件均直接报错。
  - 若任务步骤需要跑构建、测试或 Git 命令却选了 `claude_cli`，模型无法调用 `Bash`，会反复受阻甚至消耗至接近超时（测试与校验应交由 TB Host 的 `--accept-command` / `accept.argv` 在外部执行）。
  - `claude_cli` 执行分支本身不原生发射 `input_request` 流事件；启用提问时，必须由上层调用方通过 `tb.step_input.from_final` 解析模型输出的单条 JSON 最终文本，否则该 JSON 会被当作普通交付文本处理。

### 2.2 DSH（`dsh`）：无 TTY 管道行为与 Headless Profile 权限托管

TB 调用 `dsh`（读取 `workers.<tier>.dsh_command`、`TB_DSH_COMMAND`、`PATH` 或 `/Applications/DSH Desktop.app` 内置 `bin.js`）时，参数固定为：

```text
--profile <wcfg.dsh_profile 或默认 headless>
[可选 --patch <run_dir/model-patch.json>]
--json
-
```

- **无 TTY 管道通信**：不分配伪终端，`stdin` 和 `stdout` 均为 `PIPE`，`stderr` 写入 `<attempt>.stderr.log`。Worker 将 JSON 任务写入 `stdin` 后立即 `close()`，从 `stdout` 消费 JSONL 事件流。
- **不传权限参数、无审批通道**：TB Worker **不向 DSH 传递任何权限模式或工具白名单参数**。工具可用性与审批策略完全取决于目标 Headless Profile（如 `headless` 或 `tb-agent`）的配置：
  - 若 Profile 中某工具仍要求交互确认，或首次使用触发交互提示，DSH 既拿不到终端输入，也没有回传 TB 审批的通道，最终要么卡到超时被杀，要么中断退出。
  - Worker 仅显式解析 `session`、`tool_call`、`input_request`、`final` 四类事件，不单独解析权限拒绝事件；工具被拒通常直接体现为进程退出码非 0 或 `RuntimeError("DSH 没有返回 final 事件")`，需结合 `.events.jsonl` 与 `.stderr.log` 定位。
- **无授权提问直拒**：DSH 原生支持上报 `input_request` 事件，但 Worker **仅在 `task.input_enabled` 为真且同一 attempt 尚未发过 `input_request` 时接受一次**；未开启 `input_enabled`、重复提问或与 `final` 同批出现时，直接抛 `ValueError("unexpected input_request event")`。

---

## 三、解决方案矩阵

针对交互卡死与自动授权诉求，推荐按**“预授权、收窄范围、失败可诊断、提问转异步”**四个维度组合治理，而不是粗暴放开全局权限：

| 策略维度 | 解决的问题类型 | 推荐做法（按执行器与 TB 编排层） | 核心收益 | 代价与取舍（Trade-offs） |
| --- | --- | --- | --- | --- |
| **1. 预授权**<br>（事前消除交互弹窗） | 工具权限审批、登录或凭据失效 | - **本机预登录**：提前完成 `claude` 登录；用 `tb setup` 初始化独立 DSH Headless Profile（如 `tb-agent`）并从 Desktop Profile 同步 Provider 与凭据引用；ChatGPT 订阅在独立 Profile 启用 `credentials` 服务并安装 `dsh-chatgpt-sub`。<br>- **按工具面选执行器**：纯代码/文档读写选 `claude_cli`（`acceptEdits` 预授权）；需自定义工具链选已关闭交互确认的 DSH Headless Profile；确需人工盯屏审批的高危任务加 `--manual` 走外部 `tb claim`。 | 彻底消除运行期 TTY 权限弹窗与首次登录挂起，无人值守顺畅运行。 | - `claude_cli` 无 `Bash`，不能在模型内跑测试。<br>- DSH Profile 预放行工具后，该 Profile 下所有任务共享该工具权限，需配合目录范围约束。 |
| **2. 收窄范围**<br>（用边界换自动化） | 工具权限审批 | - **锁死工作目录与写范围**：必填显式 `--workspace`，最小化 `extra_workspaces`（减少 `--add-dir`）；在 prompt 中明确允许修改的路径前缀（如 `仅允许修改 docs/`），配合 `deliverables` 与独立 `accept` 验收。<br>- **读写分离与单交付物拆分**：只读取证标 `mode: "read"`，写入串行标 `mode: "write"`；每个 Task 只做一个独立交付物（prompt ≤ 4,000 字符），将构建/测试命令移入 Host 侧 `accept.argv`。 | 让自动放行被严格限制在单仓库、单子目录和沙箱内，避免越界破坏；`claude_cli` 无需 `Bash` 也能闭环验收。 | 拆分步骤与编写独立 `accept` 命令有一定前期设计成本；Host 侧 `accept.argv` 自身不带沙箱，只能写可信命令。 |
| **3. 失败可诊断**<br>（快速失败替代假死） | 登录或凭据失效、订阅或额度限制、工具权限审批 | - **合理收紧超时**：连通性检查设 `--timeout 60`；常规任务按实际规模设置 `timeout_seconds` 或 `workers.<tier>.dsh_timeout_seconds`，禁止设超大超时掩盖挂起。<br>- **留存三件套日志**：统一通过 `tb logs <TASK_ID>` 检查 `runtime.json`、`<ATTEMPT>.events.jsonl`、`<ATTEMPT>.stderr.log`。<br>- **识别限流错误**：`.stderr.log` 中的 `429` / `RESOURCE_EXHAUSTED` / `quota` 特征会触发 DSH 档位降级，避免单档重试拖死队列。 | 把“傻等 900 秒不知所措”变成几十秒内明确的权限错误、凭据报错或自动降档执行。 | 超时设得过短可能误杀正当的长推理或大型测试任务，需按步骤复杂度分级设置（如探测 60s、常规 300–900s）。 |
| **4. 提问转异步**<br>（释放槽位 + 超时降级） | 缺参数提问 | - **事前已知信息**：直接 `tb supplement add <PLAN_ID> '...'` 写计划级 `note`。<br>- **运行期未知缺口**：对流水线步骤开启 `"input_enabled": true`，并为可预见字段配置 `"input_defaults"`。<br>- **契约变化**：回答若需改验收、依赖或权限，先结算当前等待，再用 `tb plan revise --candidate ... --apply` 增量修订未开始步骤。 | 子进程提问后立即退出并释放 Worker（`exit-and-requeue`）；10 分钟无人回答自动按安全默认值或显式 `【假设】` 推进，不卡死流水线。 | - 回答后以新 `attempt_id` 从步骤起点重跑（要求提问前零工具副作用）。<br>- 保守假设可能与真实意图有偏差，需在交付物审阅假设声明。 |

> **配置扩展落点原则**：若团队后续需要实现跨计划的提问自动批准规则，应在 `tb/config.py` 新增独立的顶层配置块（如 `authorization` 或 `input_guardrails`，采用默认拒绝 `deny-by-default`），并在 `docs/guardrails.md` 中定义作用域与审计规则；不要混入单一执行器配置块中。

---

## 四、复用现有 `input_enabled`、`input_defaults` 与 10 分钟超时假设

当任务卡在“需求细节不明确、缺关键参数”时，TB 已经内置了完整的**异步提问与超时降级护栏**（详见 [guardrails](<guardrails.md>) 与 [supplement-usage](<supplement-usage.md>)）。

需要注意：**`input_enabled` 和 `input_defaults` 是 Pipeline 步骤（`steps[]`）字段，不是 `config.yaml` 的顶层全局配置键**；护栏上限常量集中在 `tb/guardrails.py`，任何计划与步骤都不能自行突破。

### 4.1 工作机制与硬护栏

1. **零副作用前置提问**：步骤显式声明 `"input_enabled": true` 后，提示词会要求模型在缺少关键参数时，**必须在任何工具调用或副作用之前停止**，且只输出如下结构化请求（字段严格等于四项，非空，长度上限分别为 `64 / 300 / 200 / 100`，`field` 匹配 `^[a-zA-Z][a-zA-Z0-9_.-]{0,63}$`）：
   ```json
   {
     "input_request": {
       "field": "target_env",
       "question": "未指明配置模板的目标环境，应按 staging 还是 prod 生成？",
       "reason": "两种环境的域名与副本数不同，直接决定交付文件内容。",
       "expected_answer": "staging 或 prod"
     }
   }
   ```
   若发出 `input_request` 时 `execution.tool_calls` 已不为 0，Host 的 `park()` 会直接将任务置为 `input_blocked`（`input_request after tool calls: replay safety requires manual review`），拒绝自动重跑以防重复产生副作用。
2. **落盘脱敏、去重与释放 Worker（Exit-and-Requeue）**：
   - 请求先经 `redact_payload` 脱敏，再按规范化四字段的 SHA-256 `content_hash` 去重（去重先于轮次预算），随后检查硬护栏：**每步最多 3 次、每计划最多 10 次**（按计划 + 稳定 `step_id` 累计，不随重试或修订清零），并发开放问题**每步最多 1 个、每计划最多 3 个**。
   - 通过校验后，任务移入 `needs_input`，问题写入 `<TB_DATA_DIR>/supplements/<PLAN_ID>/supplement.jsonl`，冻结截止时间 `expires_at = 当前时间 + 10 分钟`。**此时执行器进程已退出，Worker 立即释放去处理队列中的其他任务，等待期不消耗步骤执行超时。**
3. **10 分钟内回答 vs. 10 分钟超时自动降级**：
   - **人工按时回答**：执行 `tb supplement answer <PLAN_ID> <QUESTION_ID> '<回答>'`（1–1000 字符），Host 写入 `input_context`（`source="user"`），任务以**新 `attempt_id`** 重新入队并从头执行。
   - **10 分钟到期无回答**（在下一次 `step_input.coordinate()` 协调循环触发时结算）：
     - **有 `input_defaults[field]`**：自动采用预设的安全默认值，生成 `default-*` 记录，标记 `source="system_default"` 并附带 `assumption` 字段。
     - **无 `input_defaults[field]`**：自动生成显式假设文本 `【假设】未在 10 分钟内收到回答，按原契约继续：<field> 保持现有信息，不引入新值；如不适用需人工更正。`，生成 `assumption-*` 记录，标记 `source="assumption"`。
     - 两种降级均会将问题推进为 `consumed` 并以新 `attempt_id` 重新入队；重试 prompt 明确告知模型该值**只是显式标注的假设而非用户授权**，要求保持原契约并在交付物中声明假设。
   - **自动阻塞转人工（`input_blocked`）**：同一已消费/已过期缺口重复提问（`repeated input gap`）、超出 3 次/10 次轮次上限、步骤契约变化、或拼接后的假设快照超出 prompt 预算（`assumption snapshot exceeds prompt budget`）时，不再盲目循环，立即阻塞交人工处理。

### 4.2 Pipeline 步骤配置示例（`pipeline.json`）

以下示例展示如何在流水线步骤中启用 `input_enabled`、预设 `input_defaults`、限定工作目录与独立验收命令（请将 `/path/to/workspace` 替换为实际工作区绝对路径）：

```json
{
  "title": "生成部署配置说明",
  "workspace": "/path/to/workspace",
  "steps": [
    {
      "id": "render-doc",
      "title": "撰写环境部署文档",
      "tier": "mid",
      "executor": "claude_cli",
      "mode": "write",
      "input_enabled": true,
      "input_defaults": {
        "target_env": "staging",
        "output_format": "markdown"
      },
      "prompt": "仅在 docs/ 下生成 docs/deploy-guide.md。若缺少 target_env 或 output_format 参数且上下文无法确定，在调用任何工具前按契约发起提问。",
      "timeout_seconds": 300,
      "deliverables": ["docs/deploy-guide.md"],
      "accept": {
        "type": "command",
        "argv": [
          "python3",
          "-c",
          "import pathlib,sys;p=pathlib.Path('docs/deploy-guide.md');sys.exit(0 if p.exists() and len(p.read_text(encoding='utf-8'))>200 else 1)"
        ],
        "timeout_seconds": 60
      }
    }
  ]
}
```

提交并跟进该流水线的操作命令：

```bash
# 1) 提交步骤图
tb pipeline submit pipeline.json

# 2) 查看步骤是否进入 needs_input 及 10 分钟截止时间（until ...）
tb pipeline show <PLAN_ID>
tb supplement list <PLAN_ID>

# 3a) 若在 10 分钟期限内人工确认，直接提交回答（立即触发新 attempt 重排队）
tb supplement answer <PLAN_ID> <QUESTION_ID> 'staging'

# 3b) 若无人值守不回答：满 10 分钟后协调器自动采用 input_defaults["target_env"]="staging"
#     （未命中字段则注入显式【假设】），并以新 attempt 重新入队继续执行

# 4) 若在步骤启动前就已知补充约束，无需等提问，直接提前注入计划级 note
tb supplement add <PLAN_ID> 'target_env 固定使用 staging，禁止写入任何真实密钥。'
```

### 4.3 执行器全局配置示例（`~/.tb/config.yaml`）

执行器命令、超时与额度自动换档保存在 `<TB_DATA_DIR>/config.yaml`（默认 `~/.tb/config.yaml`）中，示例均使用占位符：

```yaml
auto_start_workers: true
idle_timeout_seconds: 120
worker_concurrency: 1

workers:
  high:
    provider: dsh
    dsh_profile: headless
    dsh_timeout_seconds: 600
    api_key_env: TB_HIGH_API_KEY # 仅旧 openai_compatible 路由引用；DSH 凭据由 Headless Profile 托管
  mid:
    provider: dsh
    dsh_profile: headless
    dsh_timeout_seconds: 600
    api_key_env: TB_MID_API_KEY
  low:
    provider: dsh
    dsh_profile: headless
    dsh_timeout_seconds: 300
    api_key_env: TB_LOW_API_KEY

claude_cli:
  high:
    model: opus
    claude_command: /path/to/bin/claude
  mid:
    model: sonnet
    claude_command: /path/to/bin/claude
  low:
    model: haiku
    claude_command: /path/to/bin/claude

```

> **字段白名单约束**：
> - `claude_cli.<high|mid|low>` 仅支持 `model`、`reasoning_effort`、`claude_command` 字符串字段。
> - `claude_cli` 的权限标志由 Worker 固定注入，执行超时统一由任务/步骤的 `timeout_seconds` 或 `workers.<tier>.dsh_timeout_seconds`（及 `resources.execution_timeout_seconds`）控制。

环境变量只存引用名，宿主机注入占位示例（切勿把真实密钥写进配置文件、prompt 或回答记录）：

```bash
export TB_HIGH_API_KEY="<YOUR_HIGH_TIER_API_KEY>"
export TB_MID_API_KEY="<YOUR_MID_TIER_API_KEY>"
export TB_LOW_API_KEY="<YOUR_LOW_TIER_API_KEY>"
```

---

## 五、安全边界

自动授权的本质是**“在事先划定的隔离盒内免除重复按键”**，绝不是放弃访问控制。所有自动化配置必须严守以下安全边界：

1. **严格限定在工作目录（`workspace`）与显式 `scope` 内生效**：
   - Agent 直接在任务的 `workspace` 目录中运行；TB **不会自动复制仓库或生成隔离 git worktree**，Host 侧执行的 `accept.argv` 验收命令同样继承 Worker 环境、不构成安全沙箱。
   - 因此，任何预授权都只能覆盖受信任的目标 `workspace`、显式声明的最小 `extra_workspaces`（`--add-dir`）以及任务契约限定的路径前缀（如 `docs/`）。操作重要仓库前必须先完成 Git 提交或备份，验收命令只允许来自可信流水线。
2. **禁止全局绕过权限（严禁裸开跳过权限标志）**：
   - **Claude CLI**：保持 `--permission-mode acceptEdits` 与 `Read,Edit,Write,Glob,Grep` 五工具白名单，**禁止**传入 `--dangerously-skip-permissions` 或全局开启 `bypassPermissions`。
   - **DSH Headless Profile**：只为自动化专用 Profile（如 `tb-agent` / `headless`）开启任务必需的最小工具集，禁止在自动化 Profile 中预授权修改系统目录、`~/.ssh`、凭据库或任意外网外发敏感数据。
3. **`input_defaults` 与 `assumption` 不是权限放大器**：
   - `input_defaults` 仅代表特定业务字段在原契约下已批准的安全默认取值；10 分钟超时产生的 `assumption` 仅代表不引入新值的保守假设。
   - **禁止**通过 `note`、`answer`、`input_defaults` 或模型自拟的 `assumption` 扩大文件修改范围、绕过验收条件、批准安装系统级依赖或放宽执行器权限。涉及契约、范围或权限边界变更时，必须停下走 `tb plan revise` 并经人工确认后 `--apply`。
4. **单向收紧与副作用重放保护**：
   - 步骤级配置只能收紧安全范围，不能放宽全局约束；任何计划或步骤均不得调高 `tb/guardrails.py` 中的提问轮次（3 次/步、10 次/计划）与并发上限。
   - 一旦发生过工具调用（`execution.tool_calls != 0`），严禁借提问通道自动重跑，必须停在 `input_blocked` 由人工核查重放安全性。
5. **凭据隔离与全链路脱敏**：
   - 登录令牌、Cookie、私钥与 API Key 只能存放在宿主机凭据服务或环境变量中，严禁写入 prompt、`pipeline.json`、`input_defaults` 或通过 `tb supplement answer` 传入。
   - 尽管 `tb/guardrails.py` 会在落盘前对 `password`、`token`、`api_key`、`Authorization`、`cookie`、`session_id` 及 `sk-*`、`ghp_*`、`AKIA*`、JWT 等常见令牌统一替换为 `[REDACTED]`，操作者仍应只用占位符或引用名沟通配置。

---

## 六、可复制的排查清单与命令示例

遇到任务疑似卡住或报授权失败时，按下面 6 步清单在 1–2 分钟内完成定界与恢复（复制命令时将 `<TASK_ID>`、`<ATTEMPT_ID>`、`<PLAN_ID>`、`<QUESTION_ID>`、`/path/to/workspace` 替换为实际值）：

### 6.1 清单总览

- [ ] **第 1 步：看队列与 Worker 状态**——确认是 `running`、`queued`（Worker 未跑）、`needs_input`（等回答）还是 `input_blocked`（护栏拦截）。
- [ ] **第 2 步：若为 `needs_input` / `input_blocked`**——查 `supplement.jsonl` 待答问题与 `until` 期限；按时回答、等 10 分钟默认假设结算，或人工解除阻塞。
- [ ] **第 3 步：若为 `running` 长时间无进展或已 `failed`**——用 `tb logs` 打开 `runtime.json`、`.events.jsonl` 与 `.stderr.log`，搜索权限拒绝、认证错误、5xx 或孙进程残留。
- [ ] **第 4 步：核对执行器本机登录与路径**——用 60 秒短超时、零工具调用的探测任务验证 `claude_cli`、`dsh` 连通性。
- [ ] **第 5 步：核对订阅与限流**——从 `.stderr.log` 的 `429` / `quota` 特征确认是否触发 DSH 档位降级。
- [ ] **第 6 步：止损与降级接管**——`tb cancel <TASK_ID>` 杀掉卡死进程组；确需交互审批的任务改用 `--manual` 外部认领完成。

### 6.2 分步排查命令示例

#### 1. 区分“进程真挂起”与“异步等待输入”

```bash
# 查看全局队列计数（含 needs_input / input_blocked）与唯一 Worker 状态
tb status
tb list worker --once
tb tasks --all --once

# 若属于流水线，查看具体哪一步在等输入以及 10 分钟到期时间
tb pipeline show <PLAN_ID>
```

- 若 Worker 未运行且任务停在 `queued`/`pending`：执行 `tb worker start`。
- 若状态是 `needs_input`：子进程早已退出，**不是进程卡死**，跳到第 2 段处理。

#### 2. 处理异步提问（`needs_input` / `input_blocked`）

```bash
# 列出计划内所有 note / question / answer 及状态（open / answered / consumed / expired）
tb supplement list <PLAN_ID>

# 在 10 分钟期限内回答 step-question-*，系统会自动以新 attempt 重新入队
tb supplement answer <PLAN_ID> <QUESTION_ID> '使用标准库实现，不新增外部依赖'

# 若回答意味着要改验收标准或权限边界：先结算/取消当前等待任务，再写 note 并增量修订
tb supplement add <PLAN_ID> '后续步骤改为只读检查，不再执行外部命令。'
tb plan revise <PLAN_ID> --candidate revise.json
tb plan revise <PLAN_ID> --candidate revise.json --apply
```

#### 3. 诊断运行日志中的权限拒绝、无 `final` 事件或网关异常

```bash
# 查看任务最近一次 attempt 的 Session ID、工具调用数与日志路径
tb logs <TASK_ID>

# 查看进程组状态与当前执行器信息
cat ~/.tb/runs/<TASK_ID>/runtime.json

# 查看 stderr 尾部（定位登录失效、unknown model、API 500/429 等）
tail -n 80 ~/.tb/runs/<TASK_ID>/<ATTEMPT_ID>.stderr.log

# 在事件流中检索权限拒绝、错误或提问事件
grep -E 'permission_denials|denied_actions|input_request|error|final' \
  ~/.tb/runs/<TASK_ID>/<ATTEMPT_ID>.events.jsonl
```

常见日志特征对照：
- 出现 `permission_denials` / `Claude Code CLI 有工具调用未获许可`：任务试图在 `claude_cli` 中跑 `Bash`、MCP 或读写 `--add-dir` 之外的路径 → 将命令移入 `accept.argv`，或改派预配置好的 `dsh`。
- 出现 `DSH 没有返回 final 事件`：Headless Profile 弹出了未预授权的工具确认或凭据报错中断 → 检查 `.stderr.log` 与目标 Profile 工具权限设置。
- `.events.jsonl` 已产出 `result`/`final` 但任务最终 `TimeoutError`：子进程派生的后台孙进程未关闭 `stdout` → 修改任务指令禁止启动常驻后台守护进程。

#### 4. 60 秒短超时验证执行器登录态与配置（不傻等 900 秒）

```bash
# 查看当前生效的执行器配置（密钥字段已隐藏）
tb config show

# 验证 Claude CLI 可执行文件与最小非交互连通性（60 秒超时，不调用工具）
tb config set claude_cli.low.claude_command "/path/to/bin/claude"
tb enqueue --tier low --executor claude_cli --timeout 60 \
  --workspace /path/to/workspace \
  --title 'Claude 连通性检查' \
  --prompt '只回复 OK，不调用任何工具。'

# 验证 DSH Headless Profile 凭据同步与连通性
tb setup
tb enqueue --tier mid --executor dsh --timeout 60 \
  --workspace /path/to/workspace \
  --title 'DSH 连通性检查' \
  --prompt '只回复 OK，不调用任何工具。'
```

#### 5. 排查限流与降级

限流或配额错误会在 `.stderr.log` 中留下 `429`、`RESOURCE_EXHAUSTED`、`quota` 等特征；DSH 执行器会先尝试下一个档位，再明确失败。

```bash
# 查看任务日志中的限流/配额特征
grep -E '429|RESOURCE_EXHAUSTED|quota|eligibility' \
  ~/.tb/runs/<TASK_ID>/<ATTEMPT_ID>.stderr.log
```

#### 6. 紧急止损与转人工交互接管（`--manual`）

当某个一次性任务确实需要人工在终端里逐条审批高风险操作时，不要破坏全局自动化边界，应取消自动任务并改走 `--manual` 外部认领流程：

```bash
# 1) 取消卡住的自动任务（先标 canceled，再向执行器进程组发送终止信号）
tb cancel <TASK_ID>

# 2) 入队一条 manual 任务（不会触发自动 Worker，仅允许外部认领）
tb enqueue --tier mid --manual \
  --workspace /path/to/workspace \
  --title '需人工盯屏审批的迁移步骤' \
  --prompt '仅更新 docs/ 下的迁移记录并生成摘要。'

# 3) 在拥有真实 TTY 的人工会话中认领、执行并提交结果
tb claim --tier mid --agent manual-operator --json
tb submit <NEW_TASK_ID> --attempt <NEW_ATTEMPT_ID> \
  --artifact 'docs/migration-notes.md' \
  --result '已完成人工审批与文档更新'
```
