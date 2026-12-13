# DSH TB Console

这是 TB 的本机 DSH 插件：Node Host 提供同源 `/api/tb-console`，浏览器 Client 管理真实任务、Worker、Setup 和 Pipeline。TB 仍由 `handoff/store/worker/pipeline` 决定任务交接与调度；插件没有第二套队列，也不复制 DSH 的 Agent 编排。

默认读取当前用户的 `~/.tb/`。设置 `TB_DATA_DIR` 可显式切换数据目录；测试必须同时使用临时 `TB_DATA_DIR` 和临时 `HOME`。

## 本地安装（由用户自行执行）

> 本次代码实现与测试没有执行下列安装命令，也没有安装或重启 DSH。

1. 准备 Python 3 和本仓库的可执行入口，并确认真实 CLI 可用：

   ```bash
   cd /absolute/path/to/tb
   ./bin/tb --version
   ```

   Host 不依赖 Desktop 继承交互 shell 的 `PATH`，而是依次选择：非空 `TB_COMMAND`；相对本插件目录的 `../bin/tb` 可执行文件；最后才是 Host `PATH` 中的 `tb`。在仓库内安装时，第二项会自动命中 `/absolute/path/to/tb/bin/tb`。

   如果插件目录与仓库分离，或需要覆盖入口，请在 DSH Host 启动环境中设置：

   ```bash
   export TB_COMMAND=/absolute/path/to/tb/bin/tb
   ```

   `TB_COMMAND` 是一个可执行文件路径，不是 shell 命令片段。Host 使用 `execFile(command, ["api"], …)`，显式 `shell:false`。

2. 将本目录安装到 DSH Web Profile：

   ```bash
   dsh plugin --profile web add /absolute/path/to/tb/dsh-plugin
   ```

3. 按 DSH 的提示自行重启 Web/Desktop Profile。插件是纯 JavaScript，无 npm 依赖、无需构建；`package.json` 导出 Host `.` 和 Client `./client`，`cordis.patch.yml` 负责挂载 Node Host。

## 验证

### 不接触真实数据的自动测试

在仓库根目录运行：

```bash
PYTHONPATH=. python3 orchestration/plugin_acceptance.py
```

该入口运行全部 Python 测试，并用 DSH 随附 Node 分别执行 `node --check dsh-plugin/index.js` 与 `node --check dsh-plugin/client.js`。`tests/test_plugin_api.py` 为每个用例创建临时 `TB_DATA_DIR` 与 `HOME`，并关闭自动 Worker，覆盖 Host API 与错误 envelope。`tests/test_plugin_integration.py` 进一步执行真实 `bin/tb api` 全动作 smoke，检查临时目录中的 Queue/Pipeline 文件、Setup 默认空模型与配置保留、Client/Host/CLI 动作静态对齐，以及 `TB_COMMAND → ../bin/tb → PATH` 的命令解析优先级。

也可手动验证单请求协议（以下目录均为临时目录）：

```bash
TMP_ROOT="$(mktemp -d)"
mkdir -p "$TMP_ROOT/home"
printf '%s' '{"action":"overview"}' | \
  HOME="$TMP_ROOT/home" TB_DATA_DIR="$TMP_ROOT/data" PYTHONPATH=. \
  python3 -m tb api
```

stdout 应只有一行 `{"ok":true,"data":…}`。失败同样是一个 JSON：`{"ok":false,"error":{"code":"…","message":"…"}}`。

### 安装后的人工验证（不发送推理请求）

