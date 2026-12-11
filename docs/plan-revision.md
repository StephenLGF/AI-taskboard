# 增量修订（re-plan）

本说明对应 `plan-revision.patch`。目标是把「收到补充信息后整条计划重写」改成**增量修订**：只读新到的 `note` / `answer`，冻结已完成、已消费和执行中的步骤，只对剩余步骤做增、删、改、重排，并输出修订后的计划与差异说明。

本步不改变执行器的提问、回答、消费水位和验收语义；修订只替换尚未开始的调度契约。

## 1. 输入与入口

```bash
tb plan revise PIPELINE_ID                          # 修订上下文
tb plan revise PIPELINE_ID --prompt                 # 给高档 re-planner 的提示词
tb plan revise PIPELINE_ID --candidate revise.json  # 预览
tb plan revise PIPELINE_ID --candidate revise.json --apply
```

- `revision_context()` / 不带 `--candidate`：读取补充通道，列出新 `note` / `answer`、仍为 `open` 的问题、冻结步骤和剩余步骤，供高档 re-planner 生成候选。
- `revise_pipeline(..., apply=False)`：校验候选并返回 `plan` + `diff`，不写流水线、不消费记录、不动任务。
- `revise_pipeline(..., apply=True)`：在队列全局锁内重查基线、删除被替换步骤的 `pending` 任务、保存新计划、按需入队，并把本次采用的补充记录推进为 `consumed`。

候选 JSON：

```json
{
  "reason": "补充信息要求合并两节说明",
  "base_revision": 0,
  "merges": [{"from": ["docs-mac", "docs-linux"], "into": "docs", "reason": "两节合并"}],
  "steps": [
    {"id": "scan"},
    {"id": "patch"},
    {"id": "docs", "title": "跨平台说明", "prompt": "…", "queue": "mid",
     "needs": ["scan", "patch"], "mode": "write",
     "accept": {"type": "fields", "fields": ["summary"]}},
    {"id": "verify", "needs": ["scan", "patch", "docs"]}
  ]
}
```

- `steps` 是修订后的完整顺序；已有步骤只需写 `id` 和变更字段，缺省字段从现计划继承。新增步骤必须写全 `id`、`title`、`prompt`、`queue`、`needs`、`mode`、`accept`。
- `base_revision` 可选；填写时必须等于当前 `revision`，否则拒绝，避免覆盖并发修订。
- `merges` 只用于把「删除多个旧步骤、新增一个步骤」的意图写清楚；Host 会校验来源确被删除、目标确为新增。未提供时，`2+ 删除 → 1 新增` 会自动标记为合并。
- `reason` 写入修订历史；计划头部的 `assumptions` / `open_questions` 在步骤修订中保持 Host 所有，不从候选覆盖。
- 可选 `confirmed_steps` 是用户确认的步骤 ID 数组；应用时并入流水线 `confirmed_steps` 并持久化，后续修订据此禁止删除。

## 2. 冻结集合

修订开始时计算四类步骤：

| 集合 | 判定 | 修订约束 |
| --- | --- | --- |
| 已完成 | `step.status == done` | 必须原样保留，不能删除或改契约 |
| 已消费 | 水位 `consumed_by` 含该 step，或任务持有 `supplement_context` / `supplement_watermark` / `input_context` | 必须原样保留；已消费不等于已验收，但快照已绑定，不再改写 |
| 执行中 | `running` / `needs_input` / `input_blocked`，含尚未回写 step 状态的活动任务 | 预览时冻结；`--apply` 直接拒绝，等其结算后再修订 |
| 用户已确认 | `confirmed_steps`、步骤 `confirmed` / `user_confirmed`，或该步骤有 `answered` / `consumed` 的 question/answer | 禁止删除；未落入前三类的已确认步骤允许修改 |

「保留已完成与已消费的步骤」由 `_check_protected` 做逐字段比较，字段包括 `title`、`prompt`、`queue`、`executor`、`needs`、`accept`、`mode`、`workspace`、`timeout_seconds`、`open_questions`、`supplements_ref` 和 `input_*`。旧流水线没有 `mode` 时，按编译 prompt 的「只读任务」/「仅在获准」前缀恢复，不要求迁移。

## 3. 剩余步骤的硬约束

候选通过流水线同一套字段校验后，`_validate_order` 额外强制：

1. **拓扑顺序**：`needs` 只能引用列表中更早的步骤，不能依赖后置步骤。
2. **write 覆盖此前全部步骤**：对位于下标 `i` 的 write，`needs` 必须直接包含 `steps[:i]` 的所有 ID。写步骤不能只依赖一部分前置 read。
3. **write 与后续串行**：位于 `i` 的 write 必须是所有后续步骤的祖先；后面的 read 即使彼此并行，也必须通过 `needs` 等到该 write，避免读写并行。
4. **read 可并行**：共享同一前置、互不依赖的 read 可保持并行；它们不触发覆盖要求。
5. **总步数 1–16**；ID 唯一；禁止环；修订新增/修改的步骤不许使用 `command` 验收（旧步骤保留原验收）。
6. **旧 write 的补全**：候选未修改的旧 write 若原来只做传递排序，Host 自动把缺失的此前步骤补进 `needs`，`diff` 记为 `needs` 修改；候选显式修改或新增的 write 不做补全，必须一次写全。已完成/已消费的冻结 write 不改契约，但原 `needs` 必须已传递覆盖此前步骤，否则拒绝。
7. **不能删除**已完成、已消费、执行中或用户已确认的步骤。

