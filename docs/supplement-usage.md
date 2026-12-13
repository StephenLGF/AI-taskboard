# 补充信息使用指南：note、question 与增量修订

本文是补充信息通道的操作手册：什么时候主动提交 `note`，什么时候应该等执行器发 `question`，收到问题后怎么回答，以及补充内容改变计划契约时如何用 `tb plan revise` 做增量修订。协议和运行规则见 [guardrails](<guardrails.md>)、[plan-revision](<plan-revision.md>)；本文只讲怎么用。

先记住一条分界：

- **`note` / `answer` 是内容，不是契约。** 它们进入步骤的输入快照，但不会自动改写 prompt、依赖、验收或权限。
- **契约真的变了，才做增量修订。** 只补参数、路径或解释时，不要重写计划。
- **`question` 是执行器发起的等待，不是失败。** 任务进入 `needs_input` 后 worker 已释放，回答后以新 attempt 继续。

## 1. 先判断走哪条通道

| 你面对的情况 | 用什么 | 结果 |
| --- | --- | --- |
| 你已经知道一个缺失的约束、路径、环境事实，想先告诉后续步骤 | `tb supplement add` 提交 `note` | 记录 `answered`；步骤认领时注入 `supplement_context`，消费后 `consumed` |
| 信息会改变交付物、验收、依赖、执行前提或权限，且受影响步骤还没开始 | `note` 或 `answer` + `tb plan revise` | 只改剩余步骤，冻结已完成/已消费/执行中步骤 |
| 执行器跑到一半，缺一个只有它能说清的关键参数，且没有安全默认值 | 等它发 `question`，不要猜 | 任务 `needs_input`，计划 `waiting_input`；worker 释放 |
| 已经看到 `open` 问题 | `tb supplement answer` | 写入回答；同契约则以新 attempt 重跑，契约变化再修订 |
| 问题已 `consumed` / `expired`，或要改已完成的验收 | 剩余步骤可 `note` + 修订；已完成步骤只能重跑或另开计划 | 旧问题不能重开，旧验收不能热改 |

一句话：**note 是“我先说”，question 是“它来问”，answer 是“回答它”，revise 是“改契约”。**

## 2. 何时用 note

### 2.1 适用

- 规划已经生成流水线，但你发现目标里漏了一条约束，例如“导出必须带 BOM”“不要覆盖已有文件”“必须兼容 Python 3.9”。
- 你掌握执行器无法从代码或现有上下文推断的环境事实，例如“内网不能访问 GitHub”“构建机只有 2 GB 内存”。
- 你想给某个尚未开始的步骤补充解释、样例、路径或验收口径。
- 补充内容**不改变**交付物、依赖、验收和权限时，一条 note 就够，不必修订。

### 2.2 不适用

- 不要用 note 回答一个 `open` 问题。note 没有 `question_id`，问题仍会等待；必须用 `tb supplement answer`。
- 不要用 note 绕过失败重试，也不要把 `needs_input` 当失败后 `tb fail`。
- 不要期待 note 自动改验收。验收写在 step 的 `accept` 里，note 只作为数据处理；不改契约地跑，结果可能仍然验收失败，这是常见跑偏。
- 不要期待计划级 note 传播到修订后新增的步骤。计划级 note 在首次消费时冻结当时尚未启动的步骤，之后新增的步骤不继承。

### 2.3 提交与作用域

```bash
# 给已经生成的流水线补充一条计划级 note
tb supplement add pl-20261209-134557-fcadcc '导出的 CSV 必须带 UTF-8 BOM；目标文件 export.csv 已存在时不得覆盖，要报错退出。'

# 查看记录状态
tb supplement list pl-20261209-134557-fcadcc
```

预期输出：

```text
added supplement note sup-0361263fe9d04014be2ff11976b22e18 for plan pl-20261209-134557-fcadcc
status: answered; file: /.../.tb-data/supplements/pl-20261209-134557-fcadcc/supplement.jsonl
```

作用域要点：