1. 打开 TB 控制台。首页左侧是历史对话侧边栏，点任意一条即可回看它的完整处理过程（收到目标 → 高档拆解 → 生成流水线 → 每个步骤的执行状态）。历史对话是只读的，底部只显示「正在查看历史对话」和「＋ 新建对话」；点它才会出现输入框，所以不会误以为能往旧对话里追加消息。工作目录必填：流水线会在这个目录里读写文件，TB 不再自动创建临时工作区（留空会被拦下并提示）。也可用文件选择器、拖放或粘贴图片加入附件。图片保留原文件；支持视觉的 DSH 模型可读取照片，macOS 会尽量为带字图片生成本地文字识别结果。流水线页左侧是可搜索的历史列表，右侧是依赖图；队列按 high、mid、low 三个模型档位并排显示，档位不是优先级。
2. 检查 models 目录来自当前 Host 的 `ctx.llm.listProviders()` 与 `await ctx.llm.listModels(provider)`；某个 Provider 失败不应拖垮其他 Provider。
3. 保持模型为空并保存，确认配置仍表示“跟随 Profile 默认模型”，已有的其他字段与秘密没有被覆盖或显示。
4. 创建 manual 任务后，从外部 Agent 使用 `tb available` / `tb claim` 接活；插件不会为 manual 任务自动启动 Worker。
5. 打开已有流水线，或在测试环境点“填入分叉示例”检查配置后再提交。依赖图默认占满详情区域，节点只保留步骤名和状态；较宽的图可横向滚动。点击「交付成果」进入独立视图，不挤压 Canvas，画布保持挂载，返回后缩放和平移不重置。交付视图逐步显示队列、任务 ID、执行时长、改动计数、相关链接和文件，有交付文件时不渲染 `artifact` 文字摘要，无文件的纯分析/判断步骤保留文字结论；点图节点仍可打开任务 ID、验收条件、产物、开始/结束时间与执行时长，并在「已核对文件」下方按新增/修改/删除列出工作区变化的相对路径（每类最多 20 条，更多时显示剩余数量）。涉及真实 Worker 启停前，先确认没有重要任务正在运行。
6. 让一步验收失败后打开该步骤详情：会显示“原验收记录”和「发起 AI 验收」。点击会新增一条 high 档复核任务；结论与逐条证据出现在步骤详情里，步骤仍保持 `rejected`，下游不会被放行。
7. 有顶层 `accept` 的流水线会在全部步骤完成后执行收尾验收，「交付成果」视图显示「收尾验收 通过/失败」；失败时附带 `gate.output` 的最后一行（最多 200 字符），流水线进入 `blocked`。步骤详情在「交付物」旁显示 `scope` 改动范围，未声明时显示「不限」。验收与隔离信息不占用 Canvas 图区。

## 首页对话状态

- `overview.plans[*].progress` 包含 `state`（状态）、`done`/`total`（已完成/总步骤数）、`attention`（阻塞项，含 `id`、`title`、`status`、`error`）。
- 还包含 `retryable`（可否重跑）、`review_step`（可复核步骤）、`started_at`/`finished_at`/`updated_at`（开始/完成/最近更新时间）、`outputs`（交付产物）与 `drift`（`signals`、`goal_check`）。
- 历史对话列表会高亮阻塞、等待回答、失败和验收未通过的对话并显示原因；侧边栏“需处理流水线 N”统计待处理流水线，复核中不计入。
- `retryable` 为真时，列表内“重跑”调用 `pipeline_retry`；“AI 验证”调用 `step_review`，仅对 `rejected` 步骤提供。
- 详情显示开始时间、完成时间（未完成时显示当前状态）和总用时；进行中按当前时间计时，完成后以 `finished_at` 截止。
- 对话时间线把每步的交付文件和相关链接放在该步骤下方，有交付文件时不渲染 `artifact` 文字摘要，无文件的纯分析/判断步骤保留文字结论；Host 落盘的 `artifacts/...txt` 引用会识别为成果文件并显示路径，不再重复展示整段引用说明；文件仍通过对应任务的安全预览打开，不再集中堆叠产物，也不再只展开前 6 步。流水线完成后单独追加“最终成果”回复卡，汇总完成步骤、文件数量、验收状态、完成时间和结果摘要；未配置收尾验收会明确标注，不把执行结束自动写成验收通过。
- Codex 等外部入口直接创建的流水线没有首页对话记录，因此详情页提供独立的「交付成果」视图，直接读取完整 `pipeline.steps`，复用相同的逐步交付和最终成果组件，不依赖 `plan`。步骤结果、说明或公开链接字段中明确出现的 HTTP(S) URL 会显示为「相关链接」，飞书域名显示「打开飞书」，最终卡同步去重汇总；外链在新标签页以 `noopener noreferrer` 打开，不根据 app/table/record ID 编造 URL。

## 隔离模式与 scope 提示