校验失败只返回错误，不写任何状态。

## 4. 差异说明

`diff` 是结构化结果，也是 CLI 的人类可读说明来源：

```json
{
  "added": [{"id": "docs", "title": "跨平台说明", "mode": "write"}],
  "removed": [{"id": "docs-mac", "mode": "write"}, {"id": "docs-linux", "mode": "write"}],
  "modified": [{"id": "verify", "fields": ["needs"]}],
  "reordered": [{"id": "verify", "from": 4, "to": 3}],
  "unchanged": ["scan", "patch"],
  "merges": [{"from": ["docs-mac", "docs-linux"], "into": "docs", "reason": "两节合并"}],
  "summary": "新增 docs；删除 docs-mac、docs-linux；合并 docs-mac/docs-linux→docs；修改 verify(needs)；重排 verify"
}
```

`format_revision()` 固定输出「增量修订 rN」，列出读取的补充记录、冻结保留、合并/新增/删除/修改/重排、步数与 write 串行结论。JSON 模式同时返回完整 `plan`，便于调用方保存或审阅。

## 5. 应用语义

- 在 `FileLock(data_dir)` 内重查流水线和基线；预览之后基线变化会被 `base_revision` 拒绝。
- 对每个被删除或契约变化的非冻结步骤：只允许其任务为 `pending` 时删除队列文件；任何 `running` / `needs_input` / `input_blocked` 任务都会让整个修订失败，不热换 attempt。
- 未变化且未冻结的步骤保留原 `task_id` / `status` / `artifact` / `error`；变化步骤重置为 `waiting`，由 `_enqueue_ready` 按新依赖入队。
- 新计划先按新依赖入队并保存，随后写修订产物 `<TB_HOME>/artifacts/<pipeline_id>/revisions/rN.json`；产物写入失败只在结果中报告 `artifact_error`，不回滚已保存的修订。流水线 `revision` 加一，`revision_inputs` 累积已读记录，`revisions` 保留最近 20 条元数据。
- 计划持久化后，对本次读取的 `note` / `answer` 调 `mark_consumed`；已是 `consumed` 的记录幂等跳过。修订只消费内容，不代表步骤执行成功。
- 原 `created_at`、已完成产物和验收结果不改；`updated_at`、计划头计数按新状态重算。

## 6. 演示：补充信息导致后续两步合并

`demo_plan_revision.py` 用真实流水线、任务结算和补充通道走一遍：

1. 基线 5 步：`scan` → `patch` → `docs-mac` → `docs-linux` → `verify`。
2. 完成 `scan`、`patch`；这两步进入冻结集合。
3. 写入计划级 note：要求把 macOS 与 Linux 两节合并成一份跨平台说明。
4. 先演示删除已完成 `scan` 被拒绝。
5. 候选把 `docs-mac` + `docs-linux` 合并为 `docs`，`verify` 的 `needs` 改为 `scan`、`patch`、`docs`。
6. 应用后：`scan` / `patch` 保持 `done`；`docs` 成为新的 `write` 且 `needs` 覆盖此前全部步骤；`verify` 等待 `docs`；总步数 5 → 4；note 变为 `consumed`；修订差异落盘。

实际输出见 `../demo-plan-revision-output.txt`，其中同时出现「增量修订」和「合并 docs-mac + docs-linux → docs」。

## 7. 兼容与边界

- 旧流水线无 `revision` 视为 `0`，无 `mode` 按 prompt 前缀识别；旧步骤的 `accept.type=command` 在未修改时保留。
- 修订不启动新的规划任务，也不改写 `plan` 任务的原始目标；候选由调用方/高档 re-planner 生成，Host 负责读取补充、冻结、校验、差异和落盘。
- 没有补充记录也允许显式修订；`inputs` 为空，`diff` 仍完整。候选为空、基线过期、删冻结步骤或违反 write 约束都会失败且不改状态。
- 修订不扩大 workspace、不降低验收、不把补充正文拼进 prompt；正文仍由原消费通道按预算注入。
- 已完成的步骤如果确实需要返工，应另开计划或使用既有 `pipeline retry`，不在本修订中静默改写。

## 8. 验证

```bash
PYTHONPATH=. python3 -m unittest tests.test_plan_revision -v
PYTHONPATH=. python3 -m unittest discover -s tests -v
PYTHONPATH=. python3 demo_plan_revision.py
```

新增 8 项测试覆盖：预览合并且不落盘、应用后只替换 pending 任务、完成/已消费/执行中步骤保护、用户已确认步骤禁删、write 直接覆盖与后续依赖串行、read 并行、16 步上限、旧计划无 mode、基线冲突、command 验收拒绝。完整套件 118 项通过。

## 9. 交付

- 补丁：`../plan-revision.patch`
- 实现：补丁内 `tb/plan_revision.py`，并在 `tb/pipeline.py`、`tb/cli.py`、`README.md` 做最小接入
- 测试：补丁内 `tests/test_plan_revision.py`
- 演示：`../demo_plan_revision.py`
- 演示输出：`../demo-plan-revision-output.txt`
- 完整测试日志：`../verification-revision-full.log`
- 专项测试日志：`../verification-revision.log`
- 补丁应用日志：`../verification-revision-patch.log`