- `PLAN_ID` 必须与记录目录一致。**执行步骤只读流水线 ID（`pl-...`）目录**；规划阶段用规划任务 ID（`tb-...`）。流水线生成前写到 `tb-...` 的 note 不会自动迁移到 `pl-...`，所以给执行步骤的补充应在生成流水线后提交。
- CLI 的 `tb supplement add` 只写计划级 note（`step_id=null`）。如果只想让某一个步骤看到，使用存储 API `tb.supplements.append(..., step_id="export", ...)`，或把该约束直接写进该步骤的修订候选；不要误以为 `add` 能绑定 step。
- note 从 `answered` 开始；被步骤认领并冻结进任务快照后推进为 `consumed`（计划级 note 要所有冻结目标都消费后才终态）。`consumed` / `expired` 是终态，不能重开。
- 计划级 note 只交付给首次消费时已经存在且尚未启动的步骤；正在运行、`needs_input` 或已完成的步骤不会热注入。

## 3. 何时等待 question、如何回答

### 3.1 等待的条件

只有步骤显式声明了 `input_enabled: true`，执行器才会提问。它在任何工具调用或副作用之前，返回一个结构化 `input_request`，字段为 `field`、`question`、`reason`、`expected_answer`。Host 用真实的 plan / step / task / attempt 绑定问题，写入 `supplement.jsonl`，然后：

- 任务和步骤进入 `needs_input`，子进程退出，`worker` 为空，不占执行槽；
- 依赖该步骤的下游保持 `waiting`，不会被放行；
- 没有其他可运行步骤时计划显示 `waiting_input`；有独立步骤在跑时仍显示 `running`；
- 这不是失败：不要 `tb fail`，不要用普通 retry 去绕过等待。

你应该等 `question` 而不是自己猜的情况：

- 缺的是会影响正确性或验收的必要参数，现有上下文无法确定；
- 没有事先批准、仍符合权限和原验收的安全默认值；
- 写入型步骤还没产生不可逆副作用（有副作用时执行器会转人工阻塞，不自动重跑）。

如果信息你已经知道，就不要等：直接提交 note。等待只用于“确实只有执行器能说清”的缺口。

### 3.2 看见问题

```bash
tb pipeline show pl-20261209-134644-2b2fb7   # 问题 ID、归属 step、期限
tb supplement list pl-20261209-134644-2b2fb7  # 通道记录与状态
tb status                                     # 队列计数含 needs_input/input_blocked
```

预期输出（`tb pipeline show`）：

```text
pl-20261209-134644-2b2fb7  生成配置报告  waiting_input
  补充信息: 无假设，无待确认问题。
  build                    needs_input tb-20261209-134644-638354
    step-question-2d915c1fb7464eac927eb5f503e620a3 until 2026-12-09T05:56:44.288687+00:00: 环境没有 PyYAML，build 无法导入 yaml：允许安装依赖，还是改用标准库？
  publish                  waiting    -  needs build
```

`tb supplement list` 会列出 `ID / KIND / STEP / STATUS / CREATED / CONTENT`，其中 `open questions: 1` 就是待答数量。

### 3.3 回答

```bash
tb supplement answer PLAN_ID QUESTION_ID '回答正文'
```

步骤问题（ID 以 `step-question-` 开头）：

```bash
tb supplement answer pl-20261209-134644-2b2fb7 \
  step-question-2d915c1fb7464eac927eb5f503e620a3 \
  '改用标准库，禁止新增第三方依赖'
```

预期输出：

```text
accepted answer answer-step-question-2d915c1fb7464eac927eb5f503e620a3 for plan pl-20261209-134644-2b2fb7; step requeued
```

规划期问题（例如 `q-1`）：

```bash
tb supplement answer pl-20261209-120729-348a0d q-1 '仅 GitHub Releases'
```

预期输出：

```text
answered question q-1 with supplement answer-q-1 for plan pl-20261209-120729-348a0d
question status: answered; file: /.../supplements/pl-20261209-120729-348a0d/supplement.jsonl
```

规划期问题（`q-*`）只是待确认问题，不会阻止流水线调度；回答只写入渠道记录。是否影响计划，仍要按第 4 节判断契约是否变化并决定是否修订。

回答后的行为：

