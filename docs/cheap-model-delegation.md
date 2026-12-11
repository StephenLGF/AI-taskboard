# 贵模型判断，便宜模型干活

适用场景：日常已经用 Codex / Antigravity 这类贵模型写代码，希望把「多文件调研、跑测试、总结日志、小改动」交给 TB 里配置的低价模型，减少贵模型额度与上下文消耗。

TB 的档位就是价格档，档位在**入队时**决定，之后由 DSH 用对应 provider 执行：

| 档位 | 典型通道 | 缓存命中（本机实测） | 适合的活 |
|---|---|---|---|
| `low` | `moark/auto` | 99.4% | 多文件查事实、跑测试、总结日志、列清单 |
| `mid` | `wanxiang/DeepSeek-V4.1` | 96.8% | 单文件小改、补测试、写样板 |
| `high` | `chatgpt-siwc/gpt-6.2-sol` | 计量约 0（最贵） | 只留给必须的判断、终验 |

一次 `low` 冒烟任务的实际消耗：42 秒、3 次工具调用、**fresh 21 tokens + cache read 36k + output 781**。

> **委派门槛**：单次 `rg`/`grep` 或读 1–2 个小文件，父 Agent 自己做只需要几十毫秒，不必付 40 秒冷启动成本；**需要通读 5+ 文件、跑长测试、多步排查、或独立小改动**时，派给 TB 才最划算。

## 默认全部落盘（支持写入独立 Obsidian Vault）

所有结算任务（`done` / `failed`）默认都会把脱敏后的完整 `Prompt` / `Result` / `Error` 写成 **Obsidian 友好** 的 Markdown 笔记：

- 存放目录由 `knowledge_dir` 控制（默认 `~/.tb/artifacts/tasks/`，也可指向独立共享记忆库的 `tasks/` 目录）：
  ```bash
  tb config set knowledge_dir ~/agent-memory/tasks
  ```
- 单条笔记：`<knowledge_dir>/<task_id>.md`（带 Obsidian Properties：`aliases`、`tags`、`project`、`parent`、`model`、`tool_calls`、`usage`，正文顶部自带 `[[INDEX]]` · `[[projects/<repo>]]` · `[[parent_task_id]]` 双向链接）
- 全局索引：`<knowledge_dir>/INDEX.md`（每条一行 `[[task_id]] · 标题 — 摘要 · [[projects/<repo>]] [status; tier; workspace; finished]`）

同时，`tb run` / `tb wait` 默认会把返回给父 Agent 的内联 `result` 截断在 **4,000 字符**以内（`--max-result-chars` 可调，`0` 为不截断），并始终返回 `result_path`、`result_truncated`、`result_chars`、`usage`，防止便宜模型吐长文反噬父上下文。

## MCP 接入（与 CLI 双管齐下）

`tb mcp` 是一个零依赖的 Python 标准库 stdio MCP Server，与 CLI 共用同一套队列、落盘索引、只读护栏与防死锁逻辑。只暴露 **5 个委派工具**（保持上下文精简）：

| 工具名 | 作用 | 默认策略 |
|---|---|---|
| `tb_explore` | 只读多文件调研 / 调用链梳理 / 日志排查 | `tier=low`, `readonly=true`, `max_tool_calls=40`, `timeout=600` 秒 |
| `tb_delegate` | 跑测试 / 构建验证 / 独立小改动 | `tier=mid`, 支持 `accept_command` / `async=true` |
| `tb_wait` | 批量回收多个 `async=true` 子任务 | 支持 `any=true`、`max_result_chars`、`cancel_on_timeout` |
| `tb_pipeline` | 直接提交内联 `spec` JSON 或等待已有 `pipeline_id` | 返回 `gate` 结论与各步摘要/`result_path` |
| `tb_search_artifacts` | 检索 `<knowledge_dir>/INDEX.md` 或按 `task_id` 读完整笔记 | 委派前先查 TB 任务缓存，避免重复调研 |

### 客户端挂载示例

- **Claude Code / Cursor / Antigravity**（`mcpServers` JSON）：

```json
{
  "mcpServers": {
    "tb": {
      "command": "/path/to/AI-taskboard/bin/tb",
      "args": ["mcp"]
    }
  }
}
```

- **Codex CLI**（`~/.codex/config.toml`）：

```toml
[mcp_servers.tb]
command = "/path/to/AI-taskboard/bin/tb"
args = ["mcp"]
```

> 可按需传 `["mcp", "--data-dir", "/path/to/data"]` 或通过 `TB_DATA_DIR` 指定数据目录；CLI（`tb run`/`tb wait`/`tb enqueue`/`tb pipeline wait`）与 MCP 操作同一份数据，随时混用。

## 四种用法（CLI）

### 1. 一条命令拿答案（最常用）

```bash
tb run --tier low --readonly --max-tool-calls 40 --title '梳理路由链路' \
  --prompt '通读 tb/worker.py 与 tb/config.py，总结执行器路由与降级顺序，返回 5 条以内要点与 file:line' \
  --workspace /path/to/repo --timeout 600 --json
```

输出 JSON：`{id, status, tier, title, result, result_path, result_truncated, result_chars, error, model, executor, tool_calls, usage, started_at, finished_at}`。`status=done` 时退出码 0；超长结果按需读 `result_path`；超时或 Ctrl-C 默认自动取消后台子任务（可用 `--no-cancel-on-timeout` 关闭）。

### 2. 并行发多件，再批量统一收