- `shared`（缺省）：所有步骤在同一工作目录执行，`scope` 只做提示。步骤结算时若有改动超出 `scope`，会记录到 `step.scope_outside`；步骤抽屉照常列出这些路径，并明确文案为“同目录并发写入，仅供参考”，不把它当成失败，也不改变 `accept`/`deliverables` 的验收结论。
- `worktree`：每个非 `read` 步骤在独立 worktree 和分支中执行。收尾必须按拓扑顺序合并回主工作区，再跑收尾验收；合并前会校验每个已完成步骤的提交都已进入主 HEAD，结束后清理全部 worktree，有冲突、漏合并或残留时流水线进入 `blocked`。流水线详情显示隔离模式、已合并步骤数与合并时间；出现 leftover 时用醒目文字提示「有提交未并入主工作区」。

## API 与故障排查

- GET：`overview`、`models`、`task?id=…`、`file?id=…&path=…`、`pipeline?id=…`。
- POST：`save_setup`、`enqueue`、`cancel`、`worker_start`、`worker_stop`、`pipeline_submit`、`pipeline_resume`、`pipeline_delete`、`pipeline_retry`、`step_review`、`task_retry`、`plan_submit`。
- `file` 只读读取任务工作目录内的相对路径，供首页各步骤的「本步交付」和任务详情的「交付物 / 文件」点击预览；流水线的「交付成果」视图与步骤抽屉统一调用 App 根节点的全局 `FilePreview` 弹窗，使用与首页相同的预览组件。Host 落盘产物也可点击：仅当 `host_artifact=true` 且路径严格对应当前任务的 `artifacts/<pipeline>/<step>.txt` 时读取，跨 Pipeline、跨步骤、其他扩展名、相对路径与符号链接逃逸均拒绝。JSON 格式化显示，内容最多 256 KB，二进制文件只返回标记，普通文件预览的 `..`、绝对路径和符号链接逃逸一律 `BAD_REQUEST`。
- `step_review` 只接受 `rejected` 步骤：它为这一次执行新建一条复核任务（默认 high 档，可用 `queue` 显式降级到 mid/low），把任务说明、结果、产物引用和原验收错误写成证据包，模型以 `{结论, 证据, 摘要}` JSON 复核后写回 `step.reviews`。复核通过并确认匹配当前执行且交付物齐全后，保留原拒绝记录并自动派发下游。复核期间重复提交会返回 `STATE_CONFLICT`。复核任务和其他任务一样显示开始、结束时间与执行时长。
- `GET /api/tb-console/events` 通过 SSE 通知已落盘的状态变化。控制台收到通知、恢复可见或重连时重读 `overview`，并保留定期补读。
- 高级额度不足时不必等重置：步骤详情里的「复核档位」可切到中级/低级，选择会被记住；如果 Worker 自己触发了额度降级，复核记录里会标注「额度不足，已自动改用 …」。
- 任务摘要（overview）新增 `started_at` 与 `finished_at`；队列用 `started_at → finished_at` 计算执行时长，运行中的任务持续计时到下一次轮询。
- `plan_submit` 只把目标交给高档规划。规划 JSON 通过现有验收后，才生成中低档流水线；非法规划不会派发。CLI 用 `tb plan submit GOAL` 走同一条规划流程，`tb plan list|show` 查看规划状态。Codex / DSH 仍可用原有 `tb claim` / `tb submit` 交接，包括接手高档规划任务。
- 普通请求体上限 1 MiB。附件规划通过 `?action=plan_submit` 提交，最多 8 个附件、合计 10 MiB，编码后请求上限 14 MiB。附件保存于 TB 数据目录，规划与下游任务按路径读取。CLI 默认执行超时 20 秒，可在 DSH Host 环境中用 `TB_API_TIMEOUT_MS` 设置为 1000–120000 毫秒。
- `TB_UNAVAILABLE`：找不到 `tb`，检查 `TB_COMMAND`、插件旁的项目 `bin/tb` 是否可执行，以及最后的 Host `PATH` 回退。
- `TIMEOUT`：操作超过限制；先检查 Worker/进程状态，不要盲目重复写操作。
- `CONFIG_CONFLICT`：配置已被其他窗口或 CLI 更新，刷新后重试。
- 其他 `BAD_REQUEST`、`NOT_FOUND`、`STATE_CONFLICT` 和 `INVALID_JSON` 均以相同错误 envelope 返回。

接口拒绝跨源浏览器请求，响应禁用缓存。overview 的任务摘要采用字段白名单，不包含 prompt、workspace、result 或任意任务元数据；Setup 响应不返回凭据。保存时仅更新契约中的 DSH 字段，并通过最新配置重读、additive merge 与 revision 检查保留未知字段和已有秘密。