1. Host 校验问题仍为 `open` / `answered`、未过期限、回答长度合法、回答不冲突、步骤契约 `input_contract` 未变。
2. 回答写入 `answer-<question_id>`，问题推进为 `answered`，再把问答快照写入该步骤任务的 `input_context`。
3. 记录推进为 `consumed`，任务以**新 `attempt_id`** 重新入队，从步骤起点执行；不恢复旧进程、不续旧会话。
4. 同一问题重复提交相同正文幂等；不同正文会被拒绝，旧回答不被覆盖。需要更正时提交新的 note，不重开旧问题。
5. 已 `consumed` / `expired` 的问题不能再回答；迟到回答在期限后返回非零，内容不会写入。

### 3.4 超时与降级

- 默认等待 10 分钟，`expires_at` 在提问时冻结。
- 到期时，如果步骤用 `input_defaults` 声明了该 `field` 的安全默认值，系统以 `system_default` 继续；没有默认值则生成显式 `【假设】`（`source=assumption`）继续，并要求交付物标注。
- 到期后的人工回答会被拒绝，不要指望“晚一点再答”。如果假设超出 prompt 预算、重复缺口已消费、已有工具副作用或契约变化，会进入 `input_blocked`，交人工处理。

### 3.5 回答改变了契约怎么办

`answer` 本身只作为问答数据注入，不能直接改 `accept`、依赖或权限。若回答的含义是“要新增一步”“要换验收”“要改依赖”，不要只回答就继续跑：

1. 先让当前等待结算（回答按同契约重跑，或按现有入口取消/结束该等待任务）；
2. 再提交一条说明契约变化的 note；
3. 用 `tb plan revise` 对仍未开始的步骤做修订。

`--apply` 会拒绝仍处于 `running` / `needs_input` / `input_blocked` 的步骤，不会热换正在等待的 attempt；这是保护，不是可以绕过的限制。

## 4. 如何触发增量修订

### 4.1 什么时候需要

满足下面任一条，且受影响的步骤还没完成，才考虑修订：

- 补充内容改变了目标、交付物范围或验收标准；
- 新增、删除或替换了必需依赖、前置步骤或产物路径；
- 改变了执行前提、权限边界、workspace、执行器或超时；
- 原计划按当前契约已经无法正确完成，必须调整剩余步骤。

不要因为下面这些原因修订：

- 只是补齐同一契约内的参数值、路径或解释；
- 只是普通失败、超时、模型降档或收到一条问题；
- 只是想重跑已经完成的步骤（这不属于修订，应该走重跑或另开计划）；
- 意图不明确，无法确定是补参还是改契约。此时先问清楚，不要擅自改契约。

### 4.2 命令

```bash
# 1) 看修订上下文：新 note/answer、冻结步骤、剩余步骤、仍待回答的问题
tb plan revise PIPELINE_ID

# 2) 可选：给高档 re-planner 的提示词
tb plan revise PIPELINE_ID --prompt

# 3) 用候选 JSON 预览差异（不落盘、不消费记录）
tb plan revise PIPELINE_ID --candidate revise.json

# 4) 确认后应用：只替换待运行任务，消费本次采用的 note/answer
tb plan revise PIPELINE_ID --candidate revise.json --apply
```

候选只写“完整步骤顺序 + 变化”。已有步骤可以只写 `id` 和要改的字段，缺省字段从现计划继承；新增步骤必须写全 `id`、`title`、`prompt`、`queue`、`needs`、`mode`、`accept`。

```json
{
  "reason": "补充导出编码与不覆盖约束",
  "base_revision": 0,
  "steps": [
    {"id": "inspect"},
    {
      "id": "export",
      "prompt": "导出 data.csv 的副本 export.csv：写入 UTF-8 BOM；若 export.csv 已存在，报错退出，不得覆盖。",
      "accept": {"type": "contains", "values": ["BOM", "不覆盖"]}
    },
    {"id": "docs"},
    {"id": "verify"}
  ]
}
```

### 4.3 修订会冻结什么

| 集合 | 判定 | 修订约束 |
| --- | --- | --- |
| 已完成 | `step.status == done` | 原样保留，不能删除或改契约 |
| 已消费 | 水位 `consumed_by` 包含该 step，或任务已有 `supplement_context` / `input_context` | 原样保留，不能改写 |
| 执行中 | `running` / `needs_input` / `input_blocked` | 预览可见；`--apply` 拒绝，等结算后再修订 |
| 用户已确认 | `confirmed_steps`、步骤确认标记，或该步骤有已回答的问题 | 禁止删除；未被前三类冻结时允许修改 |