```bash
# 如需真正并发执行，先调高 Worker 并发槽位（默认 1）：
# tb config set worker_concurrency 3

tb enqueue --tier low --readonly --title '跑单测' --prompt '运行单测，只列出失败用例与报错首行' \
  --workspace /path/to/repo --accept-command 'python3 -m unittest discover -s tests' --json
tb enqueue --tier low --readonly --title '盘点配置项' --prompt '梳理 config.py 与 README 里的配置项差异' \
  --workspace /path/to/repo --json

# 批量等待（全部结束返回，或加 --any 任一完成即返回）
tb wait TASK_ID_1 TASK_ID_2 --timeout 600 --json
```

`tb wait` 在任务进入终态（`done`/`failed`/`canceled`）或需要人工介入（`needs_input`/`input_blocked`）时立即返回；超时返回 1，且 `--json` 模式下仍保证输出合法 JSON。

### 3. 小改动走流水线，贵模型只看 gate 结论

```bash
tb pipeline submit /tmp/fix.json --json
tb pipeline wait PIPELINE_ID --timeout 900 --json   # 直接等整条流水线结束，拿到 gate 与各步摘要/result_path
```

步骤全用 `mid`/`low`，每步声明 `deliverables` + `command` 验收；整条再挂 `accept` gate 收尾。

### 4. 贵模型自己规划，TB 执行

```bash
tb plan submit '目标描述' --workspace /path/to/repo
tb claim --tier high --agent codex --json          # 拿到规划任务与规则
# 贵模型产出 plan.json 后交回：
tb submit TASK_ID --attempt ATTEMPT_ID --artifact /tmp/plan.json --result-file /tmp/plan.json
```

规划任务的验收是 `{"type":"fields","fields":["title","accept","steps"]}`；通过后 TB 自动生成流水线，后续步骤按计划里的档位跑。

## 给外部 Agent 的硬约束

1. **一个任务只交付一个可独立验收的结果**；多件事拆成多条任务或流水线步骤。
2. **prompt ≤ 4000 字符**；长文本写进文件，prompt 只给路径，`--file` 可以读文件。
3. **调研/只读任务务必加 `--readonly` 和 `--max-tool-calls`**；`--readonly` 会限制写入工具并在结算时检查工作区零脏改动，违规直接拒收。
4. **在 `claim` 返回的 workspace 里干活**；`deliverables` 必须真实存在，验收会逐个检查。
5. **不要贴整份日志或整份文件**；TB 已默认落盘所有结果到 `result_path`，按需读取。
6. **禁止子任务递归调用阻塞式 `tb run`**：TB 会通过 `TB_TASK_ID` 记录 `parent_task_id`/`depth` 并默认拦截嵌套 `tb run`，防止递归套娃和单槽位 Worker 死锁。
7. **`--manual` 只给外部 `claim`**；`tb run` 不接受 `--manual`，不加 `--manual` 时 TB 内置 Worker 会直接领走。
8. **`--accept-command` 不经过 shell**，按 shlex 拆成 argv，默认 120 秒超时。

## 可以直接拷给 Codex / Antigravity 的片段

```markdown
## 交给 TB 的便宜模型

先查 `~/.tb/artifacts/tasks/INDEX.md` 看是否已有近期调研结论；单次 grep 或读 1-2 个小文件直接自己做。遇到下面这类重活时，交给 TB：

- 多文件调研 / 调用链梳理（只读）→
  `tb run --tier low --readonly --max-tool-calls 40 --title '<一句>' --prompt '<问题，要求要点+file:line>' --workspace <repo> --timeout 600 --json`
- 跑完整测试/构建并只要失败根因 →
  `tb enqueue --tier low --readonly --title '跑测试' --prompt '运行 X 并只列失败项' --workspace <repo> --accept-command '<命令>' --json`
  然后 `tb wait <id...> --timeout 600 --json`
- 单文件小改 + 补一条测试 →
  写一个两步 pipeline JSON（read: 定位，write: 改 + command 验收 + deliverables），`tb pipeline submit fix.json --json`，再 `tb pipeline wait <pipeline_id> --json`

规则：
- 一次只问一件事；prompt 不超过 4000 字符。
- 完整结果都落盘在 `result_path`；`result_truncated=true` 时按需读取文件，不要整份粘贴进对话。
- `status != done` 时读 `error`，不要自己猜。
```

## 反模式

- 用 40 秒的 `tb run` 代替 50ms 的单次 `rg`/`grep`：冷启动开销倒挂。
- 查事实不加 `--readonly` 和 `--max-tool-calls`：便宜模型可能顺手改代码或在循环里空转。
- 把「重构整个模块」丢给 `low`：便宜模型会跑很多轮，反而更慢更贵。
- 在 prompt 里贴整份文件或整段测试输出：轮数暴涨，缓存也救不回来。
- 用 `text`/`contains` 验收写步骤：等于模型自证，改成 `command` 验收。
- 让外部 Agent 生成的计划带 `scope` 越界改动：共享工作区下 scope 只作提示，多写并发用 `isolation=worktree`。

## 观测成本

```bash
tb tasks --status done --limit 20      # 看最近任务与耗时
tb logs TASK_ID                        # 单条任务日志（含 execution.usage / result_path）
```

每次运行的 token 明细会从 `~/.tb/runs/<task-id>/*.events.jsonl` 自动汇总进 `execution.usage`（`input_tokens` / `cache_read_tokens` / `cache_write_tokens` / `output_tokens` / `total_tokens` / `steps`），并随 `tb run --json` / `tb wait --json` 与 `result_path` frontmatter 一起输出。
