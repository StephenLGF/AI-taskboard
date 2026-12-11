# 补充信息护栏与降级策略

本说明对应 `guardrails.patch`，在已落地的补充信息通道、提问闭环、消费水位和增量修订之上补齐默认护栏。协议数据仍保存在 `supplement.jsonl` 的八字段记录中，不新增必填字段，也不需要迁移旧计划。

## 1. 默认值

| 护栏 | 首版默认 | 计数口径 |
| --- | --- | --- |
| 每步提问上限 | 3 次 | 按计划 + 稳定 `step_id` 累计所有 `step-question-*`，包含 `open`、`answered`、`consumed`、`expired` |
| 每计划提问上限 | 10 次 | 同一计划内全部 `step-question-*`；规划阶段的问题批次不占执行轮次 |
| 默认等待超时 | 10 分钟 | 从问题落盘时开始计算；不占 worker，也不延长步骤执行超时 |
| 并发开放问题 | 每步 1 个、每计划 3 个 | 仍保持原设计，避免同一缺口并发等待 |
| 重复问题 | 按内容哈希去重 | 规范化 `field`、`question`、`reason`、`expected_answer` 后计算 SHA-256 |
| 未回答降级 | 带 `assumption` 继续并显式标注 | 到期后使用已批准默认值或保守假设，不再静默阻塞 |
| 敏感字段 | 落盘前脱敏 | 问答、note、问题载荷、任务侧 `input_wait` 全部经过同一脱敏入口 |

`轮次上限` 指每步 3 次、每计划 10 次这两条硬上限。计数按计划与稳定 step ID 累计，**不随 attempt、普通重试、重新认领或增量修订清零**；修订若替换 step，沿用同一 step ID 的已用轮次。

## 2. 判定顺序

执行器在工具调用或副作用之前发出 `input_request`。Host 在计划锁与通道锁内按以下顺序判定：

1. **内容哈希去重**：同一步骤已存在相同哈希的问题时，不新增记录，也不占新轮次。
   - 状态为 `open`：复用原问题与期限，任务重新进入 `needs_input`。
   - 状态为 `answered`：复用原回答，由 `coordinate` 写入快照并重新入队。
   - 状态为 `consumed` / `expired`：视为重复已消费缺口，`input_blocked` 并交人工处理，不自动重放。
2. **轮次上限**：每步 3 次或每计划 10 次用尽时，拒绝新问题并进入 `input_blocked`，错误原因包含“轮次上限”。
3. **并发上限**：同一步已有 `open` 问题，或计划内 `open` 问题已达 3 个时，拒绝并发提问。
4. **落盘**：写入带 `content_hash` 与 `expires_at` 的 `question` 记录；任务保存同一份已脱敏的 `input_wait`。

去重先于预算，因此模型重复问同一个缺口不会把轮次刷满；但已消费的同一缺口仍按重放安全规则阻塞，不会自动循环。

## 3. 超时与 assumption

到期后由独立于执行进程的 `coordinate` 结算，不需要原 worker 存活：

- 步骤配置了 `input_defaults[field]`：使用该已批准值，`source=system_default`，同时写入 `assumption` 字段。
- 没有配置默认值：生成显式文本 `【假设】未在 10 分钟内收到回答，按原契约继续：<field> 保持现有信息，不引入新值；如不适用需人工更正。`，`source=assumption`。
- 两种路径都会写入一条 `answer` 记录（`default-*` 或 `assumption-*`），把问题推进为 `consumed`，任务以新 `attempt_id` 重新入队。
- 执行 prompt 的 `input_context` 同时包含 `source` 与 `assumption`，并附带说明“assumption/system_default 是显式标注的假设，不是用户回答”；模型必须在交付物中标明假设，不能静默改写契约。
- 到期后的人工回答会被拒绝；取消、契约变更或快照超出 prompt 预算仍按原规则阻塞，不伪造成功结果。

## 4. 敏感字段脱敏

所有写入都经过 `tb/guardrails.py` 的 `redact_payload`，并在 `tb/supplements._build_record` 落盘前统一执行，因此规划器、CLI、执行器三条写入路径不会绕过：

- JSON 载荷按字段递归脱敏：`password`、`passwd`、`pwd`、`secret`、`token`、`access_token`、`api_key`、`access_key`、`private_key`、`authorization`、`cookie`、`credentials`、`session_id` 等键整体替换为 `[REDACTED]`。
- 自由文本覆盖 `password=...`、`token: ...`、`Bearer ...`、URL 内嵌密码、私钥块，以及 `sk-*`、`ghp_*`、`xoxb-*`、`AKIA*`、`AIza*`、JWT 等常见令牌形态。
- `park` 在把请求写入任务 `input_wait` 前先脱敏；回答在写入 `input_context` 前已从已脱敏的记录读取。磁盘上的 `supplement.jsonl` 与任务 JSON 都不保留原文。
- 脱敏只影响持久化和注入内容，不改变问题状态机、轮次计数或验收标准。

## 5. 降级边界

| 场景 | 行为 |
| --- | --- |
| 到期无回答 | 带显式 assumption 继续；有已批准默认值时优先使用默认值 |
| 每步 3 次 / 每计划 10 次用尽 | `input_blocked`，原因含“轮次上限”，交人工决定是否另开计划或修订 |
| 同一步已有 open 问题 / 计划内 3 个 open | 拒绝新问题，不并发等待 |
| 相同内容哈希、已回答但未消费 | 复用原回答并重新入队，不新增轮次 |
| 相同内容哈希、已消费或已过期 | 阻塞为重复缺口，不自动重放 |
| 提问前已有工具副作用 | `input_blocked`，保留诊断，要求人工核对重跑安全性 |
| 步骤契约已变化 | 问题与回答转为 `expired`，任务阻塞，交增量修订或人工决策 |
| 假设快照超出 prompt 预算 | 阻塞，不截断成可能误导的契约 |

## 6. 兼容性

- 旧问题记录没有 `content_hash` 时，从 JSON 内容重新计算；旧计划无新增必填字段。
- 未启用 `input_enabled` 的旧步骤不进入本护栏，普通失败重试、取消和验收不变。
- 计时器、状态推进和记录仍是追加式；已有 `consumed` / `expired` 终态不被迟到记录回退。
- 护栏常量集中在 `tb/guardrails.py`，计划与 step 不能自行提高上限。

## 7. 测试

新增 `tests/test_guardrails.py`，每条护栏一条独立单元测试：

1. `test_default_wait_timeout_is_ten_minutes`
2. `test_per_step_question_limit_is_three`
3. `test_per_plan_question_limit_is_ten`
4. `test_duplicate_question_is_deduped_by_content_hash`
5. `test_unanswered_question_uses_labelled_assumption`
6. `test_sensitive_fields_are_redacted_before_persist`

原 `test_step_input.py` 的无默认值超时用例同步改为断言 assumption 继续，完整套件共 124 项通过。