因此修订只能动**还没开始**的步骤。已经 `done` 的验收不能通过修订改掉；确实要改，只能重跑该步骤或另开计划。已运行 attempt 不会被热替换，修订只删除被替换步骤的 `pending` 任务。

其余硬约束：

- 总步数 1–16；ID 唯一、无环；`needs` 只能引用更早的步骤。
- `write` 的 `needs` 必须直接覆盖列表中此前全部步骤，后续步骤也必须依赖该 `write`，写步骤不能并行。
- `read` 可并行。
- 修订新增或修改的步骤禁止 `command` 验收；旧步骤未修改时可以保留原验收。
- `base_revision` 可选；填了就必须等于当前 `revision`，防止覆盖并发修订。
- 应用成功后，本次读取的 note/answer 推进为 `consumed`，差异和完整计划写入 `<TB_DATA_DIR>/artifacts/<pipeline_id>/revisions/rN.json`。

## 5. 三个真实场景

以下 ID、时间、临时路径都会随运行变化；示例保留真实输出形状，复制时按你的实际 ID 替换。

### 5.1 场景一：需求漏了约束

**背景**：计划已经开始，`inspect` 已完成。用户发现导出要求里漏了“CSV 必须带 UTF-8 BOM，且不得覆盖已有文件”。这是交付物约束，不只是参数，所以先 note，再修订 `export` 的 prompt 和验收。

```bash
PIPELINE_ID=pl-20261209-134557-fcadcc

# 1) 先落一条计划级 note；受影响步骤尚未开始
tb supplement add "$PIPELINE_ID" \
  '导出的 CSV 必须带 UTF-8 BOM；目标文件 export.csv 已存在时不得覆盖，要报错退出。'

# 2) 候选只改 export 的 prompt/accept；其余步骤只写 id，字段继承
cat > revise.json <<'JSON'
{
  "reason": "补充导出编码与不覆盖约束",
  "base_revision": 0,
  "steps": [
    {"id": "inspect"},
    {
      "id": "export",
      "prompt": "导出 data.csv 的副本 export.csv：写入 UTF-8 BOM；若 export.csv 已存在，报错退出，不得覆盖。",
      "accept": {"type": "contains", "values": ["BOM", "不覆盖"]}
    },
    {"id": "docs"},
    {"id": "verify"}
  ]
}
JSON

# 3) 预览，确认没有动已完成步骤
tb plan revise "$PIPELINE_ID" --candidate revise.json

# 4) 应用
tb plan revise "$PIPELINE_ID" --candidate revise.json --apply
```

预期输出（`--apply`；预览时首行是“预览”，不会出现“修订记录”）：

```text
增量修订 r1（base r0，已应用）：补充导出编码与不覆盖约束
读取补充信息:
  - sup-0361263fe9d04014be2ff11976b22e18 note [计划] 导出的 CSV 必须带 UTF-8 BOM；目标文件 export.csv 已存在时不得覆盖，要报错退出。
冻结保留: 已完成 inspect
差异: 修改 export(prompt,accept)、docs(needs)
  修改: export (prompt, accept)
  修改: docs (needs)
步数: 4/16；write 步骤串行且 needs 覆盖此前全部步骤，read 步骤可并行
修订记录: /.../.tb-data/artifacts/pl-20261209-134557-fcadcc/revisions/r1.json

pl-20261209-134557-fcadcc  导出 CSV 并补文档  running
  补充信息: 无假设，无待确认问题。
  inspect                  done       tb-20261209-134557-cf25a6
  export                   queued     tb-20261209-134557-635903
  docs                     waiting    -  needs export, inspect
  verify                   waiting    -  needs docs
```

要点：

- `inspect` 已完成，修订输出把它列为“冻结保留”，候选里没有它的新契约。
- `docs(needs)` 自动多出 `inspect`：因为 `export` 是 `write`，它的后续步骤必须直接或间接等待它，Host 会补全依赖；这是 write 串行规则，不是误改。
- note 在应用后变为 `consumed`。用 `tb supplement list "$PIPELINE_ID"` 可核对。
- 如果用户只想改一个尚未开始步骤的参数、不改验收，可以只提交 note，不修订；但这个例子里 BOM 和不覆盖都进了验收，所以必须修订。

### 5.2 场景二：执行中发现依赖不存在

**背景**：`build` 步骤读取 `config.yaml` 时发现环境没有 `PyYAML`。这会影响构建前提，执行器在产生副作用前停下并发问：允许安装依赖，还是改用标准库。步骤声明了 `"input_enabled": true`，所以这是正常等待，不是失败。

```bash
PIPELINE_ID=pl-20261209-134644-2b2fb7

# 1) 看等待中的问题和期限；下游 publish 仍 waiting
tb pipeline show "$PIPELINE_ID"

# 2) 看通道记录，拿到 question_id
tb supplement list "$PIPELINE_ID"

# 3) 回答；Host 校验期限和契约后，以新 attempt 重跑 build
tb supplement answer "$PIPELINE_ID" \
  step-question-2d915c1fb7464eac927eb5f503e620a3 \
  '改用标准库，禁止新增第三方依赖'

# 4) 再看计划
tb pipeline show "$PIPELINE_ID"
```

预期输出（`tb pipeline show`，等待中）：

```text
pl-20261209-134644-2b2fb7  生成配置报告  waiting_input
  补充信息: 无假设，无待确认问题。
  build                    needs_input tb-20261209-134644-638354
    step-question-2d915c1fb7464eac927eb5f503e620a3 until 2026-12-09T05:56:44.288687+00:00: 环境没有 PyYAML，build 无法导入 yaml：允许安装依赖，还是改用标准库？
  publish                  waiting    -  needs build
```

预期输出（`tb supplement list`）：

```text
plan: pl-20261209-134644-2b2fb7
file: /.../.tb-data/supplements/pl-20261209-134644-2b2fb7/supplement.jsonl
records: 1  open questions: 1

ID                                             KIND      STEP               STATUS     CREATED                    CONTENT
step-question-2d915c1fb7464eac927eb5f503e620a3 question  build              open       2026-12-09T05:46:44.28915… {"field":"yaml_source","question":"环境没有 PyYAML，build 无法导入 y…
```

预期输出（回答）：

```text
accepted answer answer-step-question-2d915c1fb7464eac927eb5f503e620a3 for plan pl-20261209-134644-2b2fb7; step requeued
```

预期输出（回答后）：

```text
pl-20261209-134644-2b2fb7  生成配置报告  running
  补充信息: 无假设，无待确认问题。
  build                    done       tb-20261209-134644-638354
  publish                  queued     tb-20261209-134644-a73fb5
```

要点：

- `build` 没有变成 `failed`；它先 `needs_input`，回答后 `done`。`publish` 在等待期间没有放行。
- 回答“改用标准库”仍在原交付物和验收内，属于同契约补参，不需要修订；新 attempt 从 `build` 起点执行。
- 如果回答是“新增一个安装依赖的步骤”或“改验收必须使用 PyYAML”，那就是契约变化：先让当前等待结算，再提交 note 并用 `tb plan revise` 增加/调整剩余步骤。不要在 `needs_input` 上直接 `--apply`。
- 到期没回答时，有 `input_defaults` 就用安全默认值并标记 `system_default`；没有就带显式 `【假设】` 继续。迟到回答会被拒绝。

### 5.3 场景三：验收标准需调整

**背景**：发布说明原来的验收太弱，只看结果里是否出现“完成”。用户要求改为检查 `title` 和 `body` 两个字段。`deliver` 还没有开始，可以在修订中换 `accept`。

```bash
PIPELINE_ID=pl-20261209-134610-bfcb02

# 1) 写清验收口径
tb supplement add "$PIPELINE_ID" \
  '发布说明的验收必须检查 title 和 body 两个字段，不能只看结果里是否出现“完成”。'

# 2) 只改 deliver 的 accept，其他步骤继承
cat > revise.json <<'JSON'
{
  "reason": "验收从 contains 改为字段校验",
  "base_revision": 0,
  "steps": [
    {"id": "deliver", "accept": {"type": "fields", "fields": ["title", "body"]}},
    {"id": "verify"}
  ]
}
JSON

tb plan revise "$PIPELINE_ID" --candidate revise.json --apply

# 3) 执行器跑完后确认
tb pipeline show "$PIPELINE_ID"
```

预期输出（应用修订）：

```text
增量修订 r1（base r0，已应用）：验收从 contains 改为字段校验
读取补充信息:
  - sup-80bac9cf1b744ffd8bf37030ae0644ff note [计划] 发布说明的验收必须检查 title 和 body 两个字段，不能只看结果里是否出现“完成”。
冻结保留: 无
差异: 修改 deliver(accept)
  修改: deliver (accept)
步数: 2/16；write 步骤串行且 needs 覆盖此前全部步骤，read 步骤可并行
修订记录: /.../.tb-data/artifacts/pl-20261209-134610-bfcb02/revisions/r1.json

pl-20261209-134610-bfcb02  生成发布说明  running
  补充信息: 无假设，无待确认问题。
  deliver                  queued     tb-20261209-134611-e9ea92
  verify                   waiting    -  needs deliver
```

预期输出（`deliver` 验收通过后）：

```text
pl-20261209-134610-bfcb02  生成发布说明  running
  补充信息: 无假设，无待确认问题。
  deliver                  done       tb-20261209-134611-e9ea92
  verify                   queued     tb-20261209-134611-212ef8
```

要点：

- 这次只改 `accept`，没有改 prompt、依赖或步数；修订差异就只有 `修改 deliver(accept)`。
- 如果 `deliver` 已经 `done`，`--apply` 会因为它被冻结而拒绝。不要试图改一个已完成步骤的验收；重跑该步骤或另开计划。
- 验收标准变化属于契约变化，必须由用户确认后再 `--apply`；预览时可以先核对 `差异` 和 `冻结保留`。
- 新增/修改步骤不能使用 `command` 验收；旧步骤未修改时可以保留原 `command` 验收。

## 6. 完整示例：从空目录复制

下面整段可以在一个**空目录**里直接执行。它不调用真实模型：关闭自动 Worker 后，用 `tb claim` / `tb submit` 手工扮演执行器，因此不需要 API key。只改第一行的 `REPO` 为你的 TB 仓库绝对路径。

```bash
set -euo pipefail
REPO=/absolute/path/to/tb          # 只改这一行
export PATH="$REPO/bin:$PATH"
export TB_DATA_DIR="$PWD/.tb-data" # 状态放在当前空目录，不碰 ~/.tb

# 1) 准备一个空项目和两步流水线
tb config set auto_start_workers false >/dev/null
mkdir -p work
printf 'hello\n' > work/greeting.txt

cat > pipeline.json <<JSON
{
  "title": "给 greeting.txt 增加标题并验收",
  "workspace": "$PWD/work",
  "steps": [
    {
      "id": "edit",
      "title": "写入标题",
      "prompt": "把 greeting.txt 的第一行改成 # Greeting，保留正文 hello。",
      "queue": "mid",
      "mode": "write",
      "accept": {"type": "contains", "values": ["# Greeting"]}
    },
    {
      "id": "verify",
      "title": "复核文件",
      "prompt": "只读 greeting.txt，报告标题和正文。",
      "queue": "low",
      "mode": "read",
      "needs": ["edit"],
      "accept": {"type": "fields", "fields": ["title", "body"]}
    }
  ]
}
JSON

tb pipeline submit pipeline.json
PIPELINE_ID=$(tb pipeline list | awk 'NR==1 {print $1}')
echo "PIPELINE_ID=$PIPELINE_ID"

# 2) 在执行前提交 note；它会在 edit 认领时冻结进任务快照
tb supplement add "$PIPELINE_ID" '标题必须写成 # Greeting，正文保持 hello 不变。'

# 3) 手工领取并执行 edit
CLAIM=$(tb claim mid --agent demo --json)
TASK_ID=$(python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["id"])' <<<"$CLAIM")
ATTEMPT_ID=$(python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["attempt_id"])' <<<"$CLAIM")
echo "TASK_ID=$TASK_ID ATTEMPT_ID=$ATTEMPT_ID"
tb logs "$TASK_ID" | python3 -c \
  'import json,sys; d=json.load(sys.stdin); print("supplement_context=", d.get("supplement_context"))'

printf '# Greeting\nhello\n' > work/greeting.txt
printf '# Greeting\nhello\n' > result.txt
tb submit "$TASK_ID" --attempt "$ATTEMPT_ID" \
  --artifact "work/greeting.txt" --result-file result.txt

# 4) edit 完成后，用户发现 verify 的验收还不够：增加 checks 字段
tb supplement add "$PIPELINE_ID" '复核步骤必须同时报告 checks 字段。'
cat > revise.json <<'JSON'
{
  "reason": "验收需同时报告 checks",
  "base_revision": 0,
  "steps": [
    {"id": "edit"},
    {"id": "verify", "accept": {"type": "fields", "fields": ["title", "body", "checks"]}}
  ]
}
JSON
tb plan revise "$PIPELINE_ID" --candidate revise.json --apply

# 5) 手工执行 verify；提交的 JSON 必须含 title/body/checks
CLAIM=$(tb claim low --agent demo --json)
TASK_ID=$(python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["id"])' <<<"$CLAIM")
ATTEMPT_ID=$(python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["attempt_id"])' <<<"$CLAIM")
printf '{"title":"# Greeting","body":"hello","checks":["contains # Greeting"]}\n' > verify.json
tb submit "$TASK_ID" --attempt "$ATTEMPT_ID" \
  --artifact "work/greeting.txt" --result-file verify.json

# 6) 核对最终状态和通道记录
tb pipeline show "$PIPELINE_ID"
tb supplement list "$PIPELINE_ID"
```

关键预期输出（已省略重复的计划视图、第二条 note 的 add 摘要和 `verify` 的计划视图；ID、时间、临时路径按实际生成）：

```text
pl-20261209-134534-cc7d30  给 greeting.txt 增加标题并验收  running
  补充信息: 无假设，无待确认问题。
  edit                     queued     tb-20261209-134534-c05006
  verify                   waiting    -  needs edit
PIPELINE_ID=pl-20261209-134534-cc7d30
added supplement note sup-f10522e186754a6cbb9861395cef2845 for plan pl-20261209-134534-cc7d30
status: answered; file: /.../.tb-data/supplements/pl-20261209-134534-cc7d30/supplement.jsonl
TASK_ID=tb-20261209-134534-c05006 ATTEMPT_ID=e37e23a57d954b84969432a392ad673a
supplement_context= [{'id': 'sup-f10522e186754a6cbb9861395cef2845', 'kind': 'note', 'scope': 'plan', 'content': '标题必须写成 # Greeting，正文保持 hello 不变。', 'created_at': '...', 'truncated': False}]
submitted tb-20261209-134534-c05006; acceptance passed
artifact: work/greeting.txt

增量修订 r1（base r0，已应用）：验收需同时报告 checks
读取补充信息:
  - sup-f10522e186754a6cbb9861395cef2845 note [计划] 标题必须写成 # Greeting，正文保持 hello 不变。
  - sup-95fef9fd92184021a9ac2de20e16739b note [计划] 复核步骤必须同时报告 checks 字段。
冻结保留: 已完成 edit
差异: 修改 verify(accept)
  修改: verify (accept)
步数: 2/16；write 步骤串行且 needs 覆盖此前全部步骤，read 步骤可并行
修订记录: /.../.tb-data/artifacts/pl-20261209-134534-cc7d30/revisions/r1.json

submitted tb-20261209-134535-a13364; acceptance passed
artifact: work/greeting.txt
pl-20261209-134534-cc7d30  给 greeting.txt 增加标题并验收  done
  补充信息: 无假设，无待确认问题。
  edit                     done       tb-20261209-134534-c05006
  verify                   done       tb-20261209-134535-a13364
plan: pl-20261209-134534-cc7d30
records: 2  open questions: 0

ID                                   KIND      STEP               STATUS     CREATED                    CONTENT
sup-f10522e186754a6cbb9861395cef2845 note      -                  consumed   ...                        标题必须写成 # Greeting，正文保持 hello 不变。
sup-95fef9fd92184021a9ac2de20e16739b note      -                  consumed   ...                        复核步骤必须同时报告 checks 字段。
```

这个例子里可以看到三件事：

1. note 在 `edit` 认领前写入，`supplement_context` 里出现了完整内容；它不是只写进日志，而是进入了该任务的 prompt 快照。
2. `edit` 完成后被修订冻结，修订只改 `verify` 的 `accept`，并删除/重建 `verify` 的 `pending` 任务。
3. 两条 note 最终都是 `consumed`；`tb supplement list` 能直接核对，不依赖聊天记录。

## 7. 常见跑偏

- **把 note 当契约修改器。** note 只进入 `supplement_context`，不会改 `accept`、`needs` 或权限。验收没变却抱怨“模型没按要求做”，是典型跑偏；该修订时就要修订。
- **用 note 或普通聊天回答 question。** `answer` 必须带 `question_id`；没有绑定关系的 note 不会让问题变成 `answered`，任务仍在 `needs_input`。
- **把 `needs_input` 当失败。** 不要 `tb fail`、不要用普通 retry 绕过等待。正确动作是 `tb supplement answer`，或者等到期默认值/假设。
- **超时后继续回答。** 到期后回答返回非零，内容不落盘；系统已经按 `system_default` 或 `【假设】` 结算，再答属于无效操作。
- **对已 `consumed` / `expired` 的问题补答。** 终态不能重开；需要新信息就提交新的 note，必要时再修订。
- **修订时删已完成步骤或改它的验收。** 冻结集合会拒绝；已完成步骤只能重跑或另开计划，不能静默改写验收。
- **在 `running` / `needs_input` / `input_blocked` 上 `--apply`。** 修订只替换 `pending` 任务，热换正在执行的 attempt 会被拒绝；先结算，再修订。
- **以为计划级 note 会广播给新步骤。** 它在首次消费时冻结目标，修订后新增的步骤不继承；要新步骤看到，重新提交 note 或写进新契约。
- **在 answer 里夹带新契约或扩大权限。** answer 是数据，不能借它改验收、依赖、workspace 或权限；这类变化必须走修订并由用户确认。
- **只补参数就全量重规划。** 小澄清会重写已完成工作，成本高且可能破坏已验收产物；同契约补参用 note/answer 即可，只有契约变化才修订。

## 8. 状态与文件速查

| 对象 | 状态 | 含义 |
| --- | --- | --- |
| 渠道记录 | `open` | 问题已落盘，等待回答 |
| 渠道记录 | `answered` | 已有 note 或回答，等待被步骤消费/修订采用 |
| 渠道记录 | `consumed` | 已进入任务快照或已提交修订；不表示步骤成功 |
| 渠道记录 | `expired` | 取消、目标不再适用或超时后被关闭 |
| 任务/步骤 | `needs_input` | 等待回答，子进程已退出，worker 已释放 |
| 任务/步骤 | `input_blocked` | 轮次超限、重复缺口、副作用风险或契约变化，需人工 |
| 计划 | `waiting_input` | 没有可运行步骤，正在等人工回答 |
| 计划 | `blocked` | 真实故障或 `input_blocked` 结算后的阻塞 |

文件位置：

```text
<TB_DATA_DIR>/supplements/<plan_id>/supplement.jsonl          # note/question/answer 追加日志
<TB_DATA_DIR>/supplements/<plan_id>/supplement-watermark.json # 消费水位
<TB_DATA_DIR>/artifacts/<pipeline_id>/revisions/rN.json       # 修订差异与完整计划
```

护栏：每步最多 3 轮、每计划最多 10 轮；每步同时最多 1 个 `open`、每计划最多 3 个；默认等待 10 分钟；相同缺口按内容哈希去重，不新增轮次；`password`、`token`、`api_key`、`Authorization` 等在落盘前脱敏。轮次按计划和稳定 `step_id` 累计，不随 attempt、普通重试或增量修订清零。

常用命令：

```bash
tb plan show TASK_ID                             # 计划头部：补充信息、假设、待确认问题
tb supplement add PLAN_ID CONTENT                # 计划级 note
tb supplement list PLAN_ID [--json]              # 查看 note/question/answer
tb supplement answer PLAN_ID QUESTION_ID CONTENT # 回答 open 问题
tb pipeline show PIPELINE_ID                     # 步骤状态、needs_input、期限
tb plan revise PIPELINE_ID [--candidate FILE] [--apply]
tb status                                        # 队列计数含 needs_input/input_blocked
```
