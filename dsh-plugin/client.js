(() => {
  "use strict";

  const QUEUES = { high: "高级", mid: "中级", low: "低级" };
  const TIER_HINT = { high: "困难任务、评审", mid: "日常任务", low: "简单小任务" };
  const TIERS = Object.keys(QUEUES);
  const TASK_EXECUTORS = { dsh: "DSH", claude_cli: "Claude Code CLI" };
  const CLAUDE_MODELS = { high: "opus", mid: "sonnet", low: "haiku" };
  const REASONING_EFFORTS = [
    ["", "默认（不指定）"], ["none", "none"], ["low", "low"], ["medium", "medium"],
    ["high", "high"], ["xhigh", "xhigh"], ["max", "max"],
  ];
  const PAGES = { home: "首页", pipeline: "流水线", queue: "队列", config: "配置" };
  const LABELS = {
    planning: "规划中", dispatching: "派发中", dispatched: "已生成流水线",
    running: "执行中", reviewing: "验收中", review_passed: "复核通过", queued: "排队中", pending: "等待执行", waiting: "等待前置",
    needs_input: "等待回答", waiting_input: "等待回答", input_blocked: "输入阻塞",
    paused: "已暂停", pausing: "正在暂停",
    done: "已完成", blocked: "已阻塞", rejected: "验收未通过", failed: "失败", canceled: "已取消",
  };
  const ACCEPT = { text: "结果非空", contains: "内容匹配", fields: "字段校验", command: "命令验收" };
  const MAX_FILES = 8;
  const MAX_FILE_BYTES = 10 * 1024 * 1024;
  const CHANGE_PREVIEW = 20;
  const QUEUE_PAGE = 18;
  const STYLES = `
.tbc, .tbc *, .tbc *::before, .tbc *::after { box-sizing: border-box; }
.tbc {
  /* Unified workspace tokens: colour, spacing, radius, border, shadow and
     motion are declared once. Components consume the semantic aliases below
     so a tone or density change stays consistent across all four pages. */
  --tb-color-bg: #f4f5f9;
  --tb-color-surface: #ffffff;
  --tb-color-paper: #f8f9fc;
  --tb-color-ink: #172033;
  --tb-color-ink-soft: #3a455b;
  --tb-color-muted: #55617a;
  --tb-color-muted-strong: #46526a;
  --tb-color-border: #dde2ec;
  --tb-color-border-strong: #c8d0df;
  --tb-color-accent: #4a3fdc;
  --tb-color-accent-ink: #3127b5;
  --tb-color-accent-tint: #efeeff;
  --tb-color-accent-line: #c8c3fa;
  --tb-color-focus: #6558ea;
  --tb-color-info: #2563eb;
  --tb-color-success: #18754a;
  --tb-color-success-tint: #f2faf6;
  --tb-color-warning: #93600f;
  --tb-color-warning-tint: #fff9e9;
  --tb-color-warning-line: #e7d5a5;
  --tb-color-danger: #a62940;
  --tb-color-danger-tint: #fff5f7;
  --tb-color-danger-wash: #fffafb;
  --tb-color-danger-line: #efc4cc;
  --tb-space-1: 4px; --tb-space-2: 8px; --tb-space-3: 12px;
  --tb-space-4: 16px; --tb-space-5: 20px; --tb-space-6: 24px; --tb-space-7: 32px;
  --tb-radius-xs: 4px; --tb-radius-sm: 6px; --tb-radius-md: 8px;
  --tb-radius-lg: 12px; --tb-radius-pill: 999px;
  --tb-border: 1px solid var(--tb-color-border);
  --tb-shadow-1: 0 1px 2px #1c25410d;
  --tb-shadow-2: 0 4px 14px #1c254114;
  --tb-shadow-3: 0 18px 44px #17213333;
  --tb-motion-fast: 120ms;
  --tb-motion-base: 180ms;
  --tb-ease: cubic-bezier(.2,.8,.2,1);
  --tb-control-sm: 28px;
  --tb-control: 34px;
  --tb-touch: 44px;
  --tb-text-xs: 11px; --tb-text-sm: 12px; --tb-text-md: 13px; --tb-text-lg: 15px;
  --tb-title: clamp(22px, 2.6vw, 32px);
  /* Semantic aliases keep older selectors on the same palette while the
     token layer above remains the single source of truth. */
  --bg: var(--tb-color-bg); --surface: var(--tb-color-surface); --paper: var(--tb-color-paper);
  --text: var(--tb-color-ink); --muted: var(--tb-color-muted); --border: var(--tb-color-border);
  --accent: var(--tb-color-accent); --accent-ink: var(--tb-color-accent-ink);
  --tint: var(--tb-color-accent-tint); --good: var(--tb-color-success); --danger: var(--tb-color-danger);
  display: flex; flex-direction: column; width: 100%; height: 100%; min-width: 0; min-height: 0;
  overflow: hidden; color-scheme: light; color: var(--text); background: var(--bg);
  font: 14px/1.55 -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  container-type: inline-size;
}
.tbc [hidden] { display: none !important; }
.tbc h1,.tbc h2,.tbc p { margin: 0; }
.tbc h1 { font-size: var(--tb-title); line-height: 1.2; font-weight: 730; letter-spacing: -.026em; color: var(--tb-color-ink); text-wrap: balance; }
.tbc h2 { font-size: var(--tb-text-lg); line-height: 1.35; font-weight: 690; letter-spacing: -.012em; }
.tbc small,.tbc time { color: var(--muted); font-size: var(--tb-text-sm); }
.tbc button,.tbc input,.tbc select,.tbc textarea { font: inherit; color: inherit; }
.tbc button { cursor: pointer; }
.tbc button:disabled { cursor: default; opacity: .52; }
.tbc :focus-visible { outline: 2px solid var(--tb-color-focus); outline-offset: 2px; }
.tbc input,.tbc select,.tbc textarea {
  width: 100%; min-width: 0; max-width: 100%; padding: 7px 10px; border: var(--tb-border); border-radius: var(--tb-radius-md);
  background: var(--surface); line-height: 1.5;
  transition: border-color var(--tb-motion-fast) var(--tb-ease), box-shadow var(--tb-motion-fast) var(--tb-ease);
}
.tbc input:hover,.tbc select:hover,.tbc textarea:hover { border-color: var(--tb-color-border-strong); }
.tbc input:focus-visible,.tbc select:focus-visible,.tbc textarea:focus-visible { border-color: var(--tb-color-focus); box-shadow: 0 0 0 3px #6558ea22; }
.tbc textarea { resize: vertical; }
.tbc input::placeholder,.tbc textarea::placeholder { color: #66728a; }
.tbc summary { cursor: pointer; color: var(--muted); font-size: var(--tb-text-sm); padding-block: 5px; }
.tbc-header { flex: 0 0 auto; display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr); align-items: center; gap: var(--tb-space-4); padding: var(--tb-space-2) var(--tb-space-6); border-bottom: var(--tb-border); background: var(--surface); z-index: 1; }
.tbc-header > * { min-width: 0; }
.tbc-brand,.tbc-tools,.tbc-nav,.tbc-actions,.tbc-rowmeta { display: flex; align-items: center; gap: 9px; min-width: 0; }
.tbc-brand strong { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--tb-text-lg); letter-spacing: -.02em; }
.tbc-mark { display: inline-grid; place-items: center; width: 30px; height: 30px; flex: 0 0 auto; border-radius: var(--tb-radius-md); background: var(--tb-color-accent); color: #fff; font: 740 13px/1 system-ui; letter-spacing: -.04em; box-shadow: var(--tb-shadow-1); }
.tbc-smallmark { width: 26px; height: 26px; font-size: 11px; }
.tbc-navmark { width: 22px; height: 22px; font-size: 10px; }
.tbc-nav { gap: var(--tb-space-1); }
.tbc-nav button { border: 0; background: transparent; color: var(--muted); padding: 6px 13px; border-radius: var(--tb-radius-md); white-space: nowrap; transition: background-color var(--tb-motion-fast) var(--tb-ease), color var(--tb-motion-fast) var(--tb-ease); }
.tbc-nav button:hover,.tbc-nav button[aria-current] { background: var(--tint); color: var(--accent-ink); }
.tbc-nav button[aria-current] { font-weight: 690; box-shadow: inset 0 -2px 0 var(--tb-color-accent); }
.tbc-nav button:active { background: #e3e1fb; }
.tbc-tools { justify-content: flex-end; }
.tbc-tools .tbc-button { min-width: 32px; padding-inline: 8px; font-size: 17px; line-height: 1; }
.tbc-linkstate,.tbc-status { display: inline-flex; align-items: center; gap: 5px; color: var(--muted); font-size: var(--tb-text-sm); font-weight: 600; line-height: 1.45; white-space: nowrap; }
.tbc-status { color: var(--tb-color-muted-strong); }
.tbc-refreshstate { display: inline-flex; align-items: center; gap: 5px; min-width: 0; max-width: min(220px, 42cqw); overflow: hidden; text-overflow: ellipsis; color: var(--muted); font-size: 12px; line-height: 1.45; white-space: nowrap; }
.tbc-refreshstate[data-phase=pending] { color: var(--accent-ink); }
.tbc-refreshstate[data-phase=success] { color: var(--good); }
.tbc-refreshstate[data-phase=failure] { color: var(--danger); }
.tbc-refreshstate > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.tbc-refreshstate .tbc-spinner { width: 11px; height: 11px; border-width: 1.5px; flex: none; }
.tbc-linkstate::before,.tbc-status::before,.tbc-worker i { content: ""; display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: #8893a8; flex: none; }
.tbc-linkstate[data-online=true]::before,.tbc-status:is([data-state=done],[data-state=dispatched],[data-state=review_passed])::before,.tbc-worker i[data-running=true] { background: var(--tb-color-success); }
.tbc-status:is([data-state=done],[data-state=dispatched],[data-state=review_passed]) { color: var(--good); }
.tbc-status:is([data-state=running],[data-state=reviewing],[data-state=planning],[data-state=dispatching]) { color: var(--accent-ink); }
.tbc-status:is([data-state=running],[data-state=reviewing],[data-state=planning],[data-state=dispatching])::before { background: var(--accent); }
.tbc-status:is([data-state=needs_input],[data-state=waiting_input],[data-state=paused],[data-state=pausing]) { color: var(--tb-color-warning); }
.tbc-status:is([data-state=needs_input],[data-state=waiting_input],[data-state=paused],[data-state=pausing])::before { background: var(--tb-color-warning); }
.tbc-status:is([data-state=failed],[data-state=rejected],[data-state=blocked],[data-state=input_blocked]) { color: var(--danger); }
.tbc-status:is([data-state=failed],[data-state=rejected],[data-state=blocked],[data-state=input_blocked])::before { background: var(--tb-color-danger); }
.tbc-status:is([data-state=queued],[data-state=pending])::before { background: var(--tb-color-warning); }
.tbc-content { flex: 1; min-height: 0; overflow-x: hidden; overflow-y: auto; overscroll-behavior: contain; }
.tbc-page { width: 100%; max-width: 1480px; min-width: 0; margin-inline: auto; padding: clamp(var(--tb-space-4), 2.6cqw, var(--tb-space-7)) clamp(var(--tb-space-3), 3.1cqw, 42px) var(--tb-space-7); }
.tbc-pagefill { display: flex; flex-direction: column; height: 100%; min-height: 0; max-width: 100%; padding: var(--tb-space-3) clamp(var(--tb-space-2), 1.9cqw, 22px); }
.tbc-pagehead { display: flex; flex-wrap: wrap; gap: var(--tb-space-3); justify-content: space-between; align-items: center; margin-bottom: var(--tb-space-5); }
.tbc-pagehead h1 { margin: 0; }
.tbc-actions { flex-wrap: wrap; justify-content: flex-end; min-width: 0; }
.tbc-button { min-height: var(--tb-control); border: var(--tb-border); border-radius: var(--tb-radius-md); padding: 5px 10px; background: var(--surface); font-weight: 570; white-space: nowrap; box-shadow: var(--tb-shadow-1); transition: background-color var(--tb-motion-fast) var(--tb-ease), border-color var(--tb-motion-fast) var(--tb-ease), color var(--tb-motion-fast) var(--tb-ease), box-shadow var(--tb-motion-fast) var(--tb-ease); }
.tbc-button:not(:disabled):hover,.tbc-button[aria-pressed=true] { background: var(--tint); color: var(--accent-ink); border-color: var(--tb-color-accent-line); }
.tbc-button:not(:disabled):active { background: #e6e4fc; color: var(--accent-ink); border-color: var(--tb-color-accent-line); box-shadow: inset 0 1px 2px #1721331f; }
.tbc-button[aria-pressed=true] { box-shadow: inset 0 0 0 1px var(--tb-color-accent-line); }
.tbc-primary { background: var(--accent); color: #fff !important; border-color: var(--accent); box-shadow: 0 1px 2px #4a3fdc40; }
.tbc-primary:not(:disabled):hover { background: #3a2fca; border-color: #3a2fca; color: #fff; box-shadow: 0 2px 6px #4a3fdc38; }
.tbc-primary:not(:disabled):active { background: #3329b8; border-color: #3329b8; box-shadow: inset 0 1px 2px #1c176b4d; }
.tbc-button.tbc-danger { color: var(--danger); }
.tbc-button.tbc-danger:not(:disabled):hover { background: var(--tb-color-danger-tint); color: var(--danger); border-color: var(--tb-color-danger-line); }
.tbc-panel { min-width: 0; border: var(--tb-border); border-radius: var(--tb-radius-lg); background: var(--surface); box-shadow: var(--tb-shadow-1); }
.tbc-sectionhead { display: flex; justify-content: space-between; align-items: center; gap: var(--tb-space-3); padding: var(--tb-space-3) var(--tb-space-4); border-bottom: var(--tb-border); }
.tbc-sectionhead h2 { color: var(--tb-color-ink); }
.tbc-sectionhead > span { color: var(--muted); font-size: 12px; }
.tbc-empty { padding: var(--tb-space-6) var(--tb-space-4); color: var(--muted); text-align: center; line-height: 1.65; overflow-wrap: anywhere; }
.tbc-notice { color: var(--good); padding: 6px 0; overflow-wrap: anywhere; font-size: var(--tb-text-md); }
.tbc-notice[data-error=true] { color: var(--danger); font-weight: 590; }
.tbc-banner { margin: var(--tb-space-3) var(--tb-space-6) 0; border-radius: var(--tb-radius-md); border: var(--tb-border); border-left: 3px solid var(--tb-color-danger); background: var(--tb-color-danger-tint); display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--tb-space-2); padding: var(--tb-space-2) var(--tb-space-3); box-shadow: var(--tb-shadow-1); }
.tbc-banner .tbc-notice { flex: 1 1 220px; min-width: 0; }
.tbc-id { color: var(--muted); font: 11px/1.5 ui-monospace, "SFMono-Regular", monospace; overflow-wrap: anywhere; }
.tbc-homehost { height: 100%; }
.tbc-home { max-width: 1180px; height: 100%; min-height: 420px; display: flex; flex-direction: column; }
.tbc-chat { display: flex; flex-direction: column; flex: 1; min-width: 0; min-height: 0; background: var(--surface); border: var(--tb-border); border-radius: var(--tb-radius-lg); overflow: hidden; box-shadow: var(--tb-shadow-1); }
.tbc-stream { flex: 1; min-width: 0; min-height: 100px; overflow-x: hidden; overflow-y: auto; padding: var(--tb-space-4) var(--tb-space-5); }
.tbc-stream > .tbc-empty { min-height: 100%; display: grid; place-items: center; }
.tbc-exchange { display: grid; gap: 10px; margin-bottom: 20px; }
.tbc-user { justify-self: end; width: fit-content; max-width: 88%; padding: 9px 13px; background: #f0efff; border: 1px solid #e3e1fb; border-radius: 10px 10px 2px 10px; }
.tbc-user p { white-space: pre-wrap; overflow-wrap: anywhere; }
.tbc-user small { display: block; margin-top: 4px; overflow-wrap: anywhere; }
.tbc-reply { display: flex; align-items: flex-start; gap: 9px; max-width: 95%; }
.tbc-reply > div { display: grid; justify-items: start; gap: 5px; background: var(--paper); border: 1px solid var(--border); border-radius: 2px 10px 10px; padding: 7px 10px; min-width: 0; }
.tbc-reply .tbc-button { white-space: normal; text-align: left; }
.tbc-plansteps { margin: 0; padding-left: 19px; }
.tbc-compose { flex: 0 0 auto; padding: 12px 15px; border-top: 1px solid var(--border); background: var(--paper); }
.tbc-draftbar { display: flex; align-items: center; justify-content: space-between; gap: var(--tb-space-2); flex-wrap: wrap; margin-bottom: 9px; padding: 7px 10px; border: 1px solid #e2d09a; border-radius: var(--tb-radius-md); background: var(--tb-color-warning-tint); color: #6d5512; font-size: var(--tb-text-md); }
.tbc-draftbar > span { flex: 1 1 200px; min-width: 0; overflow-wrap: anywhere; }
.tbc-draftbar .tbc-actions { flex: 0 0 auto; gap: 6px; }
.tbc-compose textarea { min-height: 64px; max-height: 180px; }
.tbc-compose textarea:disabled,.tbc-compose input:disabled { opacity: .72; }
.tbc-sendhint { display: block; margin-top: 4px; }
.tbc-composebar { display: flex; align-items: end; gap: 12px; margin-top: 8px; padding-top: 2px; position: sticky; bottom: 0; background: var(--paper); }
.tbc-composebar .tbc-field { flex: 1; }
.tbc-composebar .tbc-button { min-height: 36px; }
.tbc-composebar .tbc-primary { display: inline-flex; align-items: center; justify-content: center; gap: 8px; }
.tbc-composebar .tbc-primary[aria-busy=true] { cursor: progress; }
.tbc-spinner { width: 14px; height: 14px; box-sizing: border-box; border: 2px solid var(--tb-color-accent-line); border-top-color: var(--accent); border-radius: 50%; animation: tbc-spin .7s linear infinite; flex: none; }
.tbc-primary .tbc-spinner { border-color: rgba(255,255,255,.4); border-top-color: #fff; }
.tbc-pendingline { display: inline-flex; align-items: center; gap: 8px; color: var(--accent-ink); font-weight: 640; }
@keyframes tbc-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .tbc-spinner { animation: none; } }
.tbc-compose[data-dragging=true] { outline: 2px dashed var(--accent); outline-offset: -4px; background: var(--tint); }
.tbc-attachbar,.tbc-attachments { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; margin: 8px 0 0; padding: 0; }
.tbc-attachment { display: inline-flex; align-items: center; min-width: 0; max-width: 100%; gap: 7px; padding: 4px 7px; background: var(--surface); border: 1px solid var(--border); border-radius: 7px; }
.tbc-attachment span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tbc-attachment img { width: 34px; height: 34px; object-fit: cover; border-radius: 4px; }
.tbc-attachment .tbc-button { min-height: 25px; padding: 1px 6px; }
.tbc-home { max-width: 1180px; height: 100%; min-height: 420px; display: flex; flex-direction: column; }
.tbc-homebody { display: grid; grid-template-columns: minmax(210px, 264px) minmax(0, 1fr); gap: 14px; flex: 1; min-height: 0; }
.tbc-convo { display: flex; flex-direction: column; overflow: hidden; }
.tbc-convohead { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 12px 13px 10px; border-bottom: 1px solid var(--border); background: var(--paper); }
.tbc-convohead h2 { font-size: 13px; font-weight: 660; }
.tbc-convohead span { color: var(--muted); font-size: 12px; }
.tbc-convolist { flex: 1; min-width: 0; min-height: 0; overflow-x: hidden; overflow-y: auto; display: grid; gap: var(--tb-space-1); align-content: start; padding: var(--tb-space-2); }
.tbc-convobtn { display: grid; gap: 3px; width: 100%; min-width: 0; padding: var(--tb-space-2) 10px; text-align: left; background: var(--surface); border: 1px solid transparent; border-radius: var(--tb-radius-md); transition: background-color var(--tb-motion-fast) var(--tb-ease), border-color var(--tb-motion-fast) var(--tb-ease), box-shadow var(--tb-motion-fast) var(--tb-ease); }
.tbc-convobtn:hover { background: var(--paper); border-color: var(--border); }
.tbc-convobtn:active { background: #eef0f8; border-color: var(--tb-color-border-strong); }
.tbc-convobtn[aria-pressed=true] { background: var(--tint); border-color: var(--tb-color-accent-line); box-shadow: inset 2px 0 0 var(--tb-color-accent); }
.tbc-convobtn strong { font-size: 13px; font-weight: 620; line-height: 1.4; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; }
.tbc-convobtn .tbc-rowmeta { font-size: 11px; }
.tbc-convoheadmeta { display: inline-flex; align-items: center; gap: 6px; }
.tbc-convoalert { padding: 1px 7px; border: 1px solid var(--tb-color-danger-line); border-radius: 6px; background: var(--tb-color-danger-tint); color: var(--danger); font-size: 11px; font-weight: 650; line-height: 1.5; white-space: nowrap; font-variant-numeric: tabular-nums; }
.tbc-convobtn[data-attention=true] { border-color: var(--tb-color-danger-line); background: var(--tb-color-danger-wash); }
.tbc-convobtn[data-attention=true]:hover { background: var(--tb-color-danger-tint); border-color: var(--tb-color-danger-line); }
.tbc-convobtn[data-attention=true] strong { color: var(--danger); }
.tbc-convoreason { display: block; font-size: 11px; line-height: 1.45; color: var(--danger); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tbc-convoitem { display: grid; gap: 4px; min-width: 0; }
.tbc-convoactions { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; padding: 0 2px 3px; }
.tbc-convoactions .tbc-button { min-height: 24px; padding: 1px 9px; font-size: 12px; }
.tbc-convonote { font-size: 11px; line-height: 1.4; color: var(--muted); }
.tbc-convoerror { font-size: 11px; line-height: 1.4; color: var(--danger); }
.tbc-progresscount { color: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.tbc-convoempty { flex: 1; display: grid; place-items: center; }
.tbc-convotools { padding: 8px 8px 0; }
.tbc-convotools .tbc-button { width: 100%; }
.tbc-chathead { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 11px 16px; border-bottom: 1px solid var(--border); background: var(--paper); }
.tbc-chathead h1 { font-size: 15px; font-weight: 690; letter-spacing: 0; }
.tbc-composeclosed { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 11px 15px; border-top: 1px solid var(--border); background: var(--paper); }
.tbc-composeclosed small { color: var(--muted); }
.tbc-tlhead { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.tbc-convometa { display: flex; flex-wrap: wrap; align-items: stretch; gap: 6px 16px; margin: 7px 0 0; padding: 7px 9px; border: 1px solid var(--border); border-radius: 8px; background: var(--paper); }
.tbc-convometaitem { display: grid; gap: 1px; min-width: 88px; }
.tbc-convometa dt { color: var(--muted); font-size: 11px; font-weight: 620; line-height: 1.35; }
.tbc-convometa dd { margin: 0; font-size: 12px; line-height: 1.45; font-variant-numeric: tabular-nums; }
.tbc-convoblock { list-style: none; display: grid; gap: 5px; margin: 6px 0 0; padding: 0; }
.tbc-convoblockrow { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 7px; width: 100%; padding: 5px 8px; text-align: left; background: var(--tb-color-danger-wash); border: 1px solid var(--tb-color-danger-line); border-radius: var(--tb-radius-sm); }
.tbc-convoblockrow[data-clickable=true] { cursor: pointer; }
.tbc-convoblockrow[data-clickable=true]:hover { background: var(--tb-color-danger-tint); border-color: var(--tb-color-danger-line); }
.tbc-convoblockrow strong { font-size: 12px; font-weight: 650; overflow-wrap: anywhere; }
.tbc-convoblockrow small { min-width: 0; color: var(--danger); font-size: 11px; overflow-wrap: anywhere; }
.tbc-convogoalcheck { margin: 8px 0 0; padding: 7px 9px; border: 1px solid var(--border); border-radius: 8px; background: var(--paper); }
.tbc-convogoalcheck h3 { margin: 0; color: var(--muted); font-size: 12px; font-weight: 660; line-height: 1.5; }
.tbc-stepdelivery { display: grid; gap: 7px; width: 100%; margin: 8px 0 3px; padding: 9px 10px; border: 1px solid var(--border); border-left: 3px solid var(--tb-color-accent-line); border-radius: var(--tb-radius-md); background: var(--surface); }
.tbc-stepdeliveryhead { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 4px 10px; }
.tbc-stepdeliveryhead strong { color: var(--muted); font-size: 11px; font-weight: 700; letter-spacing: .08em; }
.tbc-stepresult { color: var(--tb-color-ink-soft); font-size: 12px; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere; }
.tbc-convofiles { list-style: none; display: grid; gap: 4px; margin: 0; padding: 0; }
.tbc-convofile { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 3px 10px; min-width: 0; padding: 4px 7px; border: 1px solid var(--border); border-radius: var(--tb-radius-sm); background: var(--paper); }
.tbc-convofilepath { min-width: 0; font: 11px/1.45 ui-monospace, "SFMono-Regular", monospace; overflow-wrap: anywhere; }
.tbc-filelink { display: inline-flex; min-width: 0; max-width: 100%; min-height: 0; padding: 0; border: 0; border-radius: 3px; background: none; color: var(--text); font: 11px/1.45 ui-monospace, "SFMono-Regular", monospace; text-align: left; overflow-wrap: anywhere; cursor: pointer; text-decoration: underline; text-decoration-color: #0000; text-underline-offset: 2px; }
.tbc-filelink:hover { color: var(--accent); text-decoration-color: currentColor; }
.tbc-filelink:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.tbc-filelinks { display: grid; gap: 1px; margin: 4px 0 0; }
.tbc-filepreview { width: min(100%, 900px); grid-template-rows: auto auto auto minmax(0, 1fr); }
.tbc-filepreviewhead { display: flex; align-items: flex-start; gap: 8px; }
.tbc-filepreviewhead > div { flex: 1; min-width: 0; display: grid; gap: 2px; }
.tbc-filepreviewhead small { color: var(--muted); font-size: 11px; }
.tbc-filepreviewhead strong { font: 620 13px/1.35 ui-monospace, "SFMono-Regular", monospace; overflow-wrap: anywhere; }
.tbc-filepreviewmeta { display: flex; flex-wrap: wrap; gap: 4px 12px; color: var(--muted); }
.tbc-filepreviewmeta small { color: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
.tbc-filepreviewbody { margin: 0; min-height: 160px; max-height: 66vh; overflow: auto; padding: 10px 12px; background: var(--paper); border: 1px solid var(--border); border-radius: 8px; white-space: pre-wrap; overflow-wrap: anywhere; font: 12px/1.55 ui-monospace, "SFMono-Regular", monospace; }
.tbc-convofilesize { color: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.tbc-convonooutput { color: var(--muted); font-size: 11px; }
.tbc-convomore { display: block; margin-top: 4px; color: var(--muted); font-size: 11px; }
.tbc-stepdelivery .tbc-filelink { min-height: 26px; padding-block: 2px; }
.tbc-outputlinks { display: flex; flex-wrap: wrap; align-items: center; gap: 5px 9px; margin-top: 8px; min-width: 0; }
.tbc-outputlinks > span { flex: none; color: var(--muted); font-size: 10px; font-weight: 620; }
.tbc-outputlinklist { display: flex; flex-wrap: wrap; gap: 5px; min-width: 0; }
.tbc-outputlink { display: inline-flex; align-items: center; gap: 5px; max-width: 100%; min-height: 25px; padding: 2px 8px; border: 1px solid var(--border); border-radius: 999px; background: var(--paper); color: var(--accent-ink); font-size: 11px; line-height: 1.4; text-decoration: none; overflow-wrap: anywhere; }
.tbc-outputlink[data-kind=feishu] { border-color: var(--tb-color-accent-line); background: var(--tint); }
.tbc-outputlink:hover { border-color: var(--accent); background: var(--accent-soft); text-decoration: underline; text-underline-offset: 2px; }
.tbc-outputlink:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.tbc-outputlink > span { flex: none; text-decoration: none; }
.tbc-finalreply { width: min(95%, 800px); margin-top: 10px; }
.tbc-convofinal { display: grid; gap: 14px; width: 100%; min-width: 0; padding: 18px; border: 1px solid #cfe2d8; border-left: 4px solid var(--tb-color-success); border-radius: 4px 14px 14px 4px; background: linear-gradient(135deg, var(--tb-color-success-tint), var(--surface) 72%); box-shadow: var(--tb-shadow-2); }
.tbc-convofinal[data-gate=none] { border-left-color: var(--tb-color-border-strong); background: var(--surface); }
.tbc-convofinaleyebrow { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px 12px; color: var(--good); font: 700 10px/1.4 ui-monospace, "SFMono-Regular", monospace; letter-spacing: .12em; text-transform: uppercase; }
.tbc-convofinal[data-gate=none] .tbc-convofinaleyebrow { color: var(--muted); }
.tbc-convofinalhead { display: flex; flex-wrap: wrap; align-items: end; justify-content: space-between; gap: 10px 20px; }
.tbc-convofinalhead h2 { font: 700 24px/1.25 "Songti SC", "STSong", "Noto Serif CJK SC", serif; letter-spacing: .03em; }
.tbc-convofinalhead p { margin-top: 5px; color: var(--tb-color-ink-soft); font-size: 13px; }
.tbc-convofinalcount { display: grid; gap: 1px; text-align: right; }
.tbc-convofinalcount small { font-size: 10px; letter-spacing: .08em; }
.tbc-convofinalcount strong { color: var(--good); font: 700 24px/1.2 ui-monospace, "SFMono-Regular", monospace; font-variant-numeric: tabular-nums; }
.tbc-convofinal[data-gate=none] .tbc-convofinalcount strong { color: var(--muted); }
.tbc-convofinalmeta { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 10px 16px; margin: 0; padding: 11px 0; border-block: 1px solid #dce9e2; }
.tbc-convofinalmeta div { display: grid; gap: 2px; min-width: 0; }
.tbc-convofinalmeta dt { color: var(--muted); font-size: 11px; }
.tbc-convofinalmeta dd { margin: 0; font-size: 12px; font-weight: 620; overflow-wrap: anywhere; }
.tbc-convofinalsummary { display: grid; gap: 5px; padding: 10px 12px; border: 1px solid #dce9e2; border-radius: var(--tb-radius-md); background: #ffffffb8; }
.tbc-convofinalsummary small { color: var(--good); font-weight: 650; }
.tbc-convofinalsummary p { color: var(--tb-color-ink-soft); font-size: 13px; line-height: 1.7; white-space: pre-wrap; overflow-wrap: anywhere; }
.tbc-convofinalnote { color: var(--muted); font-size: 11px; }
.tbc-convofinalfoot { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 14px; }
.tbc-convofinalfoot small { flex: 1 1 240px; color: var(--muted); line-height: 1.5; }
.tbc-convofinalfoot .tbc-button { min-height: 28px; padding-block: 2px; font-size: 12px; }
.tbc-convogoalhead { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 2px 8px; }
.tbc-convogoalhead small { color: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
.tbc-convogoalcheck .tbc-data { padding: 3px 0 0; }
.tbc-convogoalcheck .tbc-data pre { max-height: 80px; padding: 4px 7px; font-size: 11px; }
.tbc-convogoalactions { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; margin-top: 5px; }
.tbc-convogoalactions .tbc-button { min-height: 24px; padding: 1px 9px; font-size: 12px; }
.tbc-convoblockrow[data-level=warning] { background: var(--tb-color-warning-tint); border-color: var(--tb-color-warning-line); }
.tbc-convoblockrow[data-level=warning] small { color: var(--tb-color-warning); }
.tbc-convoblockrow[data-level=critical] { background: var(--tb-color-danger-tint); border-color: var(--tb-color-danger-line); }
.tbc-timeline { width: 100%; list-style: none; display: grid; gap: 9px; margin: 6px 0 0; padding: 0; }
.tbc-tl { position: relative; display: grid; grid-template-columns: 11px minmax(0, 1fr); gap: 9px; align-items: start; }
.tbc-tl:not(:last-child)::before { content: ""; position: absolute; left: 5px; top: 13px; bottom: -9px; width: 1px; background: var(--border); }
.tbc-tl-dot { width: 11px; height: 11px; margin-top: 3px; border-radius: 50%; background: #c3cad8; box-shadow: inset 0 0 0 2px var(--surface); z-index: 1; }
.tbc-tl:is([data-state=done],[data-state=review_passed]) .tbc-tl-dot { background: var(--tb-color-success); }
.tbc-tl:is([data-state=running],[data-state=reviewing],[data-state=planning],[data-state=dispatching]) .tbc-tl-dot { background: var(--accent); animation: tbc-pulse 1.4s ease-in-out infinite; }
.tbc-tl:is([data-state=failed],[data-state=rejected],[data-state=blocked]) .tbc-tl-dot { background: var(--tb-color-danger); }
.tbc-tl:is([data-state=queued],[data-state=pending]) .tbc-tl-dot { background: var(--tb-color-warning); }
.tbc-tl:is([data-state=waiting]) .tbc-tl-dot { background: transparent; box-shadow: inset 0 0 0 2px #c3cad8; }
.tbc-tl strong { display: block; font-size: 13px; font-weight: 620; overflow-wrap: anywhere; }
.tbc-tl small { display: block; overflow-wrap: anywhere; }
@keyframes tbc-pulse { 50% { opacity: .35; } }
@media (prefers-reduced-motion: reduce) { .tbc-tl[data-state] .tbc-tl-dot { animation: none; } }
.tbc-field { display: grid; gap: 4px; min-width: 0; }
.tbc-field > span { color: var(--muted); font-size: 12px; font-weight: 620; }
.tbc-pipeline { flex: 1; min-height: 0; display: grid; grid-template-columns: minmax(188px, 21%) minmax(0, 1fr); gap: 12px; align-items: stretch; }
.tbc-listpanel { display: flex; flex-direction: column; overflow: hidden; min-height: 0; }
.tbc-listhead { display: flex; align-items: center; gap: 7px; padding: 7px 9px; border-bottom: 1px solid var(--border); }
.tbc-listhead > strong { flex: 1; color: var(--muted); font-size: 12px; font-weight: 620; }
.tbc-listhead .tbc-button { min-height: 25px; padding: 1px 8px; font-size: 12px; }
.tbc-search { width: calc(100% - 18px) !important; margin: 7px 9px; }
.tbc-pipeline-list { flex: 1; min-height: 0; overflow-x: auto; overflow-y: auto; padding: 0 7px 7px; }
.tbc-flowrow,.tbc-taskrow { width: 100%; display: grid; gap: 4px; min-width: 0; background: transparent; border: 1px solid transparent; border-radius: var(--tb-radius-md); text-align: left; padding: 9px 10px; transition: background-color var(--tb-motion-fast) var(--tb-ease), border-color var(--tb-motion-fast) var(--tb-ease), box-shadow var(--tb-motion-fast) var(--tb-ease); }
.tbc-flowrow > strong,.tbc-taskrow > strong { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--tb-text-md); }
.tbc-flowrow:hover,.tbc-taskrow:hover { background: var(--paper); border-color: var(--border); }
.tbc-flowrow:active,.tbc-taskrow:active { background: #edf0f8; border-color: var(--tb-color-border-strong); }
.tbc-flowrow[aria-pressed=true],.tbc-taskrow[aria-pressed=true] { background: var(--tint); border-color: var(--tb-color-accent-line); color: var(--accent-ink); box-shadow: inset 2px 0 0 var(--tb-color-accent); }
.tbc-rowmeta { flex-wrap: wrap; }
.tbc-flowrow .tbc-rowmeta,.tbc-taskrow .tbc-rowmeta { justify-content: space-between; }
.tbc-progress { display: inline-flex; align-items: center; gap: 8px; color: var(--muted); white-space: nowrap; font-size: 11px; font-variant-numeric: tabular-nums; }
.tbc-progress progress { width: min(110px, 100%); height: 5px; border: 0; border-radius: 4px; background: #e8eaf2; appearance: none; }
.tbc-progress progress::-webkit-progress-bar { background: #e5e7f0; border-radius: 4px; }
.tbc-progress progress::-webkit-progress-value { background: var(--accent); border-radius: 4px; }
.tbc-progress progress::-moz-progress-bar { background: var(--accent); border-radius: 4px; }
.tbc-progress[data-state=running] progress::-webkit-progress-value { background: var(--tb-color-info); }
.tbc-progress[data-state=running] progress::-moz-progress-bar { background: var(--tb-color-info); }
.tbc-progress[data-state=done] progress::-webkit-progress-value { background: var(--tb-color-success); }
.tbc-progress[data-state=done] progress::-moz-progress-bar { background: var(--tb-color-success); }
.tbc-flowrow .tbc-progress progress { flex: 1; width: auto; }
.tbc-flow-main { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.tbc-flowpanel { flex: 1; min-height: 0; display: flex; flex-direction: column; overflow: hidden; }
.tbc-flowdeliveryview { flex: 1; min-height: 0; overflow-y: auto; padding: 10px 0 12px; }
.tbc-graph[hidden],.tbc-flowdeliveryview[hidden] { display: none; }
.tbc-flowhead { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; padding: 6px 10px; gap: 4px 10px; }
.tbc-flowtitle { display: flex; align-items: center; gap: 8px; min-width: 0; }
.tbc-flowhead h2 { font-size: 14px; overflow-wrap: anywhere; }
.tbc-flowhead .tbc-button { min-height: 25px; padding: 1px 8px; font-size: 12px; }
.tbc-flowhead select { width: auto; min-height: 25px; padding: 1px 6px; font-size: 12px; }
.tbc-gate { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px; margin: 0 10px 6px; padding: 5px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--paper); font-size: 12px; }
.tbc-gate strong { color: var(--muted); font-size: 12px; font-weight: 650; }
.tbc-gate > span { font-weight: 650; }
.tbc-gate[data-state=passed] > span { color: var(--good); }
.tbc-gate[data-state=failed] > span { color: var(--danger); }
.tbc-gate[data-state=pending] > span { color: var(--tb-color-warning); }
.tbc-gate small { min-width: 0; overflow-wrap: anywhere; }
.tbc-isolation { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; margin: 0 10px 6px; padding: 5px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--paper); font-size: 12px; }
.tbc-isolation strong { color: var(--muted); font-size: 12px; font-weight: 650; }
.tbc-isolation > span { font-weight: 650; }
.tbc-isolation[data-mode=worktree] > span { color: var(--accent-ink); }
.tbc-isolation small { min-width: 0; overflow-wrap: anywhere; }
.tbc-mergewarning { display: grid; gap: 3px; margin: 0 10px 6px; padding: 7px 9px; border: 1px solid var(--tb-color-danger-line); border-left: 3px solid var(--danger); border-radius: 7px; background: var(--tb-color-danger-tint); color: var(--danger); font-size: 12px; }
.tbc-mergewarning strong { font-size: 13px; font-weight: 720; }
.tbc-mergewarning p { margin: 0; color: var(--danger); overflow-wrap: anywhere; }
.tbc-mergewarning ul { list-style: none; display: grid; gap: 2px; margin: 0; padding: 0; font: 11px/1.45 ui-monospace, "SFMono-Regular", monospace; overflow-wrap: anywhere; }
.tbc-scopehint { display: grid; gap: 3px; margin: 3px 0 0; padding: 8px 9px; border: 1px solid var(--tb-color-warning-line); border-left: 3px solid var(--tb-color-warning); border-radius: 7px; background: #fffdf6; font-size: 12px; }
.tbc-scopehint p { margin: 0; overflow-wrap: anywhere; }
.tbc-scopehint ul { list-style: none; display: grid; gap: 2px; margin: 0; padding: 0; font: 11px/1.45 ui-monospace, "SFMono-Regular", monospace; overflow-wrap: anywhere; }
.tbc-flowpanel > .tbc-notice { margin: 0 10px 5px; }
.tbc-flow-empty { display: grid; align-content: center; min-height: 220px; }
.tbc-flowdeliveries { flex: none; margin: 0 10px; padding: 14px; border: 1px solid var(--border); border-radius: 10px; background: var(--paper); }
.tbc-flowdeliverieshead { display: flex; flex-wrap: wrap; align-items: end; justify-content: space-between; gap: 5px 12px; padding-bottom: 10px; border-bottom: 1px solid var(--border); }
.tbc-flowdeliverieshead > div { display: grid; gap: 2px; }
.tbc-flowdeliverieshead small { color: var(--muted); font: 650 10px/1.4 ui-monospace, "SFMono-Regular", monospace; letter-spacing: .1em; }
.tbc-flowdeliverieshead h2 { font-size: 14px; font-weight: 700; }
.tbc-flowdeliverieshead > span { color: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
.tbc-flowdeliverylist { list-style: none; display: grid; gap: 0; margin: 0; padding: 0; }
.tbc-flowdelivery { min-width: 0; padding: 13px 0; border-bottom: 1px solid var(--border); }
.tbc-flowdelivery:last-child { padding-bottom: 0; border-bottom: 0; }
.tbc-flowdeliveryhead { display: flex; flex-wrap: wrap; align-items: center; gap: 7px 10px; min-width: 0; }
.tbc-flowdeliveryindex { flex: none; color: var(--muted); font: 650 11px/1.4 ui-monospace, "SFMono-Regular", monospace; font-variant-numeric: tabular-nums; }
.tbc-flowdeliverytitle { flex: 1 1 220px; display: grid; gap: 2px; min-width: 0; }
.tbc-flowdeliverytitle strong { font-size: 13px; overflow-wrap: anywhere; }
.tbc-flowdeliverytitle small { color: var(--muted); font-size: 10px; overflow-wrap: anywhere; }
.tbc-flowdeliverystatus { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 3px 8px; }
.tbc-flowdeliverystatus > small { color: var(--muted); font-size: 10px; white-space: nowrap; }
.tbc-flowdeliverybody { margin: 8px 0 0 27px; min-width: 0; }
.tbc-flowdeliverypending { display: block; padding: 7px 0; color: var(--muted); font-size: 11px; }
.tbc-pipelinefinal { flex: none; width: auto; margin: 10px 10px 12px; }
@media (max-width: 640px) { .tbc-flowdeliverybody { margin-left: 0; } }
.tbc-graph { position: relative; display: flex; flex-direction: column; flex: 1; min-height: 0; border-top: 1px solid var(--border); }
.tbc-graphbar { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 3px 8px; background: var(--paper); border-bottom: 1px solid var(--border); color: var(--muted); font-size: 11px; }
.tbc-graphbar > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tbc-graphhint[data-active=true] { color: var(--accent-ink); font-weight: 650; }
.tbc-zoom { display: flex; align-items: center; gap: 5px; color: var(--muted); font-variant-numeric: tabular-nums; }
.tbc-zoom .tbc-button { min-height: 23px; padding: 0 7px; font-size: 12px; }
.tbc-zoom > span { min-width: 36px; text-align: center; }
.tbc-viewport { flex: 1; display: grid; align-items: center; overflow: auto; min-height: 260px; padding: 8px; cursor: grab; touch-action: pan-x pan-y; background: radial-gradient(#cdd3e1 0.8px, transparent 0.8px) 2px 2px / 14px 14px, #f9faff; }
.tbc-viewport[data-dragging=true] { cursor: grabbing; box-shadow: inset 0 0 0 2px #6458f344; }
.tbc-graphsize { position: relative; margin: auto; }
.tbc-graphbody { position: absolute; transform-origin: top left; user-select: none; -webkit-user-select: none; }
.tbc-wires,.tbc-node { position: absolute; inset: 0; }
.tbc-wires { pointer-events: none; }
.tbc-wire { fill: none; stroke: #8e9ab1; stroke-width: 1.6; }
.tbc-arrow { fill: #8e9ab1; }
.tbc-wires [data-focus=true] .tbc-wire { stroke: #6558ea; stroke-width: 2; }
.tbc-wires [data-focus=true] .tbc-arrow { fill: #6558ea; }
.tbc-node { display: grid; grid-template-rows: minmax(0, 1fr) auto; align-items: center; gap: 3px; padding: 9px 10px; border: 1px solid #b8c0d3; border-radius: var(--tb-radius-md); background: var(--surface); text-align: left; box-shadow: var(--tb-shadow-1); transition: background-color var(--tb-motion-fast) var(--tb-ease), border-color var(--tb-motion-fast) var(--tb-ease), box-shadow var(--tb-motion-fast) var(--tb-ease); }
.tbc-node[data-graph-focus=true] { border-color: var(--tb-color-focus); box-shadow: 0 0 0 2px #6458f333, var(--tb-shadow-1); }
.tbc-node:focus-visible { outline: 3px solid var(--tb-color-accent); outline-offset: 2px; z-index: 3; }
.tbc-node strong { font-size: 13px; line-height: 1.3; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; }
.tbc-node > span { display: flex; align-items: center; justify-content: space-between; gap: 5px; min-width: 0; }
.tbc-node > span > span { display: inline-flex; align-items: center; gap: 5px; min-width: 0; overflow: hidden; }
.tbc-node-time { margin-left: auto; color: var(--muted); font: 620 10px/1.2 ui-monospace, "SFMono-Regular", monospace; font-variant-numeric: tabular-nums; white-space: nowrap; }
.tbc-node-meta { margin-left: auto; justify-content: flex-end; }
.tbc-node-meta .tbc-node-time { margin-left: 0; }
.tbc-node-delta { display: inline-flex; flex: 0 0 auto; gap: 3px; color: var(--muted); font: 650 9.5px/1.2 ui-monospace, "SFMono-Regular", monospace; font-variant-numeric: tabular-nums; white-space: nowrap; }
.tbc-node-delta .tbc-delta-add { color: var(--good); }
.tbc-node-delta .tbc-delta-mod { color: #a8741a; }
.tbc-node-delta .tbc-delta-del { color: var(--danger); }
.tbc-node small { font-size: 10px; }
.tbc-node:hover,.tbc-node[aria-pressed=true] { border-color: var(--accent); background: var(--tint); }
.tbc-node:active { border-color: var(--tb-color-accent-ink); background: #e5e2fd; box-shadow: inset 0 1px 2px #3127b533; }
.tbc-stepbody,.tbc-taskbody { padding: 0 15px 14px; }
.tbc-drawer { position: absolute; z-index: 6; top: 0; right: 0; bottom: 0; width: min(392px, 94%); display: flex; flex-direction: column; min-width: 0; min-height: 0; background: var(--surface); border-left: var(--tb-border); box-shadow: var(--tb-shadow-3); animation: tbc-drawer-in var(--tb-motion-base) var(--tb-ease) both; }
.tbc-drawerhead { display: flex; align-items: flex-start; gap: 8px; padding: 9px 11px; border-bottom: 1px solid var(--border); }
.tbc-drawerhead > div { flex: 1; min-width: 0; display: grid; gap: 1px; }
.tbc-drawerhead small { font-size: 11px; }
.tbc-drawerhead strong { font-size: 13px; line-height: 1.35; overflow-wrap: anywhere; }
.tbc-drawerhead .tbc-button { min-height: 24px; padding: 0 8px; }
.tbc-drawerbody { flex: 1; min-height: 0; overflow: auto; display: grid; align-content: start; gap: 8px; padding: 10px 12px 14px; }
.tbc-drawerbody .tbc-stepdata { grid-template-columns: minmax(0, 1fr); }
.tbc-drawer .tbc-data pre { max-height: 200px; }
@keyframes tbc-drawer-in { from { opacity: 0; transform: translateX(18px); } to { opacity: 1; transform: none; } }
@keyframes tbc-drawer-up { from { opacity: 0; transform: translateY(18px); } to { opacity: 1; transform: none; } }
@media (prefers-reduced-motion: reduce) { .tbc-drawer { animation: none; } }
.tbc-stepbody > .tbc-button { margin-left: 9px; }
.tbc-stepdata { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 16px; }
.tbc-data { padding: 8px 0 2px; min-width: 0; }
.tbc-data > span { color: var(--muted); font-size: 12px; font-weight: 620; }
.tbc-data pre { margin: 4px 0 0; padding: 7px 9px; background: var(--paper); border: 1px solid var(--border); border-radius: 6px; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 240px; overflow: auto; font: 12px/1.55 ui-monospace, "SFMono-Regular", monospace; }
.tbc-taskexecution,.tbc-taskartifacts { margin: 8px 0 0; padding: 7px 9px; border: 1px solid var(--border); border-radius: 8px; background: var(--paper); }
.tbc-taskexecution h3,.tbc-taskartifacts h3 { margin: 0; color: var(--muted); font-size: 12px; font-weight: 660; line-height: 1.5; }
.tbc-taskexecution .tbc-stepdata,.tbc-taskartifacts .tbc-stepdata { column-gap: 12px; }
.tbc-taskexecution .tbc-data,.tbc-taskartifacts .tbc-data { padding-top: 4px; }
.tbc-taskexecution .tbc-data pre,.tbc-taskartifacts .tbc-data pre { max-height: 120px; padding: 4px 7px; font-size: 11px; }
.tbc-taskevents { margin-top: 6px; }
.tbc-taskevents > strong,.tbc-taskfiles > strong,.tbc-taskchanges > strong { display: block; color: var(--muted); font-size: 11px; font-weight: 650; line-height: 1.45; }
.tbc-taskeventlist { list-style: none; display: grid; gap: 2px; margin: 4px 0 0; padding: 0; }
.tbc-taskevent { display: grid; grid-template-columns: 30px minmax(0, 1fr); gap: 6px; align-items: baseline; min-width: 0; }
.tbc-taskeventindex { color: var(--muted); font: 10.5px/1.45 ui-monospace, "SFMono-Regular", monospace; font-variant-numeric: tabular-nums; }
.tbc-taskeventtext { min-width: 0; color: var(--text); font: 11px/1.45 ui-monospace, "SFMono-Regular", monospace; overflow-wrap: anywhere; }
.tbc-taskempty { color: var(--muted); font-size: 11px; }
.tbc-taskfiles,.tbc-taskchanges { margin-top: 7px; }
.tbc-taskchange { margin-top: 4px; }
.tbc-taskchange > strong { font-size: 11px; font-weight: 620; line-height: 1.45; }
.tbc-taskchange[data-kind=added] > strong { color: var(--good); }
.tbc-taskchange[data-kind=modified] > strong { color: #a8741a; }
.tbc-taskchange[data-kind=deleted] > strong { color: var(--danger); }
.tbc-taskpath { min-width: 0; font: 11px/1.45 ui-monospace, "SFMono-Regular", monospace; overflow-wrap: anywhere; }
.tbc-duration { color: var(--muted); font: 620 11px/17px ui-monospace, "SFMono-Regular", monospace; font-variant-numeric: tabular-nums; white-space: nowrap; }
.tbc-blocklabel { display: block; margin-bottom: 3px; color: var(--muted); font-size: 11px; font-weight: 620; letter-spacing: .01em; }
.tbc-reviewhead { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.tbc-reviewhead strong { font-size: 12px; font-weight: 690; }
.tbc-review { display: grid; gap: 5px; padding: 8px 9px; border: 1px solid var(--border); border-left: 3px solid #c3cad8; border-radius: 7px; background: var(--paper); }
.tbc-review[data-conclusion=pass] { border-left-color: #4f9d76; background: var(--tb-color-success-tint); }
.tbc-review[data-conclusion=fail] { border-left-color: var(--tb-color-danger); background: var(--tb-color-danger-tint); }
.tbc-review[data-state=running] { border-left-color: var(--accent); }
.tbc-review p { margin: 0; font-size: 12px; overflow-wrap: anywhere; }
.tbc-evidence { margin: 0; padding-left: 15px; display: grid; gap: 3px; font-size: 12px; line-height: 1.5; }
.tbc-evidence li { overflow-wrap: anywhere; }
.tbc-reviewfoot { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; }
.tbc-reviewfoot .tbc-button { min-height: 23px; margin-left: auto; padding: 1px 8px; font-size: 12px; }
.tbc-reviewtier { display: inline-flex; align-items: center; gap: 5px; margin-left: auto; color: var(--muted); font-size: 12px; }
.tbc-reviewtier select { width: auto; min-height: 26px; padding: 1px 6px; font-size: 12px; }
.tbc-queuebar { position: sticky; top: 0; z-index: 3; display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin: 0 0 13px; padding: 10px 0; background: var(--bg); }
.tbc-queuebar input { width: min(250px, 100%); }
.tbc-filters { display: inline-flex; flex-wrap: wrap; gap: 2px; max-width: 100%; padding: 3px; border: var(--tb-border); border-radius: var(--tb-radius-md); background: var(--surface); box-shadow: var(--tb-shadow-1); }
.tbc-filters .tbc-button { min-height: 27px; padding: 3px 11px; border: 0; background: transparent; color: var(--muted); box-shadow: none; }
.tbc-filters .tbc-button:not(:disabled):hover { background: var(--paper); color: var(--text); }
.tbc-filters .tbc-button[aria-pressed=true] { background: var(--tint); color: var(--accent-ink); font-weight: 660; box-shadow: inset 0 0 0 1px var(--tb-color-accent-line); }
.tbc-filters .tbc-button:not(:disabled):active { background: #e6e4fc; color: var(--accent-ink); }

.tbc-configlabel { position: relative; padding-left: 13px; }
.tbc-configlabel::before { content: ""; position: absolute; left: 0; top: 6px; width: 7px; height: 7px; border-radius: 50%; background: var(--tier-color,var(--tb-color-muted)); }
.tbc [data-tier=high] { --tier-color: #cc4f61; }
.tbc [data-tier=mid] { --tier-color: var(--tb-color-accent); }
.tbc-count { min-width: 27px; padding: 1px 6px; border-radius: 6px; text-align: center; background: var(--paper); border: 1px solid var(--border); color: var(--muted); font-variant-numeric: tabular-nums; }
.tbc-worker { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 5px; padding: 6px 13px; background: var(--paper); border-block: 1px solid var(--border); color: var(--muted); font-size: 11px; }
.tbc-worker > span { display: inline-flex; align-items: center; gap: 5px; }
.tbc-worker .tbc-button { min-height: 25px; padding: 2px 7px; }
.tbc-queue-page { max-width: 1440px; }
.tbc-qstats { display: flex; flex-wrap: wrap; gap: var(--tb-space-2); margin: -2px 0 var(--tb-space-3); min-width: 0; }
.tbc-qstat { display: inline-flex; align-items: baseline; gap: 6px; min-width: 0; padding: 6px 11px; border: var(--tb-border); border-radius: var(--tb-radius-md); background: var(--surface); box-shadow: var(--tb-shadow-1); transition: border-color var(--tb-motion-fast) var(--tb-ease); }
.tbc-qstat:hover { border-color: var(--tb-color-border-strong); }
.tbc-qstat b { font-size: 16px; font-weight: 700; letter-spacing: -.02em; font-variant-numeric: tabular-nums; }
.tbc-qstat span { color: var(--muted); font-size: var(--tb-text-sm); }
.tbc-qstat[data-state=pending] b { color: var(--tb-color-warning); }
.tbc-qstat[data-state=running] b { color: var(--accent-ink); }
.tbc-qstat[data-state=done] b { color: var(--good); }
.tbc-qstat[data-state=failed] b { color: var(--danger); }
.tbc-qstat[data-state=needs_input] b { color: var(--tb-color-warning); }
.tbc-qstat[data-state=input_blocked] b { color: var(--danger); }
.tbc-queuegrid { display: grid; grid-template-columns: minmax(0, 1.6fr) minmax(320px, .88fr); gap: var(--tb-space-3); align-items: start; min-width: 0; }
.tbc-queuepanel { overflow: hidden; min-width: 0; }
.tbc-qhead { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: var(--tb-space-3); padding: var(--tb-space-3) var(--tb-space-4) 11px; border-bottom: var(--tb-border); }
.tbc-qhead small { display: block; margin-top: 2px; }
.tbc-qtiers { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); border-bottom: 1px solid var(--border); background: var(--paper); }
.tbc-tiercard { min-width: 0; display: grid; gap: 3px; align-content: start; padding: 9px 11px 8px; border-right: 1px solid var(--border); }
.tbc-tiercard:last-child { border-right: 0; }
.tbc-tiertop { display: flex; align-items: baseline; gap: 6px; min-width: 0; }
.tbc-tiertop strong { font-size: 12px; font-weight: 680; color: var(--tier-color, var(--tb-color-muted)); }
.tbc-tiertop small { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 11px; }
.tbc-tiercard .tbc-worker { padding: 1px 0 0; border: 0; background: transparent; }
.tbc-tiercard .tbc-worker .tbc-button { min-height: 22px; padding: 1px 7px; font-size: 11px; }
.tbc-tiercounts { color: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
.tbc-tasklist { display: grid; gap: 2px; padding: 6px; }
.tbc-taskrow { position: relative; min-height: 54px; padding: 9px 11px 9px 13px; }
.tbc-taskrow:focus-visible,.tbc-flowrow:focus-visible,.tbc-convobtn:focus-visible { outline-offset: -2px; }
.tbc-taskrow::before { content: ""; position: absolute; left: 3px; top: 10px; bottom: 10px; width: 3px; border-radius: 2px; background: transparent; }
.tbc-taskrow[data-state=running]::before { background: var(--accent); }
.tbc-taskrow[data-state=pending]::before { background: #e0b256; }
.tbc-taskrow[data-state=done]::before { background: #6fc59a; }
.tbc-taskrow[data-state=failed]::before,.tbc-taskrow[data-state=canceled]::before { background: #e2a1ad; }
.tbc-taskrow .tbc-rowmeta { align-items: center; }
.tbc-taskrow time { margin-left: auto; white-space: nowrap; font-variant-numeric: tabular-nums; }
.tbc-taskrow + .tbc-taskrow:not([aria-pressed=true]) { border-top-color: transparent; }
.tbc-taskrow[data-active=true]:not([aria-pressed=true]) { border-color: var(--tb-color-accent-line); background: var(--paper); }
.tbc-rowtags { display: inline-flex; align-items: center; gap: 7px; min-width: 0; }
.tbc-tag { padding: 0 6px; border: 1px solid var(--border); border-radius: var(--tb-radius-sm); background: var(--surface); color: var(--muted); font-size: 11px; font-weight: 630; line-height: 17px; }
.tbc-tag[data-tier=high] { color: #b8384c; border-color: var(--tb-color-danger-line); background: #fdf4f5; }
.tbc-tag[data-tier=mid] { color: #4b3ed6; border-color: #dcd8fb; background: #f5f4ff; }
.tbc-checks { display: flex; flex-wrap: wrap; gap: 14px; align-items: center; }
.tbc-checks label { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; cursor: pointer; }
.tbc-checks input[type=checkbox] { width: auto; margin: 0; }
.tbc-wsbox { display: grid; gap: 8px; }
.tbc-wschips { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.tbc-wschip { display: inline-flex; align-items: center; gap: 4px; border: 1px solid var(--border); border-radius: var(--tb-radius-pill); padding: 2px 8px; background: var(--paper); font-size: 12px; color: var(--text); }
.tbc-wschip[data-active=true] { border-color: var(--accent); background: var(--tint); color: var(--accent-ink); font-weight: 600; }
.tbc-wschip button { border: 0; background: transparent; padding: 0 2px; font-size: 12px; color: inherit; line-height: 1.3; }
.tbc-wschip .tbc-wsact { color: var(--muted); font-weight: 600; }
.tbc-wschip .tbc-wsact:hover { color: var(--accent-ink); }
.tbc-wsaddrow { display: flex; gap: 8px; align-items: center; }
.tbc-wsaddrow input, .tbc-wsaddrow select { flex: 1; }
.tbc-wsrow { display: flex; gap: 8px; align-items: center; }
.tbc-wsrow > :first-child { flex: 1; min-width: 0; }
.tbc-loadmore { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; padding: 9px 12px 11px; border-top: 1px dashed var(--border); color: var(--muted); font-size: 12px; }
.tbc-loadmore .tbc-button { min-height: 27px; }
.tbc-loadend { padding: 9px 12px 11px; border-top: 1px dashed var(--border); color: var(--muted); font-size: 12px; text-align: center; }
.tbc-qplaceholder { display: grid; gap: 5px; align-content: center; justify-items: center; padding: 52px 20px; text-align: center; color: var(--muted); }
.tbc-qplaceholder strong { color: var(--text); font-size: 14px; }
.tbc-queuegrid > .tbc-taskdetail { margin-top: 0; position: sticky; top: 66px; max-height: calc(100vh - 190px); overflow: auto; }
.tbc-taskdetail { margin-top: 14px; }
.tbc-taskbody > .tbc-actions { justify-content: flex-start; margin: 8px 0 0; }
.tbc-config { max-width: 1140px; }
.tbc-configtabs { align-self: flex-start; margin: 0 0 12px; }
.tbc-configform { display: grid; gap: 12px; }
.tbc-configrow { display: grid; grid-template-columns: minmax(125px, 1fr) minmax(0, 3.3fr); gap: 18px; padding: 17px 18px; align-items: start; }
.tbc-configlabel { margin-top: 6px; }
.tbc-configfields { display: grid; grid-template-columns: minmax(150px, 1.4fr) minmax(110px, 1fr); gap: 7px 13px; }
.tbc-wide { grid-column: 1 / -1; }
.tbc-configfoot { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 2px 0; }
.tbc-overlay { position: fixed; z-index: 800; inset: 0; }
.tbc-shade { display: grid; place-items: center; position: fixed; inset: 0; z-index: 1001; padding: var(--tb-space-4); background: #17213362; }
.tbc-dialog { max-width: 100%; max-height: 90vh; overflow: auto; width: min(100%, 550px); padding: var(--tb-space-5); display: grid; gap: var(--tb-space-3); box-shadow: var(--tb-shadow-2); }
.tbc-dialog[aria-modal=true]:focus-visible,.tbc-drawer[aria-modal=true]:focus-visible,.tbc-taskdetail[aria-modal=true]:focus-visible { outline: 3px solid var(--tb-color-accent); outline-offset: 3px; }
.tbc-dialog[aria-modal=true] :focus-visible,.tbc-drawer[aria-modal=true] :focus-visible,.tbc-taskdetail[aria-modal=true] :focus-visible { outline: 3px solid var(--tb-color-accent); outline-offset: 2px; }
@container (max-width: 760px) {
  .tbc-header { padding-inline: var(--tb-space-4); gap: var(--tb-space-2); }
  .tbc-linkstate { display: none; }
  .tbc-page { padding-inline: var(--tb-space-4); }
  .tbc-pipeline { grid-template-columns: minmax(170px, 29%) minmax(0, 1fr); gap: var(--tb-space-2); }
  .tbc-homebody { grid-template-columns: minmax(160px, 200px) minmax(0, 1fr); gap: var(--tb-space-2); }
}
@container (max-width: 560px) {
  .tbc-header { grid-template-columns: minmax(0, 1fr) auto; padding-inline: var(--tb-space-3); }
  .tbc-nav { grid-column: 1 / -1; grid-row: 2; min-width: 0; }
  .tbc-nav button { flex: 1; min-width: 0; padding-inline: var(--tb-space-2); }
  .tbc-tools { grid-column: 2; grid-row: 1; gap: 6px; }
  .tbc-page { padding-top: var(--tb-space-4); padding-inline: var(--tb-space-3); }
  .tbc-pagehead { align-items: flex-start; margin-bottom: var(--tb-space-4); }
  .tbc-homebody { display: flex; flex-direction: column; min-height: 0; }
  .tbc-convo { max-height: 148px; }
  .tbc-convolist { display: flex; overflow-x: auto; padding: var(--tb-space-2); }
  .tbc-convoitem { min-width: 168px; }
  .tbc-convobtn { min-width: 168px; }
  .tbc-convobtn strong { -webkit-line-clamp: 1; }
  .tbc-pagefill { height: auto; padding-inline: var(--tb-space-2); }
  .tbc-pipeline { flex: initial; display: flex; flex-direction: column; align-items: stretch; }
  .tbc-pipeline-list { display: flex; flex: initial; max-height: 155px; overflow-x: auto; }
  .tbc-flowrow { min-width: 155px; }
  .tbc-stepdata,.tbc-configfields,.tbc-configrow { grid-template-columns: minmax(0, 1fr); }
  .tbc-configrow { gap: var(--tb-space-2); padding: var(--tb-space-3); }
  .tbc-queuebar { position: static; margin-bottom: var(--tb-space-2); }
  .tbc-queuebar input { width: 100%; }
  .tbc-filters .tbc-button { padding-inline: 7px; }
  .tbc-banner { margin-inline: var(--tb-space-3); }
  .tbc-qhead { padding-inline: var(--tb-space-3); }
}
@container (max-width: 940px) {
  .tbc-queuegrid { grid-template-columns: minmax(0, 1fr); }
  .tbc-queuegrid > .tbc-taskdetail { position: fixed; z-index: 950; inset: auto 12px 12px; max-height: 74vh; box-shadow: 0 18px 44px #17213340; }
}
@container (max-width: 660px) {
  .tbc-viewport { min-height: 400px; }
  .tbc-drawer { top: auto; left: 0; width: auto; max-height: 72%; border-left: 0; border-top: var(--tb-border); border-radius: var(--tb-radius-lg) var(--tb-radius-lg) 0 0; animation-name: tbc-drawer-up; }
  .tbc-queuebar { gap: var(--tb-space-2); }
  .tbc-qstats { gap: 6px; }
  .tbc-qtiers { grid-template-columns: minmax(0, 1fr); }
  .tbc-tiercard { border-right: 0; border-bottom: var(--tb-border); }
  .tbc-tiercard:last-child { border-bottom: 0; }
  .tbc-filters { display: flex; width: 100%; }
  .tbc-filters .tbc-button { flex: 1; }
  .tbc-taskrow time { margin-left: 0; }
  .tbc-queuegrid > .tbc-taskdetail { inset: auto var(--tb-space-2) var(--tb-space-2); border-radius: var(--tb-radius-lg); }
}
/* Compact phones (360px): the header, filters and composer wrap instead of
   widening the page. Only the graph viewport and the marked horizontal list
   remain scrollable on the x-axis. */
@container (max-width: 380px) {
  .tbc-header { padding: var(--tb-space-2) var(--tb-space-3); gap: 6px; }
  .tbc-brand { gap: 7px; }
  .tbc-brand strong { font-size: 14px; }
  .tbc-nav { gap: 2px; }
  .tbc-nav button { padding: 7px 6px; font-size: var(--tb-text-sm); }
  .tbc-tools { gap: var(--tb-space-1); }
  .tbc-tools .tbc-button { min-width: 30px; padding-inline: 6px; }
  .tbc-refreshstate { max-width: min(132px, 38cqw); }
  .tbc-page { padding: var(--tb-space-4) var(--tb-space-3) var(--tb-space-6); }
  .tbc-pagehead { gap: var(--tb-space-2); }
  .tbc-pagehead h1 { font-size: 22px; }
  .tbc-pagehead .tbc-actions { width: 100%; justify-content: flex-start; }
  .tbc-pagehead .tbc-actions .tbc-button { flex: 1 1 auto; }
  .tbc-qstats { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .tbc-qstat { justify-content: space-between; padding-inline: var(--tb-space-2); }
  .tbc-filters .tbc-button { flex: 1 1 calc(50% - 2px); padding-inline: 5px; }
  .tbc-composebar { flex-wrap: wrap; }
  .tbc-composebar .tbc-button { flex: 1 0 100%; }
  .tbc-compose { padding-inline: var(--tb-space-3); }
  .tbc-draftbar { padding: var(--tb-space-2); }
  .tbc-dialog { padding: var(--tb-space-3); }
  .tbc-qhead { gap: var(--tb-space-2); }
  .tbc-sectionhead { padding: var(--tb-space-3); }
  .tbc-taskdetail { inset: auto 6px 6px; }
  .tbc-checks { gap: var(--tb-space-2); }
  .tbc-configfoot { align-items: flex-start; flex-direction: column; }
}
/* Wide desktop (1280px): extra breathing room, never a wider content column
   than the viewport permits. */
@container (min-width: 1200px) {
  .tbc-homebody { grid-template-columns: minmax(232px, 272px) minmax(0, 1fr); gap: var(--tb-space-4); }
  .tbc-queuegrid { grid-template-columns: minmax(0, 1.65fr) minmax(360px, .9fr); }
  .tbc-page { padding-inline: clamp(var(--tb-space-5), 3.1cqw, 42px); }
}
/* Coarse pointers get comfortable hit areas on primary controls and rows;
   dense inline actions keep their compact 24-28px rhythm. */
@media (pointer: coarse) {
  .tbc-header .tbc-button,.tbc-pagehead .tbc-button,.tbc-composebar .tbc-button,.tbc-dialog .tbc-button,.tbc-qhead .tbc-button,.tbc-filters .tbc-button { min-height: var(--tb-touch); }
  .tbc-nav button { min-height: 40px; }
  .tbc-flowrow,.tbc-taskrow,.tbc-convobtn,.tbc-convoitem { min-height: var(--tb-touch); }
  .tbc-wschip { min-height: 36px; }
}
/* Motion is opt-in feedback only: colour, border and shadow, never geometry.
   The reduce block fully disables transitions, animations and smooth scroll. */
@media (prefers-reduced-motion: reduce) {
  .tbc, .tbc *, .tbc *::before, .tbc *::after {
    animation: none !important;
    transition: none !important;
    scroll-behavior: auto !important;
  }
}
`;
  const DONE = new Set(["done", "failed", "canceled", "input_blocked"]);
  const stringValue = (value) => String(value ?? "");
  const date = new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const formatDate = (value) => value && !Number.isNaN(Date.parse(value)) ? date.format(new Date(value)) : "";
  const exactDate = new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  const formatExact = (value) => value && !Number.isNaN(Date.parse(value)) ? exactDate.format(new Date(value)) : "";
  // A task's own clock: claimed -> settled. Running tasks keep counting until
  // the next overview poll instead of pretending to be finished.
  const formatDuration = (seconds) => {
    if (!Number.isFinite(seconds) || seconds < 0) return "";
    const total = Math.round(seconds);
    if (total < 60) return total + " 秒";
    const minutes = Math.floor(total / 60);
    if (minutes < 60) return minutes + " 分" + (total % 60 ? " " + (total % 60) + " 秒" : "");
    return Math.floor(minutes / 60) + " 小时" + (minutes % 60 ? " " + (minutes % 60) + " 分" : "");
  };
  const taskDuration = (task) => {
    if (!task) return "";
    const started = Date.parse(task.started_at || "");
    if (Number.isNaN(started)) return "";
    const settled = Date.parse(task.finished_at || "");
    const end = !Number.isNaN(settled) ? settled : DONE.has(task.status) ? NaN : Date.now();
    return Number.isNaN(end) ? "" : formatDuration((end - started) / 1000);
  };
  // Conversation clock: plan start -> progress finish, or `now` while the plan
  // is still running so each overview poll advances the displayed elapsed time.
  const conversationElapsed = (plan, now) => {
    const progress = plan && typeof plan.progress === "object" && plan.progress ? plan.progress : null;
    const started = Date.parse((progress && progress.started_at) || (plan && plan.created_at) || "");
    if (Number.isNaN(started)) return "";
    const finished = Date.parse((progress && progress.finished_at) || "");
    const end = !Number.isNaN(finished) ? finished : Number(now);
    return Number.isFinite(end) ? formatDuration((end - started) / 1000) : "";
  };
  const taskTimingTitle = (task) => [
    task?.created_at && "到达 " + formatExact(task.created_at),
    task?.started_at && "开始 " + formatExact(task.started_at),
    task?.finished_at && "结束 " + formatExact(task.finished_at),
    taskDuration(task) && "执行时长 " + taskDuration(task),
  ].filter(Boolean).join(" · ");
  const CONCLUSION_LABELS = { pass: "复核通过", fail: "复核未通过", inconclusive: "证据不足" };
  const REVIEW_STATES = { pending: "等待复核", running: "复核中", done: "复核已结束", failed: "复核失败", canceled: "复核已取消" };
  // Review runs on the high tier by default, but an exhausted subscription
  // should not block re-checking evidence: the chosen tier is remembered.
  const REVIEW_QUEUE_KEY = "tb-console-review-queue";
  function rememberedReviewQueue() {
    try {
      const saved = localStorage.getItem(REVIEW_QUEUE_KEY) || "";
      return saved in QUEUES ? saved : "high";
    } catch { return "high"; }
  }
  function rememberReviewQueue(queue) {
    try { if (queue in QUEUES) localStorage.setItem(REVIEW_QUEUE_KEY, queue); } catch { /* the current choice still applies */ }
  }
  const countStates = (items, statusOf) => items.reduce((acc, task) => {
    const status = statusOf(task);
    if (acc[status] !== undefined) acc[status] += 1;
    return acc;
  }, { pending: 0, running: 0, reviewing: 0, done: 0, failed: 0, canceled: 0, needs_input: 0, input_blocked: 0 });

  function reviewState(review, tasks) {
    if (DONE.has(review.status)) return review.status;
    return tasks.find((task) => task.id === review.task_id)?.status || review.status;
  }

  function currentStepReviews(step, tasks) {
    const attempt = tasks.find((task) => task.id === step.task_id)?.attempt_id;
    return (step.reviews || []).filter((review) =>
      (!review.reviewed_task_id || review.reviewed_task_id === step.task_id) &&
      (!review.reviewed_attempt_id || !attempt || review.reviewed_attempt_id === attempt));
  }

  function stepReviewStatus(step, tasks) {
    if (step.status !== "rejected" || !step.task_id) return "";
    const reviews = currentStepReviews(step, tasks);
    if (reviews.some((review) => ["pending", "running"].includes(reviewState(review, tasks)))) {
      return "reviewing";
    }
    const latest = reviews.at(-1);
    return latest?.status === "done" && latest.conclusion === "pass" ? "review_passed" : "";
  }

  function pipelineReviewStatus(pipeline) {
    if (pipeline.status !== "blocked" || pipeline.gate?.status === "failed") return "";
    const states = (pipeline.steps || [])
      .filter((step) => !allowedStepFailed(step) && ["failed", "rejected", "canceled", "input_blocked"].includes(step.status))
      .map((step) => step.review_status);
    if (!states.length || states.some((state) => !state)) return "";
    return states.includes("reviewing") ? "reviewing" : "review_passed";
  }

  function withReviewStatuses(pipeline, tasks) {
    const steps = (pipeline.steps || []).map((step) => ({ ...step, review_status: stepReviewStatus(step, tasks) }));
    const view = { ...pipeline, steps, has_active_review: steps.some((step) => step.review_status === "reviewing") };
    return { ...view, review_status: pipelineReviewStatus(view) };
  }
  const EXAMPLE = {
    title: "仓库导览",
    steps: [
      { id: "start", title: "定位项目入口", queue: "low", prompt: "只读定位入口文件，返回路径和简短说明。" },
      { id: "tests", title: "识别测试入口", queue: "low", needs: ["start"], prompt: "只读核对测试入口，返回路径。" },
      { id: "docs", title: "核对运行说明", queue: "mid", needs: ["start"], prompt: "只读核对运行说明，返回路径。" },
      { id: "report", title: "汇总导览", queue: "mid", needs: ["tests", "docs"], prompt: "基于上游产物汇总入口和验证步骤。" },
    ],
  };

  function consoleApiPath(action, body, id, params) {
    const query = new URLSearchParams({ action });
    if (id) query.set("id", id);
    if (params && typeof params === "object") {
      for (const [key, value] of Object.entries(params)) {
        if (value != null && String(value)) query.set(key, String(value));
      }
    }
    // plan_submit may carry base64 attachments. The larger limit is selected by
    // the query; an unmarked POST is rejected at 1MB before the action is read.
    return !body || action === "plan_submit" ? "/api/tb-console?" + query : "/api/tb-console";
  }

  async function request(action, { body, id, params, signal } = {}) {
    const response = await fetch(consoleApiPath(action, body, id, params), {
      credentials: "same-origin", signal,
      ...body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action, ...body }) },
    });
    const result = await response.json().catch(() => null);
    if (!response.ok || !result?.ok) {
      throw new Error(result?.error?.message || "无法读取 TB 服务（HTTP " + response.status + "）");
    }
    return result.data;
  }

  function composerSubmits(event) {
    if (!event || event.key !== "Enter" || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey || event.repeat) return false;
    if (event.isComposing || event.keyCode === 229) return false;
    const native = event.nativeEvent;
    return !(native && (native.isComposing || native.keyCode === 229));
  }

  // Refresh requests are sequenced: only the newest ticket may publish data,
  // so a slow background response can never overwrite a newer manual result.
  // The mode changes feedback only; both modes preserve the current view and
  // draft state instead of swapping the content for a loading screen.
  const REFRESH_MODES = { manual: "manual", background: "background" };

  function normalizeRefreshMode(mode) {
    return mode === REFRESH_MODES.manual ? REFRESH_MODES.manual : REFRESH_MODES.background;
  }

  function nextRefreshTicket(previous, mode) {
    const last = Number.isFinite(previous) && previous > 0 ? Math.floor(previous) : 0;
    return { seq: last + 1, mode: normalizeRefreshMode(mode) };
  }

  function refreshTicketIsCurrent(latest, ticket) {
    return !!ticket && Number.isFinite(ticket.seq) && ticket.seq === latest;
  }

  // "fresh" may publish data, "stale" is ignored, and "failed" keeps the
  // previously rendered data available for retry.
  function refreshOutcome(latest, ticket, failed) {
    if (!refreshTicketIsCurrent(latest, ticket)) return "stale";
    return failed ? "failed" : "fresh";
  }

  function refreshFeedback(ticket, phase, detail) {
    if (!ticket || ticket.mode !== REFRESH_MODES.manual) return "";
    if (phase === "pending") return "正在刷新…";
    if (phase === "success") return detail ? "已刷新 · " + detail : "已刷新";
    if (phase === "failure") return "刷新失败 · 已保留现有内容";
    return "";
  }

  function refreshClock(value) {
    const date = value instanceof Date ? value : new Date(value);
    if (!Number.isFinite(date.getTime())) return "";
    const pad = (part) => String(part).padStart(2, "0");
    return pad(date.getHours()) + ":" + pad(date.getMinutes()) + ":" + pad(date.getSeconds());
  }

  // Scroll offsets are normalized once when a snapshot is taken, so a missing
  // or hand-edited value can never turn into NaN on restore.
  function refreshScrollOffset(element) {
    if (!element) return { top: 0, left: 0 };
    const top = Number(element.scrollTop);
    const left = Number(element.scrollLeft);
    return { top: Number.isFinite(top) ? top : 0, left: Number.isFinite(left) ? left : 0 };
  }

  // Accessible layers share one focus contract. The filter and tab math stay
  // pure; the hook below only wires them to the DOM. Non-modal panels never
  // activate the hook, so their background remains interactive.
  const MODAL_FOCUSABLE_SELECTOR = [
    "a[href]", "button", "input", "select", "textarea", "summary",
    "[tabindex]", "[contenteditable=true]",
  ].join(",");
  const MODAL_LAYERS = [];

  function modalAttribute(element, name) {
    return element && typeof element.getAttribute === "function" ? element.getAttribute(name) : null;
  }

  // Hidden, inert, disabled, aria-hidden and tabindex=-1 nodes are removed from
  // the tab cycle. The order is the browser's document order, not a sort.
  function modalFocusableFilter(elements) {
    const result = [];
    const source = elements && typeof elements.length === "number" ? elements : [];
    for (let index = 0; index < source.length; index += 1) {
      const element = source[index];
      if (!element || element.disabled === true || element.hidden === true) continue;
      if (modalAttribute(element, "aria-hidden") === "true" || modalAttribute(element, "aria-disabled") === "true") continue;
      if (modalAttribute(element, "inert") !== null) continue;
      const tabindex = modalAttribute(element, "tabindex");
      if (tabindex !== null && Number(tabindex) < 0) continue;
      const type = String(modalAttribute(element, "type") || element.type || "").toLowerCase();
      if (String(element.tagName || element.nodeName || "").toUpperCase() === "INPUT" && type === "hidden") continue;
      if (element.style && (element.style.display === "none" || element.style.visibility === "hidden")) continue;
      if (typeof element.closest === "function" && element.closest("[hidden], [aria-hidden=true], [inert]")) continue;
      if (typeof element.getClientRects === "function" && element.getClientRects().length === 0) continue;
      result.push(element);
    }
    return result;
  }

  function modalFocusableElements(root) {
    if (!root || typeof root.querySelectorAll !== "function") return [];
    try { return modalFocusableFilter(root.querySelectorAll(MODAL_FOCUSABLE_SELECTOR)); }
    catch { return []; }
  }

  // Tab moves forward and Shift+Tab moves backward. At either end the first or
  // last node is reused; a focus that escaped the layer is pulled back in.
  function modalTabTarget(elements, active, shift) {
    const focusable = Array.isArray(elements) ? elements.filter(Boolean) : [];
    if (!focusable.length) return { target: null, index: -1, wrap: true };
    const current = focusable.indexOf(active);
    if (current < 0) {
      const index = shift ? focusable.length - 1 : 0;
      return { target: focusable[index], index, wrap: true };
    }
    const next = current + (shift ? -1 : 1);
    if (next < 0) return { target: focusable[focusable.length - 1], index: focusable.length - 1, wrap: true };
    if (next >= focusable.length) return { target: focusable[0], index: 0, wrap: true };
    return { target: focusable[next], index: next, wrap: false };
  }

  function modalInitialFocus(root, preferred) {
    if (!root) return null;
    if (preferred && typeof preferred === "string" && typeof root.querySelector === "function") {
      let candidate = null;
      try { candidate = root.querySelector(preferred); } catch { candidate = null; }
      if (candidate && modalFocusableFilter([candidate]).length) return candidate;
    }
    return modalFocusableElements(root)[0] || root;
  }

  // Restore only to a still-connected node. Focus errors are swallowed so an
  // embedded host cannot break closing.
  function modalRestoreFocus(target) {
    if (!target || typeof target.focus !== "function" || target.isConnected === false) return false;
    try { target.focus({ preventScroll: true }); return true; }
    catch { return false; }
  }

  // Submission and other pending work keep Escape inert, matching the disabled
  // cancel buttons and guarded shade clicks.
  function modalEscapeAllowed(pending) {
    return pending !== true;
  }

  // Queue browsing keeps exactly one active row. Filtering, keyboard movement,
  // and the remembered view are pure so they can be checked without a DOM.
  const QUEUE_VIEW_KEY = "tb-console-queue-view-v1";
  const QUEUE_VIEW_VERSION = 1;
  const QUEUE_VIEW_PAGE = 18;
  const QUEUE_VIEW_MAX = 360;
  const QUEUE_QUERY_LIMIT = 200;
  const QUEUE_ANCHOR_LIMIT = 160;
  const QUEUE_STATUSES = ["all", "active", "reviewing", "needs_input", "input_blocked", "done", "failed", "canceled"];
  const QUEUE_TYPING_TAGS = new Set(["INPUT", "SELECT", "TEXTAREA"]);
  const QUEUE_ACTIVE_STATUSES = ["pending", "running", "reviewing", "needs_input"];

  function emptyQueueView() {
    return { status: "all", query: "", limit: QUEUE_VIEW_PAGE, anchor: "", scrollTop: 0 };
  }

  function normalizeQueueStatus(value) {
    return QUEUE_STATUSES.includes(value) ? value : "all";
  }

  // Accepts JSON text, an object, or nothing. Corrupt JSON and mistyped fields
  // fall back per field so an older session can never trap the queue in a bad
  // filter or an impossible page size.
  function normalizeQueueView(value) {
    const wasString = typeof value === "string";
    let parsed = value;
    if (wasString) {
      if (!parsed.trim()) return { view: emptyQueueView(), present: false, corrupt: false, unavailable: false };
      try { parsed = JSON.parse(parsed); }
      catch { return { view: emptyQueueView(), present: false, corrupt: true, unavailable: false }; }
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { view: emptyQueueView(), present: false, corrupt: wasString, unavailable: false };
    }
    const view = emptyQueueView();
    view.status = normalizeQueueStatus(parsed.status);
    view.query = typeof parsed.query === "string" ? parsed.query.slice(0, QUEUE_QUERY_LIMIT) : "";
    const limit = Number(parsed.limit);
    view.limit = Number.isFinite(limit) && limit > 0
      ? Math.min(QUEUE_VIEW_MAX, Math.max(QUEUE_VIEW_PAGE, Math.floor(limit)))
      : QUEUE_VIEW_PAGE;
    view.anchor = typeof parsed.anchor === "string" ? parsed.anchor.slice(0, QUEUE_ANCHOR_LIMIT) : "";
    const scrollTop = Number(parsed.scrollTop);
    view.scrollTop = Number.isFinite(scrollTop) && scrollTop > 0 ? Math.floor(scrollTop) : 0;
    return { view, present: true, corrupt: false, unavailable: false };
  }

  function queueViewStorage() {
    try { return typeof sessionStorage === "undefined" ? null : sessionStorage; }
    catch { return null; }
  }

  function loadQueueView(storage) {
    const target = storage === undefined ? queueViewStorage() : storage;
    if (!target || typeof target.getItem !== "function") {
      return { view: emptyQueueView(), present: false, corrupt: false, unavailable: true };
    }
    try { return normalizeQueueView(target.getItem(QUEUE_VIEW_KEY)); }
    catch { return { view: emptyQueueView(), present: false, corrupt: false, unavailable: true }; }
  }

  function saveQueueView(view, storage) {
    const target = storage === undefined ? queueViewStorage() : storage;
    if (!target || typeof target.setItem !== "function") return false;
    const normalized = normalizeQueueView(view).view;
    const payload = Object.assign({ version: QUEUE_VIEW_VERSION }, normalized);
    try { target.setItem(QUEUE_VIEW_KEY, JSON.stringify(payload)); return true; }
    catch { return false; }
  }

  // Rows keep their order under one status filter/search term. Filters never
  // mutate the fetched task array and never depend on DOM scrolling.
  function queueTaskMatches(task, status, query, statusOf) {
    if (!task || typeof task !== "object") return false;
    const current = typeof statusOf === "function" ? statusOf(task) : task.status;
    const wanted = normalizeQueueStatus(status);
    const active = QUEUE_ACTIVE_STATUSES.includes(current);
    if (wanted === "active" ? !active : wanted !== "all" && current !== wanted) return false;
    const needle = String(query || "").trim().toLowerCase();
    return !needle || (String(task.title || "") + " " + String(task.id || "")).toLowerCase().includes(needle);
  }

  function filterQueueTasks(all, status, query, statusOf) {
    const items = Array.isArray(all) ? all : [];
    return items.filter((task) => queueTaskMatches(task, status, query, statusOf))
      .sort((a, b) => String(b.updated_at || b.created_at || "").localeCompare(String(a.updated_at || a.created_at || ""))
        || String(b.id).localeCompare(String(a.id)));
  }

  // Movement stops at both ends instead of wrapping, and an empty candidate
  // list always reports -1 so no to-be-focused row is invented.
  function queueCandidateIndex(current, offset, total) {
    const count = Number.isFinite(total) && total > 0 ? Math.floor(total) : 0;
    if (!count) return -1;
    const step = Number.isFinite(offset) && offset !== 0 ? Math.floor(offset) : 0;
    const index = Number.isFinite(current) ? Math.floor(current) : -1;
    if (index < 0 || index >= count) return step < 0 ? count - 1 : 0;
    return Math.max(0, Math.min(count - 1, index + step));
  }

  // Returns the still-visible detail selection and the row that should receive
  // roving focus. A vanished selection closes; otherwise the first match wins.
  function reconcileQueueSelection(selected, anchor, ids) {
    const visible = Array.isArray(ids) ? ids.filter((id) => typeof id === "string" && id) : [];
    if (!visible.length) return { selected: "", anchor: "" };
    const selectedId = visible.includes(selected) ? selected : "";
    const anchorId = visible.includes(anchor) ? anchor : (selectedId || visible[0]);
    return { selected: selectedId, anchor: anchorId };
  }

  function queueTypingTarget(target) {
    if (!target || typeof target !== "object") return false;
    const tag = String(target.tagName || target.nodeName || "").toUpperCase();
    if (QUEUE_TYPING_TAGS.has(tag)) return true;
    return target.isContentEditable === true;
  }

  // Keys are interpreted only for a focused list row. Inputs, selects, text
  // areas, and modified shortcuts keep their native behavior.
  function queueKeyAction(event, current, total, detailOpen) {
    const key = event?.key;
    if (!key || event.altKey || event.ctrlKey || event.metaKey) return { action: "ignore", index: -1 };
    if (queueTypingTarget(event.target)) return { action: "ignore", index: -1 };
    const count = Number.isFinite(total) && total > 0 ? Math.floor(total) : 0;
    if (key === "Escape") {
      if (!detailOpen) return { action: "none", index: -1 };
      const index = Number.isFinite(current) && current >= 0 && current < count ? Math.floor(current) : -1;
      return { action: "close", index };
    }
    if (key === "Enter") {
      if (!count) return { action: "none", index: -1 };
      const index = Number.isFinite(current) && current >= 0 && current < count ? Math.floor(current) : 0;
      return { action: "open", index };
    }
    if (key !== "ArrowDown" && key !== "ArrowUp") return { action: "ignore", index: -1 };
    const index = queueCandidateIndex(current, key === "ArrowDown" ? 1 : -1, count);
    return index < 0 ? { action: "none", index: -1 } : { action: "move", index };
  }

  // Home drafts live in sessionStorage: one unsubmitted new-conversation draft
  // per browser session. Only text fields and attachment counts are stored;
  // attachment bytes stay in memory and are never serialized.
  const HOME_DRAFT_KEY = "tb-console-home-draft-v1";
  const HOME_DRAFT_VERSION = 1;
  const HOME_DRAFT_GOAL_LIMIT = 1200;
  const HOME_DRAFT_WORKSPACE_LIMIT = 4096;
  const HOME_DRAFT_EXTRA_LIMIT = 7;
  const HOME_DRAFT_MAX_ATTACHMENTS = 8;

  function blankHomeDraft() {
    return {
      goal: "", workspace: "", customWorkspace: false,
      extraWorkspaces: [], extraDraft: "", customExtra: false, showExtraInput: false,
      attachmentCount: 0, lostAttachments: 0,
    };
  }

  function draftText(value, limit) {
    return typeof value === "string" ? value.slice(0, limit) : "";
  }

  function draftCount(value, maximum) {
    const number = Number(value);
    if (!Number.isFinite(number) || number <= 0) return 0;
    return Math.min(maximum, Math.floor(number));
  }

  // Accepts a JSON string, an object, or nothing. Corrupt JSON and non-object
  // roots report `corrupt`; missing or mistyped fields fall back per field so an
  // older or hand-edited payload can never break the composer.
  function normalizeHomeDraft(value, baselineWorkspace = "") {
    const wasString = typeof value === "string";
    let parsed = value;
    if (wasString) {
      if (!parsed.trim()) return { draft: blankHomeDraft(), present: false, corrupt: false, unavailable: false };
      try { parsed = JSON.parse(parsed); }
      catch { return { draft: blankHomeDraft(), present: false, corrupt: true, unavailable: false }; }
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { draft: blankHomeDraft(), present: false, corrupt: wasString, unavailable: false };
    }
    const draft = blankHomeDraft();
    draft.goal = draftText(parsed.goal, HOME_DRAFT_GOAL_LIMIT);
    draft.workspace = draftText(parsed.workspace, HOME_DRAFT_WORKSPACE_LIMIT);
    draft.customWorkspace = parsed.customWorkspace === true;
    if (Array.isArray(parsed.extraWorkspaces)) {
      for (const item of parsed.extraWorkspaces) {
        const clean = typeof item === "string" ? item.trim() : "";
        if (!clean || clean === draft.workspace.trim() || draft.extraWorkspaces.includes(clean)) continue;
        draft.extraWorkspaces.push(clean);
        if (draft.extraWorkspaces.length >= HOME_DRAFT_EXTRA_LIMIT) break;
      }
    }
    draft.extraDraft = draftText(parsed.extraDraft, HOME_DRAFT_WORKSPACE_LIMIT);
    draft.customExtra = parsed.customExtra === true;
    draft.showExtraInput = parsed.showExtraInput === true;
    draft.attachmentCount = draftCount(parsed.attachmentCount, HOME_DRAFT_MAX_ATTACHMENTS);
    draft.lostAttachments = draftCount(parsed.lostAttachments, HOME_DRAFT_MAX_ATTACHMENTS);
    return { draft, present: homeDraftHasContent(draft, baselineWorkspace), corrupt: false, unavailable: false };
  }

  function homeDraftPayload(state, attachmentCount = 0, lostAttachments = 0) {
    const source = state && typeof state === "object" ? state : {};
    const draft = normalizeHomeDraft({
      goal: source.goal,
      workspace: source.workspace,
      customWorkspace: source.customWorkspace === true,
      extraWorkspaces: source.extraWorkspaces,
      extraDraft: source.extraDraft,
      customExtra: source.customExtra === true,
      showExtraInput: source.showExtraInput === true,
      attachmentCount,
      lostAttachments,
    }).draft;
    return { version: HOME_DRAFT_VERSION, ...draft };
  }

  function homeDraftHasContent(draft, baselineWorkspace = "") {
    if (!draft || typeof draft !== "object") return false;
    if (typeof draft.goal === "string" && draft.goal.trim()) return true;
    // A workspace equal to the remembered default is already prefilled by the
    // blank composer, so it must not turn an untouched form into a draft.
    const workspace = typeof draft.workspace === "string" ? draft.workspace.trim() : "";
    const baseline = typeof baselineWorkspace === "string" ? baselineWorkspace.trim() : "";
    if (workspace && workspace !== baseline) return true;
    if (typeof draft.extraDraft === "string" && draft.extraDraft.trim()) return true;
    if (Array.isArray(draft.extraWorkspaces)
      && draft.extraWorkspaces.some((item) => typeof item === "string" && item.trim())) return true;
    return Number(draft.attachmentCount) > 0 || Number(draft.lostAttachments) > 0;
  }

  function readHomeDraft(storage, baselineWorkspace = "") {
    let raw;
    try {
      if (!storage || typeof storage.getItem !== "function") {
        return { draft: blankHomeDraft(), present: false, corrupt: false, unavailable: true };
      }
      raw = storage.getItem(HOME_DRAFT_KEY);
    } catch {
      return { draft: blankHomeDraft(), present: false, corrupt: false, unavailable: true };
    }
    return normalizeHomeDraft(raw, baselineWorkspace);
  }

  function writeHomeDraft(storage, state, attachmentCount = 0, lostAttachments = 0, baselineWorkspace = "") {
    const payload = homeDraftPayload(state, attachmentCount, lostAttachments);
    if (!homeDraftHasContent(payload, baselineWorkspace)) {
      clearHomeDraft(storage);
      return true;
    }
    try {
      if (!storage || typeof storage.setItem !== "function") return false;
      storage.setItem(HOME_DRAFT_KEY, JSON.stringify(payload));
      return true;
    } catch {
      return false;
    }
  }

  function clearHomeDraft(storage) {
    try {
      if (storage && typeof storage.removeItem === "function") storage.removeItem(HOME_DRAFT_KEY);
      return true;
    } catch {
      return false;
    }
  }

  function homeDraftStorage() {
    try { return typeof sessionStorage === "undefined" ? null : sessionStorage; }
    catch { return null; }
  }

  function encodeFile(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve({ name: file.name, data: String(reader.result).split(",", 2)[1] });
      reader.onerror = () => reject(new Error("无法读取附件 " + file.name));
      reader.onabort = reader.onerror;
      reader.readAsDataURL(file);
    });
  }

  function allowedStepFailed(step) {
    return step?.allow_failure === true && ["failed", "rejected", "canceled"].includes(step.status);
  }

  function pipelineStats(pipeline) {
    const steps = pipeline.steps || [];
    const done = steps.filter((step) => step.status === "done").length;
    const allowedFailures = steps.filter(allowedStepFailed).length;
    const finished = done + allowedFailures;
    return { done, allowedFailures, finished, total: steps.length, percent: steps.length ? Math.round(finished * 100 / steps.length) : 0 };
  }

  function stepScope(step) {
    const scope = step?.scope;
    if (Array.isArray(scope)) return scope.map(stringValue).filter(Boolean).join("、");
    return scope ? stringValue(scope) : "";
  }

  function scopeOutside(step) {
    const outside = step?.scope_outside;
    return Array.isArray(outside) ? outside.map(stringValue).filter(Boolean) : [];
  }

  // Gate output is already capped server-side; the console only needs the
  // verdict's last meaningful line, and must not grow the header with logs.
  function lastOutputLine(output, limit = 200) {
    const lines = String(output || "").split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    const line = lines.length ? lines[lines.length - 1] : "";
    return line.length > limit ? line.slice(0, limit - 1) + "…" : line;
  }

  function workerForm(worker = {}) {
    return {
      provider: "dsh", dsh_provider: worker.dsh_provider || "", model: worker.model || "",
      dsh_home: worker.dsh_home || "", dsh_profile: worker.dsh_profile || "",
      dsh_timeout_seconds: worker.dsh_timeout_seconds ?? 0,
      use_proxy: worker.use_proxy === true, proxy_url: stringValue(worker.proxy_url),
    };
  }
  function allWorkerForms(workers) {
    const source = workers && typeof workers === "object" ? workers : {};
    return Object.fromEntries(TIERS.map((queue) => [queue, workerForm(source[queue])]));
  }

  function claudeForm(tier, settings = {}) {
    return {
      model: stringValue(settings.model).trim() || CLAUDE_MODELS[tier],
      reasoning_effort: stringValue(settings.reasoning_effort).trim(),
      claude_command: stringValue(settings.claude_command).trim(),
      use_proxy: settings.use_proxy === true, proxy_url: stringValue(settings.proxy_url).trim(),
    };
  }
  function allClaudeForms(claude) {
    const source = claude && typeof claude === "object" ? claude : {};
    return Object.fromEntries(TIERS.map((tier) => [tier, claudeForm(tier, source[tier] || {})]));
  }

  function stepId(step, index) {
    return stringValue(step.id || step.step_id || step.name || "STEP-" + (index + 1));
  }

  function stepDependencies(step) {
    var value = step.depends_on;
    if (value === undefined) value = step.dependencies;
    if (value === undefined) value = step.needs;
    if (Array.isArray(value)) return value.map(stringValue).filter(Boolean);
    return value ? [stringValue(value)] : [];
  }

  function changeCount(changes, key) {
    const count = changes?.counts?.[key];
    if (Number.isFinite(count)) return Math.max(0, count);
    const list = changes?.[key];
    return Array.isArray(list) ? list.length : 0;
  }

  function stepChanges(step) {
    const changes = step?.changes;
    if (!changes || typeof changes !== "object") return null;
    const added = changeCount(changes, "added");
    const modified = changeCount(changes, "modified");
    const deleted = changeCount(changes, "deleted");
    return { added, modified, deleted, total: added + modified + deleted };
  }

  function changeLines(changes, key, label) {
    const count = changeCount(changes, key);
    if (!count) return "";
    const paths = (Array.isArray(changes[key]) ? changes[key] : [])
      .map(stringValue).filter(Boolean).slice(0, CHANGE_PREVIEW);
    const lines = [label + " " + count];
    paths.forEach((path) => lines.push("  " + path));
    const hidden = count - paths.length;
    if (hidden > 0) lines.push("  … 还有 " + hidden + " 个");
    return lines.join("\n");
  }

  function workspaceChangeText(step) {
    const changes = step?.changes;
    if (!changes || typeof changes !== "object") return null;
    const summary = stepChanges(step);
    if (!summary || !summary.total) return "工作区无变化";
    return [
      changeLines(changes, "added", "新增"),
      changeLines(changes, "modified", "修改"),
      changeLines(changes, "deleted", "删除"),
    ].filter(Boolean).join("\n\n");
  }

  function buildDag(steps) {
    var nodes = steps.map(function (step, index) {
      return { step: step, index: index, id: stepId(step, index), dependencies: stepDependencies(step), level: 0 };
    });
    var byId = Object.create(null);
    nodes.forEach(function (node) {
      if (!byId[node.id]) byId[node.id] = node;
    });
    var memo = Object.create(null);
    var visiting = Object.create(null);
    var cyclic = false;

    function visit(node) {
      if (memo[node.id] !== undefined) return memo[node.id];
      if (visiting[node.id]) {
        cyclic = true;
        return 0;
      }
      visiting[node.id] = true;
      var level = 0;
      node.dependencies.forEach(function (dependency) {
        var parent = byId[dependency];
        if (parent) level = Math.max(level, visit(parent) + 1);
      });
      visiting[node.id] = false;
      memo[node.id] = level;
      return level;
    }

    nodes.forEach(function (node) { node.level = visit(node); });
    var levels = [];
    nodes.forEach(function (node) {
      if (!levels[node.level]) levels[node.level] = [];
      levels[node.level].push(node);
    });
    return { levels: levels.filter(Boolean), byId: byId, cyclic: cyclic };
  }

  // Pixels are shared by the SVG and the HTML buttons, so the graph remains
  // aligned during scroll and status refreshes without DOM measurement.
  function layoutDag(dag) {
    // Nodes also carry a right-aligned duration, so they are slightly wider
    // than the title/status pair needs on its own.
    var w = 204, h = 76, stride = 258, row = 104, top = 28, pad = 24;
    var count = Math.max(1, ...dag.levels.map(function (nodes) { return nodes.length; }));
    var body = count * row - (row - h), edges = [], nodes = [], lanes = [];
    var skipCount = 0;
    dag.levels.forEach(function (items, column) {
      var x = pad + column * stride;
      lanes.push({ x: x, count: items.length });
      items.forEach(function (node, index) {
        node.x = x;
        node.y = top + (count - items.length) * row / 2 + index * row;
        nodes.push(node);
      });
    });
    if (!dag.cyclic) nodes.forEach(function (target) {
      Array.from(new Set(target.dependencies)).forEach(function (id) {
        var source = dag.byId[id];
        if (!source) return;
        var x1 = source.x + w, y1 = source.y + h / 2;
        var x2 = target.x, y2 = target.y + h / 2;
        var path;
        if (target.level - source.level === 1) {
          var m = (x1 + x2) / 2;
          path = `M${x1},${y1} C${m},${y1} ${m},${y2} ${x2 - 2},${y2}`;
        } else {
          var gutter = top + body + 20 + skipCount++ * 9;
          path = `M${x1},${y1} H${x1 + 28} V${gutter} H${x2 - 28} V${y2} H${x2 - 2}`;
        }
        edges.push({ source: source, target: target, path: path, arrow: `M${x2 - 10},${y2 - 4.5} L${x2 - 1},${y2} L${x2 - 10},${y2 + 4.5} Z` });
      });
    });
    return { width: 2 * pad + Math.max(0, lanes.length - 1) * stride + w,
      height: top + body + pad + skipCount * 9 + (skipCount ? 10 : 0),
      nodeWidth: w, nodeHeight: h, nodes: nodes, lanes: lanes, edges: edges, cyclic: dag.cyclic };
  }

  // Canvas navigation is derived from layoutDag geometry, so arrow-key moves,
  // visibility checks and zoom centering are deterministic without a DOM.
  const GRAPH_TYPING_TAGS = new Set(["INPUT", "SELECT", "TEXTAREA"]);
  const GRAPH_ZOOM_MIN = .4;
  const GRAPH_ZOOM_MAX = 2.4;
  const GRAPH_REVEAL_MARGIN = 16;
  const GRAPH_DRAG_THRESHOLD = 4;
  const GRAPH_DRAG_BLOCKERS = "button, input, select, textarea, a, label, [contenteditable=true]";

  function graphTypingTarget(target) {
    if (!target || typeof target !== "object") return false;
    const tag = String(target.tagName || target.nodeName || "").toUpperCase();
    if (GRAPH_TYPING_TAGS.has(tag)) return true;
    return target.isContentEditable === true;
  }

  function graphNodes(graph) {
    return Array.isArray(graph?.nodes) ? graph.nodes.filter((node) => node && typeof node.id === "string" && node.id) : [];
  }

  function graphNodeEntryId(graph, preferred) {
    const nodes = graphNodes(graph);
    if (!nodes.length) return "";
    return nodes.some((node) => node.id === preferred) ? preferred : nodes[0].id;
  }

  function graphNodeCenter(node, graph) {
    const width = Number(graph?.nodeWidth);
    const height = Number(graph?.nodeHeight);
    return {
      x: Number(node?.x || 0) + (Number.isFinite(width) ? width : 204) / 2,
      y: Number(node?.y || 0) + (Number.isFinite(height) ? height : 76) / 2,
    };
  }

  // Horizontal moves land in the nearest lane; vertical moves stay in the same
  // lane when possible and otherwise take the nearest node in that direction.
  // A missing or empty graph never invents a selection.
  function graphDirectionalNeighbor(graph, currentId, key) {
    const nodes = graphNodes(graph);
    if (!nodes.length) return "";
    const current = nodes.find((node) => node.id === currentId);
    if (!current) return graphNodeEntryId(graph, currentId);
    const from = graphNodeCenter(current, graph);
    const horizontal = key === "ArrowLeft" || key === "ArrowRight";
    const vertical = key === "ArrowUp" || key === "ArrowDown";
    if (!horizontal && !vertical) return current.id;
    const sign = key === "ArrowRight" || key === "ArrowDown" ? 1 : -1;
    let best = current;
    let bestScore = Infinity;
    nodes.forEach((node) => {
      if (node.id === current.id) return;
      const to = graphNodeCenter(node, graph);
      const dx = to.x - from.x;
      const dy = to.y - from.y;
      if (horizontal) {
        if (sign > 0 ? dx <= 0 : dx >= 0) return;
        const score = Math.abs(dx) * 1000000 + Math.abs(dy);
        if (score < bestScore) { best = node; bestScore = score; }
        return;
      }
      if (sign > 0 ? dy <= 0 : dy >= 0) return;
      const sameLane = Math.abs(dx) < 1;
      const score = (sameLane ? 0 : 1000000) + Math.abs(dy) * 1000 + Math.abs(dx);
      if (score < bestScore) { best = node; bestScore = score; }
    });
    return best.id;
  }

  function graphKeyAction(event, graph, currentId, detailOpen) {
    const key = event?.key;
    if (!key || event.altKey || event.ctrlKey || event.metaKey) return { action: "ignore", id: "" };
    if (graphTypingTarget(event.target)) return { action: "ignore", id: "" };
    if (key === "Escape") {
      if (!detailOpen) return { action: "none", id: "" };
      return { action: "close", id: graphNodeEntryId(graph, currentId) };
    }
    if (key === "Enter") {
      const id = graphNodeEntryId(graph, currentId);
      return id ? { action: "open", id } : { action: "none", id: "" };
    }
    if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(key)) {
      return { action: "ignore", id: "" };
    }
    const id = graphDirectionalNeighbor(graph, currentId, key);
    return id ? { action: "move", id } : { action: "none", id: "" };
  }

  function graphNumber(value, fallback) {
    const number = Number(value);
    return Number.isFinite(number) ? number : fallback;
  }

  // Returns viewport scroll offsets that keep the node plus a margin visible.
  // Already-visible nodes keep the current pan untouched.
  function graphRevealScroll(input) {
    const source = input && typeof input === "object" ? input : {};
    const scrollLeft = Math.max(0, graphNumber(source.scrollLeft, 0));
    const scrollTop = Math.max(0, graphNumber(source.scrollTop, 0));
    const clientWidth = Math.max(0, graphNumber(source.clientWidth, 0));
    const clientHeight = Math.max(0, graphNumber(source.clientHeight, 0));
    const margin = Math.max(0, graphNumber(source.margin, GRAPH_REVEAL_MARGIN));
    const rightInset = Math.min(clientWidth, Math.max(0, graphNumber(source.rightInset, 0)));
    const visibleWidth = Math.max(0, clientWidth - rightInset);
    const leftEdge = graphNumber(source.left, scrollLeft);
    const topEdge = graphNumber(source.top, scrollTop);
    const rightEdge = graphNumber(source.right, leftEdge);
    const bottomEdge = graphNumber(source.bottom, topEdge);
    let left = scrollLeft;
    let top = scrollTop;
    if (clientWidth > 0) {
      if (leftEdge < scrollLeft + margin) left = leftEdge - margin;
      else if (visibleWidth > 0 && rightEdge > scrollLeft + visibleWidth - margin) left = rightEdge - visibleWidth + margin;
    }
    if (clientHeight > 0) {
      if (topEdge < scrollTop + margin) top = topEdge - margin;
      else if (bottomEdge > scrollTop + clientHeight - margin) top = bottomEdge - clientHeight + margin;
    }
    left = Math.max(0, left);
    top = Math.max(0, top);
    return { left, top, changed: left !== scrollLeft || top !== scrollTop };
  }

  // Zooming keeps the graph point under the viewport centre fixed, which
  // makes the zoom buttons feel anchored to the pointer's visual context.
  function graphZoomScroll(input) {
    const source = input && typeof input === "object" ? input : {};
    const scrollLeft = Math.max(0, graphNumber(source.scrollLeft, 0));
    const scrollTop = Math.max(0, graphNumber(source.scrollTop, 0));
    const clientWidth = Math.max(0, graphNumber(source.clientWidth, 0));
    const clientHeight = Math.max(0, graphNumber(source.clientHeight, 0));
    const oldZoom = Math.max(.01, graphNumber(source.oldZoom, 1));
    const newZoom = Math.max(.01, graphNumber(source.newZoom, oldZoom));
    const scale = newZoom / oldZoom;
    const left = Math.max(0, (scrollLeft + clientWidth / 2) * scale - clientWidth / 2);
    const top = Math.max(0, (scrollTop + clientHeight / 2) * scale - clientHeight / 2);
    return { left, top };
  }

  function graphCanStartDrag(event) {
    if (!event || event.button !== 0 || event.pointerType !== "mouse" || event.defaultPrevented) return false;
    const target = event.target;
    if (!target || typeof target.closest !== "function") return false;
    return !target.closest(GRAPH_DRAG_BLOCKERS);
  }

  function graphDragExceeded(dx, dy, threshold = GRAPH_DRAG_THRESHOLD) {
    const distance = Math.max(0, graphNumber(threshold, GRAPH_DRAG_THRESHOLD));
    return Math.hypot(graphNumber(dx, 0), graphNumber(dy, 0)) >= distance;
  }


  const ATTENTION_STATES = { blocked: true, waiting_input: true, failed: true, rejected: true };
  const STATE_TONES = {
    done: "good", running: "active", reviewing: "active", planning: "active", dispatching: "active",
    queued: "waiting", pending: "waiting", waiting: "waiting",
  };
  const CONVO_REASON_LIMIT = 80;

  // A plan without progress is still listed while an older backend is running.
  // Deriving everything from `plan` keeps the history list immune to ordering.
  function conversationState(plan) {
    const progress = plan && typeof plan.progress === "object" && plan.progress ? plan.progress : null;
    const rawState = (progress && progress.state) || (plan && plan.status) || (plan && plan.task_status) || "";
    const state = String(rawState);
    const numberOr = (value) => Number.isFinite(Number(value)) ? Math.max(0, Number(value)) : 0;
    const done = progress ? numberOr(progress.done) : 0;
    const total = progress ? numberOr(progress.total) : 0;
    const attention = progress && Array.isArray(progress.attention) ? progress.attention : [];
    const needsAttention = ATTENTION_STATES[state] === true;
    let reason = "";
    if (needsAttention) {
      const first = attention.find((item) => item && typeof item === "object");
      if (first) {
        const title = String(first.title || first.id || "").trim();
        const error = String(first.error ?? "").trim();
        const text = [title, error].filter(Boolean).join("：");
        reason = text.length > CONVO_REASON_LIMIT
          ? text.slice(0, CONVO_REASON_LIMIT - 1) + "…" : text;
      }
    }
    return {
      state,
      label: LABELS[state] || state || "未知",
      tone: needsAttention ? "danger" : STATE_TONES[state] || "muted",
      reason,
      done,
      total,
      needsAttention,
    };
  }

  // Inline actions are offered only when the backend already marked the plan
  // retryable or named a rejected step worth a second look.
  function conversationActionState(plan) {
    const progress = plan && typeof plan.progress === "object" && plan.progress ? plan.progress : null;
    const pipelineId = String(plan && plan.pipeline_id || "").trim();
    const reviewStep = progress && progress.review_step ? String(progress.review_step) : "";
    return {
      pipeline_id: pipelineId,
      review_step: reviewStep,
      retryable: Boolean(progress && progress.retryable === true && pipelineId),
      reviewable: Boolean(reviewStep && pipelineId),
    };
  }

  function applyPlugin(ctx, React) {
    const { createElement: h, useCallback, useEffect, useMemo, useRef, useState } = React;
    let style = document.getElementById("tb-console-client-styles");
    if (!style) {
      style = document.createElement("style");
      style.id = "tb-console-client-styles";
      document.head.append(style);
    }
    if (style.textContent !== STYLES) style.textContent = STYLES;

    // Modal layers trap Tab while active, close on Escape only when pending
    // work permits it, and hand focus back to the trigger on exit. The same
    // hook is used by both dialogs and the step drawer so their behavior stays
    // identical. A non-modal detail panel passes active=false.
    function useModalFocus(containerRef, active, options = {}) {
      const optionsRef = useRef(options);
      if (active) optionsRef.current = options;
      useEffect(() => {
        if (!active) return undefined;
        const layer = { container: containerRef.current, previous: null };
        if (typeof document !== "undefined") {
          const activeElement = document.activeElement;
          layer.previous = activeElement && activeElement !== document.body && activeElement !== document.documentElement
            ? activeElement : null;
        }
        MODAL_LAYERS.push(layer);
        let frame = 0;
        const focusInitial = () => {
          modalRestoreFocus(modalInitialFocus(containerRef.current, optionsRef.current.initialFocus));
        };
        if (typeof window.requestAnimationFrame === "function") frame = window.requestAnimationFrame(focusInitial);
        else frame = window.setTimeout(focusInitial, 0);
        const handleKey = (event) => {
          if (!event || event.defaultPrevented || event.isComposing) return;
          if (MODAL_LAYERS[MODAL_LAYERS.length - 1] !== layer) return;
          const settings = optionsRef.current;
          if (event.key === "Tab") {
            const focusable = modalFocusableElements(containerRef.current);
            const current = document.activeElement;
            const next = modalTabTarget(focusable, current, Boolean(event.shiftKey));
            if (!next.target || !next.wrap) return;
            event.preventDefault();
            modalRestoreFocus(next.target);
            return;
          }
          if (event.key !== "Escape" || settings.handleEscape === false) return;
          event.preventDefault();
          if (!modalEscapeAllowed(settings.pending)) return;
          if (typeof settings.onClose === "function") settings.onClose();
        };
        document.addEventListener("keydown", handleKey, true);
        return () => {
          const index = MODAL_LAYERS.indexOf(layer);
          if (index >= 0) MODAL_LAYERS.splice(index, 1);
          document.removeEventListener("keydown", handleKey, true);
          if (frame) {
            if (typeof window.cancelAnimationFrame === "function") window.cancelAnimationFrame(frame);
            else window.clearTimeout(frame);
          }
          // Do not steal focus from a new page or another modal. Only restore
          // when focus is still inside this layer or has already fallen away.
          const current = document.activeElement;
          const lost = !current || current === document.body || current === document.documentElement
            || (layer.container && layer.container.contains(current));
          if (!lost) return;
          const explicit = typeof optionsRef.current.returnFocus === "function"
            ? optionsRef.current.returnFocus() : optionsRef.current.returnFocus;
          modalRestoreFocus(explicit || layer.previous);
        };
      }, [active]);
    }

    // The 940px breakpoint is the same one that pins the task detail to the
    // bottom of the console in CSS. Measure the console container rather than
    // the viewport so an embedded narrow panel also becomes modal.
    const NARROW_LAYER_QUERY = "(max-width: 940px)";
    const NARROW_LAYER_WIDTH = 940;
    function useNarrowPanel(ref) {
      const [narrow, setNarrow] = useState(() => {
        try {
          return typeof window !== "undefined" && typeof window.matchMedia === "function"
            ? window.matchMedia(NARROW_LAYER_QUERY).matches : false;
        } catch { return false; }
      });
      useEffect(() => {
        const panel = ref.current;
        const root = panel && typeof panel.closest === "function" ? panel.closest(".tbc") : null;
        let observer = null;
        const measure = () => {
          const width = root && Number.isFinite(root.clientWidth) && root.clientWidth > 0
            ? root.clientWidth
            : (typeof window !== "undefined" ? window.innerWidth : 0);
          setNarrow(width > 0 && width <= NARROW_LAYER_WIDTH);
        };
        measure();
        if (root && typeof ResizeObserver === "function") {
          observer = new ResizeObserver(measure);
          observer.observe(root);
        } else if (typeof window !== "undefined") {
          window.addEventListener("resize", measure);
        }
        return () => {
          if (observer) observer.disconnect();
          if (typeof window !== "undefined") window.removeEventListener("resize", measure);
        };
      }, [ref]);
      return narrow;
    }

    function Button({ children, primary, className = "", ...props }) {
      return h("button", { type: "button", ...props, className: "tbc-button " + (primary ? "tbc-primary " : "") + className }, children);
    }
    function Status({ state, label }) {
      return h("span", { className: "tbc-status", "data-state": state }, label || LABELS[state] || state || "未知");
    }
    function PipelineStatus({ pipeline, fallback }) {
      const review = pipeline?.review_status;
      const state = review || pipeline?.status || fallback;
      const hasAllowedFailures = (pipeline?.steps || []).some(allowedStepFailed);
      return h(Status, {
        state,
        label: review === "review_passed" ? "复核通过 · 放行失败"
          : state === "done" && hasAllowedFailures ? "已结束 · 有失败" : undefined,
      });
    }
    function StepStatus({ step }) {
      const state = step.review_status || step.status;
      return h(Status, { state, label: allowedStepFailed(step) && !step.review_status
        ? (LABELS[state] || state) + " · 不阻塞" : undefined });
    }
    function Notice({ children, error }) {
      return children ? h("div", { className: "tbc-notice", role: error ? "alert" : "status", "data-error": !!error }, children) : null;
    }
    function Field({ label, children, wide }) {
      return h("label", { className: "tbc-field" + (wide ? " tbc-wide" : "") }, h("span", null, label), children);
    }
    function PageHeading({ title, children }) {
      return h("div", { className: "tbc-pagehead" }, h("h1", null, title), children);
    }
    function Empty({ children }) {
      return h("p", { className: "tbc-empty" }, children);
    }
    function Progress({ pipeline }) {
      const { done, allowedFailures, finished, total, percent } = pipelineStats(pipeline);
      return h("span", { className: "tbc-progress", "data-state": pipeline.status || "" }, h("progress", {
        max: total || 1, value: finished, "aria-label": "整体进度", title: percent + "%",
      }), h("span", null, done + " / " + total, allowedFailures ? " · " + allowedFailures + " 项失败不阻塞" : ""));
    }
    function GateLine({ pipeline }) {
      if (!pipeline?.accept) return null;
      const gate = pipeline.gate;
      const passed = gate?.status === "passed";
      const failed = gate?.status === "failed";
      const detail = failed ? lastOutputLine(gate.output) : "";
      return h("div", {
        className: "tbc-gate",
        "data-state": passed ? "passed" : failed ? "failed" : "pending",
      },
      h("strong", null, "收尾验收"),
      h("span", null, passed ? "通过" : failed ? "失败" : "等待执行"),
      detail && h("small", { title: gate.output || detail }, detail));
    }
    function IsolationLine({ pipeline }) {
      const mode = pipeline?.isolation === "worktree" ? "worktree" : "shared";
      const merge = pipeline && pipeline.merge && typeof pipeline.merge === "object" ? pipeline.merge : null;
      const merged = Array.isArray(merge?.merged) ? merge.merged.length : 0;
      const leftover = Array.isArray(merge?.leftover)
        ? merge.leftover.map(stringValue).filter(Boolean) : [];
      const mergedAt = merge?.merged_at ? formatExact(merge.merged_at) : "";
      const summary = mode === "worktree"
        ? (merge ? "已合并步骤数 " + merged + (mergedAt ? " · 合并时间 " + mergedAt : "") : "等待收尾合并")
        : "scope 仅提示 · 不涉及合并";
      return h(React.Fragment, null,
        h("div", { className: "tbc-isolation", "data-mode": mode },
          h("strong", null, "隔离模式"),
          h("span", null, mode === "worktree" ? "worktree（隔离工作区）" : "shared（共享工作区）"),
          h("small", null, summary)),
        leftover.length > 0 && h("div", { className: "tbc-mergewarning", role: "alert" },
          h("strong", null, "有提交未并入主工作区"),
          h("p", null, "收尾合并未完成，残留 " + leftover.length + " 个 worktree；流水线不能判定为完成。"),
          h("ul", { "aria-label": "未并入主工作区的 worktree" },
            leftover.map((path) => h("li", { key: path }, path)))));
    }
    function Data({ label, value }) {
      if (value == null || value === "") return null;
      return h("div", { className: "tbc-data" }, h("span", null, label),
        h("pre", null, typeof value === "string" ? value : JSON.stringify(value, null, 2)));
    }
    function humanSize(value) {
      const size = Number(value);
      if (!Number.isFinite(size) || size <= 0) return "0 B";
      if (size < 1024) return size + " B";
      if (size < 1024 * 1024) return (size / 1024).toFixed(1) + " KB";
      return (size / (1024 * 1024)).toFixed(1) + " MB";
    }
    function previewText(data) {
      const content = typeof data?.content === "string" ? data.content : "";
      const trimmed = content.trim();
      if (!trimmed || !(trimmed.startsWith("{") || trimmed.startsWith("["))) return content;
      try {
        return JSON.stringify(JSON.parse(content), null, 2);
      } catch {
        // A truncated JSON body cannot parse; show it exactly as stored.
        return content;
      }
    }
    function FileLink({ path, onClick }) {
      return h("button", { type: "button", className: "tbc-filelink", title: "查看内容：" + path,
        onClick }, path);
    }
    function FilePreview({ taskId, path: filePath, hostArtifact = false, close }) {
      const panel = useRef(null);
      const [data, setData] = useState(null);
      const [error, setError] = useState("");
      const [loading, setLoading] = useState(true);
      useModalFocus(panel, true, { onClose: close });
      useEffect(() => {
        const controller = new AbortController();
        setData(null);
        setError("");
        setLoading(true);
        const params = hostArtifact
          ? { path: filePath, host_artifact: true }
          : { path: filePath };
        request("file", { id: taskId, params, signal: controller.signal })
          .then((next) => {
            if (controller.signal.aborted) return;
            setData(next);
            setError("");
          }, (failure) => {
            if (!controller.signal.aborted) setError(failure.message);
          })
          .finally(() => {
            if (!controller.signal.aborted) setLoading(false);
          });
        return () => controller.abort();
      }, [taskId, filePath, hostArtifact]);
      const content = previewText(data);
      const lines = content ? content.split("\n").length : 0;
      const previewError = error && error.includes("未知 action: file")
        ? error + " 请重启或重载 DSH 中的 TB 控制台插件，再刷新本页。" : error;
      return h("div", { className: "tbc-shade", onClick: (event) => {
        if (event.target === event.currentTarget) close();
      } },
        h("div", { className: "tbc-dialog tbc-panel tbc-filepreview", ref: panel, tabIndex: -1,
          role: "dialog", "aria-modal": true, "aria-labelledby": "tbc-filepreview-title" },
          h("div", { className: "tbc-filepreviewhead" },
            h("div", null, h("small", null, "产物内容"),
              h("strong", { id: "tbc-filepreview-title", title: filePath }, filePath)),
            h(Button, { onClick: close, "aria-label": "关闭产物内容" }, "×")),
          h("div", { className: "tbc-filepreviewmeta" },
            h("small", null, data ? humanSize(data.size) : loading ? "读取中…" : ""),
            content && h("small", null, lines + " 行"),
            data?.truncated && h("small", null, "仅显示前 256 KB")),
          h(Notice, { error: true }, previewError),
          loading && !data
            ? h("p", { className: "tbc-taskempty" }, "正在读取文件…")
            : data?.binary
              ? h("p", { className: "tbc-taskempty" }, "二进制文件，无法以文本预览。")
              : data ? h("pre", { className: "tbc-filepreviewbody" }, content || "（空文件）") : null));
    }
    function ChangeBadge({ step }) {
      const changes = stepChanges(step);
      if (!changes || !changes.total) return null;
      return h("small", {
        className: "tbc-node-delta",
        title: "工作区变化：新增 " + changes.added + "，修改 " + changes.modified + "，删除 " + changes.deleted,
      },
        h("span", { className: "tbc-delta-add" }, "+" + changes.added),
        h("span", { className: "tbc-delta-mod" }, "~" + changes.modified),
        h("span", { className: "tbc-delta-del" }, "-" + changes.deleted));
    }
    function useAction(after) {
      const [pending, setPending] = useState(false);
      const [error, setError] = useState("");
      const locked = useRef(false);
      async function run(action, body, onSuccess) {
        if (locked.current) return;
        locked.current = true;
        setPending(true);
        setError("");
        try {
          const data = await action(body);
          onSuccess?.(data);
          after?.();
        } catch (failure) {
          setError(failure.message);
        } finally {
          locked.current = false;
          setPending(false);
        }
      }
      return { run, pending, error, clearError: () => setError("") };
    }

    function Attachment({ item, remove, disabled }) {
      const file = item.file;
      const [preview, setPreview] = useState("");
      useEffect(() => {
        if (!/^image\/(?:jpeg|png|webp|gif|avif)$/.test(file.type)) return;
        const url = URL.createObjectURL(file);
        setPreview(url);
        return () => URL.revokeObjectURL(url);
      }, [file]);
      return h("li", { className: "tbc-attachment" },
        preview && h("img", { src: preview, alt: "", onError: () => setPreview("") }),
        h("span", { title: file.name }, file.name),
        h(Button, { onClick: remove, disabled, "aria-label": "移除 " + file.name }, "×"));
    }

    function planWorkspaceSummary(plan) {
      const list = Array.isArray(plan?.workspaces) && plan.workspaces.length
        ? plan.workspaces
        : (plan?.workspace ? [plan.workspace] : []);
      if (!list.length) return "未记录工作目录";
      if (list.length === 1) return list[0];
      return "主目录 " + list[0] + " · 附加仓库：" + list.slice(1).join("、");
    }

    function planStages(plan, pipeline, data) {
      const status = plan.status;
      const stopped = status === "failed" || status === "rejected";
      const planningTime = taskDuration(plan);
      const stages = [
        { key: "goal", label: "收到目标", state: "done", detail: planWorkspaceSummary(plan) },
        {
          key: "plan", label: "高档模型拆解目标",
          state: status === "planning" ? "running" : stopped ? "failed" : "done",
          detail: [status === "planning" ? "正在生成计划" : stopped ? plan.error || "规划未通过" : "计划通过校验",
            planningTime && "用时 " + planningTime].filter(Boolean).join(" · "),
        },
        {
          key: "dispatch", label: "生成流水线",
          state: status === "dispatching" || status === "planning" ? (status === "planning" ? "waiting" : "running")
            : plan.pipeline_id ? "done" : stopped ? "rejected" : "queued",
          detail: plan.pipeline_id
            || (status === "dispatching" ? "正在写入步骤" : status === "planning" ? "等待规划完成" : ""),
        },
      ];
      (pipeline?.steps || []).forEach((step) => {
        const tasks = data?.tasks || [];
        const task = tasks.find((item) => item.id === step.task_id);
        const review = step.review_status;
        const stepTier = step.tier || step.queue;
        const taskStarted = task ? formatDate(task.started_at) : "";
        const taskEnded = task
          ? (task.finished_at ? formatDate(task.finished_at) : DONE.has(task.status) ? "" : "进行中")
          : "";
        const taskWindow = taskStarted && taskEnded ? taskStarted + " → " + taskEnded : "";
        stages.push({
          key: step.id,
          label: step.title || step.id,
          state: review || (task?.status === "running" && step.status === "queued" ? "running" : step.status),
          detail: [LABELS[review], QUEUES[stepTier] || stepTier, step.task_id, taskDuration(task) && "用时 " + taskDuration(task), taskWindow].filter(Boolean).join(" · "),
        });
      });
      return stages;
    }

    // Outputs and drift are already normalized by the API. These helpers only
    // bound what the conversation shows and tolerate older/partial payloads.
    function planOutputChanges(value) {
      const source = value && typeof value === "object" ? value : {};
      const counts = source.counts && typeof source.counts === "object" ? source.counts : source;
      const count = (key) => {
        const raw = counts[key];
        if (typeof raw === "number" && Number.isFinite(raw) && raw >= 0) return Math.floor(raw);
        return Array.isArray(raw) ? raw.length : 0;
      };
      return { added: count("added"), modified: count("modified"), deleted: count("deleted") };
    }

    function planOutputFiles(value) {
      if (!Array.isArray(value)) return [];
      return value
        .filter((item) => item && typeof item === "object"
          && typeof item.path === "string" && item.path.trim())
        .map((item) => ({
          path: item.path.trim(),
          size: typeof item.size === "number" && Number.isFinite(item.size) && item.size > 0
            ? Math.floor(item.size) : 0,
        }));
    }

    function planOutputText(value) {
      return typeof value === "string" ? value.trim() : "";
    }

    function planArtifactFile(value) {
      const text = planOutputText(value);
      const marker = "（完整上游产物已落盘";
      const index = text.indexOf(marker);
      if (index < 0) return null;
      const path = text.slice(0, index).trim();
      if (!path || path.includes("\n") || !path.endsWith(".txt")) return null;
      return { path, size: 0, artifact_ref: true };
    }

    // Link only explicit HTTP(S) destinations already present in public output.
    // Never synthesize a Feishu record URL from an app/table/record identifier.
    function planOutputLinks(item) {
      const source = item && typeof item === "object" ? item : {};
      const candidates = [];
      const roots = [source, source.result, source.output];
      roots.filter((root) => root && typeof root === "object").forEach((root) => {
        ["links", "external_links"].forEach((key) => {
          const values = Array.isArray(root[key]) ? root[key] : [];
          values.forEach((value) => {
            if (typeof value === "string") candidates.push(value);
            else if (value && typeof value === "object") candidates.push(value.url || value.href || "");
          });
        });
        ["url", "href", "link", "record_url", "source_url", "artifact", "summary", "prompt", "text"]
          .forEach((key) => { if (typeof root[key] === "string") candidates.push(root[key]); });
      });
      const found = [];
      const seen = new Set();
      candidates.forEach((candidate) => {
        const matches = candidate.match(/https?:\/\/[^\s<>"'，。；：！？、）】》]+/gi) || [];
        matches.forEach((match) => {
          const raw = match.replace(/[.,;:!?)\]\}]+$/g, "");
          try {
            const url = new URL(raw);
            if (!["http:", "https:"].includes(url.protocol) || !url.hostname || url.username || url.password) return;
            const href = url.href;
            if (seen.has(href)) return;
            seen.add(href);
            const hostname = url.hostname.replace(/^www\./, "");
            const feishu = /(^|\.)(feishu\.cn|larksuite\.com)$/.test(hostname);
            found.push({
              url: href,
              kind: feishu ? "feishu" : "web",
              label: (feishu ? "打开飞书 · " : "") + hostname,
            });
          } catch { /* Incomplete or malformed URLs remain plain result text. */ }
        });
      });
      return found;
    }

    // The full Pipeline is authoritative. progress.outputs is a bounded
    // compatibility fallback, so older responses never truncate the visible
    // per-step conversation to the old six-item aggregate.
    function planStepOutputs(pipeline, progress) {
      const raw = progress && Array.isArray(progress.outputs) ? progress.outputs : [];
      const fallback = new Map(raw
        .filter((item) => item && typeof item === "object")
        .map((item) => [String(item.step_id || ""), item]));
      const steps = Array.isArray(pipeline?.steps)
        ? pipeline.steps.filter((item) => item && typeof item === "object") : [];
      const source = steps.length ? steps : raw.filter((item) => item && typeof item === "object");
      return source.map((entry, index) => {
        const key = String(entry.id || entry.step_id || index);
        const previous = fallback.get(key) || {};
        const artifact = planOutputText(typeof entry.artifact === "string" ? entry.artifact : previous.artifact);
        const files = planOutputFiles(Array.isArray(entry.files) ? entry.files : previous.files);
        const artifactFile = planArtifactFile(artifact);
        if (artifactFile && !files.some((file) => file.path === artifactFile.path)) files.push(artifactFile);
        return {
          ...previous,
          ...entry,
          key,
          title: String(entry.title || previous.title || key).trim() || "未命名步骤",
          status: String(entry.status || "done"),
          files,
          changes: planOutputChanges(entry.changes ?? previous.changes),
          artifact,
        };
      });
    }

    function planFinalView(pipeline, items) {
      if (!pipeline || pipeline.status !== "done") return { visible: false };
      const steps = Array.isArray(pipeline.steps)
        ? pipeline.steps.filter((item) => item && typeof item === "object") : [];
      const allowedFailure = (step) => step.allow_failure === true
        && ["failed", "rejected", "canceled"].includes(step.status);
      if (steps.some((step) => step.status !== "done" && !allowedFailure(step))) return { visible: false };
      const gate = pipeline.gate && typeof pipeline.gate === "object" ? pipeline.gate : null;
      const hasAccept = Boolean(pipeline.accept && typeof pipeline.accept === "object");
      if (hasAccept && !gate) return { visible: false };
      // Never turn a running, failed or unknown gate into a success message.
      if (gate && gate.status !== "passed") return { visible: false };
      const outputs = Array.isArray(items) ? items : [];
      const summaries = outputs.filter((item) => item.status === "done" && item.artifact);
      const latest = summaries.length ? summaries[summaries.length - 1] : null;
      const links = new Map();
      outputs.filter((item) => item.status === "done").forEach((item) => {
        planOutputLinks(item).forEach((link) => { if (!links.has(link.url)) links.set(link.url, link); });
      });
      const gatePassed = gate?.status === "passed";
      return {
        visible: true,
        gatePassed,
        headline: gatePassed ? "流水线执行完成，收尾验收通过" : "流水线执行完成",
        gateLabel: gatePassed ? "收尾验收通过" : "未配置收尾验收",
        done: steps.length ? steps.filter((step) => step.status === "done").length
          : outputs.filter((item) => item.status === "done").length,
        total: steps.length || outputs.length,
        fileCount: outputs.reduce((count, item) => count + (item.status === "done" && Array.isArray(item.files) ? item.files.length : 0), 0),
        allowedFailures: steps.filter(allowedFailure).length,
        summary: latest ? latest.artifact : "",
        summaryTitle: latest ? latest.title : "",
        links: [...links.values()],
        finishedAt: gate?.at || pipeline.updated_at || "",
      };
    }

    function planDriftView(progress) {
      const drift = progress && progress.drift && typeof progress.drift === "object" ? progress.drift : null;
      const raw = drift && Array.isArray(drift.signals) ? drift.signals : [];
      const rank = { critical: 0, warning: 1 };
      const signals = raw
        .filter((item) => item && typeof item === "object"
          && (item.level === "warning" || item.level === "critical"))
        .sort((left, right) => (rank[left.level] ?? 2) - (rank[right.level] ?? 2));
      const goalCheck = drift && drift.goal_check && typeof drift.goal_check === "object"
        ? drift.goal_check : null;
      return { signals, goalCheck };
    }

    function ExternalLinks({ links }) {
      const items = Array.isArray(links) ? links.filter((link) => link && typeof link.url === "string") : [];
      if (!items.length) return null;
      return h("div", { className: "tbc-outputlinks" },
        h("span", null, "相关链接"),
        h("div", { className: "tbc-outputlinklist" },
          items.map((link) => h("a", {
            key: link.url,
            className: "tbc-outputlink",
            "data-kind": link.kind || "web",
            href: link.url,
            target: "_blank",
            rel: "noopener noreferrer",
            title: link.url,
            "aria-label": link.label + "（新标签页打开）",
          }, link.label, h("span", { "aria-hidden": true }, "↗")))));
    }

    function StepDelivery({ item, taskId, onPreview }) {
      if (!item) return null;
      const files = Array.isArray(item.files) ? item.files : [];
      if (item.status !== "done" && !item.artifact && files.length === 0) return null;
      const owner = String(taskId || "").trim();
      const changes = planOutputChanges(item.changes);
      const hasChanges = changes.added + changes.modified + changes.deleted > 0;
      const title = item.title || item.key || "本步骤";
      const links = planOutputLinks(item);
      return h("section", { className: "tbc-stepdelivery", "aria-label": title + " 的交付产物" },
        h("div", { className: "tbc-stepdeliveryhead" },
          h("strong", null, "本步交付"),
          hasChanges && h("small", { className: "tbc-node-delta",
            title: "新增 " + changes.added + "，修改 " + changes.modified + "，删除 " + changes.deleted },
          h("span", { className: "tbc-delta-add" }, "+" + changes.added),
          h("span", { className: "tbc-delta-mod" }, "~" + changes.modified),
          h("span", { className: "tbc-delta-del" }, "-" + changes.deleted))),
        h(ExternalLinks, { links }),
        files.length > 0
          ? h("ul", { className: "tbc-convofiles", "aria-label": title + " 的交付文件" },
            files.map((file, index) => h("li", { key: item.key + ":" + index + ":" + file.path, className: "tbc-convofile" },
              owner && typeof onPreview === "function"
                ? h(FileLink, { path: file.path, onClick: () => onPreview(file.path, Boolean(file.artifact_ref)) })
                : h("span", { className: "tbc-convofilepath", title: file.path }, file.path),
              h("small", { className: "tbc-convofilesize" }, file.artifact_ref ? "Host 落盘产物" : humanSize(file.size)))))
          : item.artifact
            ? h("p", { className: "tbc-stepresult" }, item.artifact)
            : h("small", { className: "tbc-convonooutput" }, "本步没有单独交付文件"));
    }

    function FinalOutcomeCard({ view, elapsed = "", openDetails = null, titleId = "tbc-final-title", className = "" }) {
      if (!view || !view.visible) return null;
      const finalMeta = (label, value) => h("div", { key: label },
        h("dt", null, label), h("dd", null, value || "—"));
      return h("section", {
        className: "tbc-convofinal" + (className ? " " + className : ""),
        "data-gate": view.gatePassed ? "passed" : "none",
        "aria-labelledby": titleId,
      },
        h("div", { className: "tbc-convofinaleyebrow" },
          h("span", null, "DELIVERY"), h("span", null, "TB · 最终回执")),
        h("div", { className: "tbc-convofinalhead" },
          h("div", null,
            h("h2", { id: titleId }, "最终成果"),
            h("p", null, view.headline)),
          h("div", { className: "tbc-convofinalcount" },
            h("small", null, "完成步骤"),
            h("strong", null, view.done + " / " + view.total))),
        h("dl", { className: "tbc-convofinalmeta" },
          finalMeta("交付文件", view.fileCount + " 个"),
          finalMeta("验收", view.gateLabel),
          finalMeta("完成时间", formatDate(view.finishedAt)),
          elapsed && finalMeta("总用时", elapsed)),
        view.allowedFailures > 0 && h("small", { className: "tbc-convofinalnote" },
          "含 " + view.allowedFailures + " 个允许失败步骤，未计入完成步骤数"),
        view.summary && h("div", { className: "tbc-convofinalsummary" },
          h("small", null, "结果摘要 · " + view.summaryTitle),
          h("p", null, view.summary)),
        h(ExternalLinks, { links: view.links }),
        h("div", { className: "tbc-convofinalfoot" },
          view.fileCount > 0
            ? h("small", null, "交付文件已分列在上方对应步骤下，点击文件名即可预览。")
            : h("small", null, "本流水线没有单独声明交付文件。"),
          typeof openDetails === "function" && h(Button, { onClick: openDetails }, "查看验收详情 →")));
    }

    function PlanTimeline({ plan, pipeline, data, openPipeline, refresh }) {
      const stages = planStages(plan, pipeline, data);
      const progress = plan && typeof plan.progress === "object" && plan.progress ? plan.progress : null;
      const state = String((progress && progress.state) || plan.status || plan.task_status || "");
      const startedAt = (progress && progress.started_at) || plan.created_at;
      const finishedAt = progress && progress.finished_at;
      const finishedLabel = finishedAt ? formatDate(finishedAt) : LABELS[state] || "进行中";
      const done = progress && Number.isFinite(Number(progress.done)) ? Math.max(0, Number(progress.done)) : 0;
      const total = progress && Number.isFinite(Number(progress.total)) ? Math.max(0, Number(progress.total)) : 0;
      const pipelineId = String(plan.pipeline_id || pipeline?.id || "").trim();
      const attention = progress && Array.isArray(progress.attention)
        ? progress.attention.filter((item) => item && typeof item === "object") : [];
      // These two blocks read plan.progress.outputs and plan.progress.drift
      // (including its latest goal_check record), and only appear once the
      // plan has a Pipeline to inspect.
      const hasPipeline = Boolean(pipeline || pipelineId);
      const stepOutputs = planStepOutputs(pipeline, progress);
      const stepOutputById = new Map(stepOutputs.map((item) => [item.key, item]));
      const finalView = planFinalView(pipeline, stepOutputs);
      const driftView = planDriftView(progress);
      const goalCheck = driftView.goalCheck;
      const goalCheckLabel = goalCheck && goalCheck.at ? formatDate(goalCheck.at) : "";
      const now = Date.now();
      const metaItem = (label, value) => h("div", { key: label, className: "tbc-convometaitem" },
        h("dt", null, label), h("dd", null, value || "—"));
      const blockSummary = (item) => {
        const text = String(item.error ?? "").replace(/\s+/g, " ").trim();
        return text.length > 160 ? text.slice(0, 159) + "…" : text;
      };
      const driftSummary = (item) => {
        const text = String(item.message ?? item.code ?? "").replace(/\s+/g, " ").trim();
        return text.length > 160 ? text.slice(0, 159) + "…" : text;
      };
      const retryAction = useAction(refresh);
      const checkAction = useAction(refresh);
      const [checkNote, setCheckNote] = useState("");
      const [preview, setPreview] = useState(null);
      const taskForStep = (stepId) => {
        const ownerId = String(pipeline?.steps?.find((step) => step.id === stepId)?.task_id || "").trim();
        // The settled step owns the files, including worktree retries. An
        // overview task is not required to construct the safe preview request.
        if (ownerId) return { id: ownerId };
        return (data?.tasks || []).find((item) => item.step_id === stepId
          && (!plan.pipeline_id || item.pipeline_id === plan.pipeline_id));
      };
      const renderStepDelivery = (item) => {
        const owner = item ? taskForStep(item.key) : null;
        return h(StepDelivery, {
          item,
          taskId: owner?.id || "",
          onPreview: (path, hostArtifact) => {
            if (owner) setPreview({ taskId: owner.id, path, ...(hostArtifact ? { hostArtifact: true } : {}) });
          },
        });
      };
      useEffect(() => { setPreview(null); }, [plan.task_id]);
      const markChecked = () => {
        if (!pipelineId) return;
        setCheckNote("");
        checkAction.run(
          () => request("pipeline_check", { body: { id: pipelineId, ack: true } }),
          null,
          () => setCheckNote("已记录核对，不会阻断流水线"),
        );
      };
      const canRetryPlan = !plan.pipeline_id
        && (["failed", "rejected"].includes(plan.status) || ["failed", "canceled"].includes(plan.task_status));
      return h("article", { className: "tbc-exchange" },
        h("div", { className: "tbc-user" }, h("p", null, plan.goal), h("small", null, planWorkspaceSummary(plan)),
          plan.attachments?.length > 0 && h("ul", { className: "tbc-attachments", "aria-label": "已提交附件" },
            plan.attachments.map((file, index) => h("li", { key: index, className: "tbc-attachment" },
              h("span", null, file.name))))),
        h("div", { className: "tbc-reply" }, h("span", { className: "tbc-mark tbc-smallmark", "aria-hidden": true }, "TB"),
          h("div", null,
            h("div", { className: "tbc-tlhead" },
              h(PipelineStatus, { pipeline, fallback: plan.task_status === "canceled" ? "canceled" : plan.status }),
              pipeline && h(Progress, { pipeline })),
            h("dl", { className: "tbc-convometa", "aria-label": "对话时间与进度" },
              metaItem("开始时间", formatDate(startedAt)),
              metaItem("完成时间", finishedLabel),
              metaItem("总用时", conversationElapsed(plan, now)),
              metaItem("规划用时", taskDuration(plan)),
              metaItem("步骤进度", progress ? done + " / " + total : ""),
              metaItem("最近更新", formatDate((progress && progress.updated_at) || plan.updated_at))),
            attention.length > 0 && h("ul", { className: "tbc-convoblock", "aria-label": "阻塞步骤" },
              attention.map((item, index) => {
                const itemPipeline = String(item.pipeline_id || pipelineId || "").trim();
                const clickable = Boolean(itemPipeline && typeof openPipeline === "function");
                const error = blockSummary(item);
                return h("li", { key: String(item.id || index) },
                  h(clickable ? "button" : "div", {
                    type: clickable ? "button" : undefined,
                    className: "tbc-convoblockrow",
                    "data-clickable": clickable ? "true" : undefined,
                    onClick: clickable ? () => openPipeline(itemPipeline) : undefined,
                    title: clickable ? "打开流水线" : undefined,
                  },
                  h("strong", null, item.title || item.id || "未命名步骤"),
                  h(Status, { state: item.status }),
                  error && h("small", { title: String(item.error ?? "") }, error)));
              })),
            h("ol", { className: "tbc-timeline", "aria-label": "处理过程" },
              stages.map((stage) => {
                return h("li", { key: stage.key, className: "tbc-tl", "data-state": stage.state },
                  h("span", { className: "tbc-tl-dot", "aria-hidden": true }),
                  h("div", null,
                    h("strong", null, stage.label),
                    stage.detail && h("small", null, stage.detail),
                    renderStepDelivery(stepOutputById.get(stage.key))
                  )
                );
              })),
            hasPipeline && h("section", { className: "tbc-convogoalcheck", "aria-label": "目标核对" },
              h("div", { className: "tbc-convogoalhead" },
                h("h3", null, "目标核对"),
                h("small", null, goalCheckLabel ? "最近核对 " + goalCheckLabel : "尚未核对")),
              driftView.signals.length > 0
                ? h("ul", { className: "tbc-convoblock", "aria-label": "目标偏离信号" },
                  driftView.signals.map((signal, index) => h("li", { key: String(signal.code || index) + "-" + index },
                    h("div", { className: "tbc-convoblockrow", "data-level": signal.level },
                      h("strong", null, signal.step_id || signal.code || "偏离信号"),
                      h(Status, {
                        state: signal.level === "critical" ? "failed" : "queued",
                        label: signal.level === "critical" ? "严重偏离" : "偏离提醒",
                      }),
                      h("small", { title: String(signal.message ?? "") }, driftSummary(signal))))))
                : h("small", { className: "tbc-convonote" }, "未发现偏离"),
              h(Data, {
                label: "最近核对",
                value: goalCheck && goalCheck.at
                  ? [formatDate(goalCheck.at), goalCheck.note].filter(Boolean).join(" · ")
                  : "尚未核对",
              }),
              h("div", { className: "tbc-convogoalactions" },
                h(Button, { onClick: markChecked, disabled: checkAction.pending },
                  checkAction.pending ? "记录中…" : "标记已核对")),
              checkAction.error && h(Notice, { error: true }, checkAction.error),
              checkNote && h("small", { className: "tbc-convonote", role: "status" }, checkNote)),
            plan.fallback?.to && h("small", null, "高档额度不足，已自动改用 " + plan.fallback.to),
            plan.error && h(Notice, { error: true }, plan.error),
            retryAction.error && h(Notice, { error: true }, retryAction.error),
            h("div", { className: "tbc-actions" },
              plan.pipeline_id && h(Button, { onClick: () => openPipeline(plan.pipeline_id) },
                (plan.title || "打开流水线") + " →"),
              canRetryPlan && h(Button, {
                primary: true,
                disabled: retryAction.pending,
                onClick: () => retryAction.run((body) => request("task_retry", { body }), { id: plan.task_id }),
              }, retryAction.pending ? "重跑中…" : "重新规划")),
            h("small", { className: "tbc-id" }, plan.task_id),
            preview && h(FilePreview, {
              taskId: preview.taskId,
              path: preview.path,
              hostArtifact: preview.hostArtifact,
              close: () => setPreview(null),
            }))),
        finalView.visible && h("div", { className: "tbc-reply tbc-finalreply", "aria-label": "最终成果回复" },
          h("span", { className: "tbc-mark tbc-smallmark", "aria-hidden": true }, "TB"),
          h(FinalOutcomeCard, {
            view: finalView,
            elapsed: conversationElapsed(plan, now),
            openDetails: pipelineId && typeof openPipeline === "function" ? () => openPipeline(pipelineId) : null,
            titleId: "tbc-final-title-" + pipelineId,
          })));
    }

    const HOME_PLAN_KEY = "tb-console-home-plan";
    const PLAN_WORKSPACE_KEY = "tb-console-plan-workspace";
    const SAVED_WORKSPACES_KEY = "tb-console-saved-workspaces";

    function isScratchWorkspace(path) {
      const text = stringValue(path).trim();
      if (!text) return true;
      return /\/\.tb\/(attachments|runs|artifacts)(\/|$)/.test(text);
    }

    function rememberedWorkspace() {
      try {
        const saved = localStorage.getItem(PLAN_WORKSPACE_KEY) || "";
        return isScratchWorkspace(saved) ? "" : saved;
      } catch { return ""; }
    }

    function loadSavedWorkspaces() {
      try {
        const parsed = JSON.parse(localStorage.getItem(SAVED_WORKSPACES_KEY) || "[]");
        return Array.isArray(parsed)
          ? parsed.filter((item) => typeof item === "string" && !isScratchWorkspace(item))
          : [];
      } catch { return []; }
    }

    function saveWorkspacesList(paths) {
      try {
        const clean = [];
        for (const item of paths || []) {
          const text = stringValue(item).trim();
          if (text && !isScratchWorkspace(text) && !clean.includes(text)) clean.push(text);
          if (clean.length >= 16) break;
        }
        localStorage.setItem(SAVED_WORKSPACES_KEY, JSON.stringify(clean));
      } catch { /* ignore storage restrictions */ }
    }

    function rememberWorkspace(path, extras = []) {
      try {
        if (path && !isScratchWorkspace(path)) localStorage.setItem(PLAN_WORKSPACE_KEY, path);
        const existing = loadSavedWorkspaces();
        saveWorkspacesList([path, ...(extras || []), ...existing]);
      } catch { /* The current view still works if the browser blocks storage. */ }
    }

    function workspaceLabel(path) {
      const clean = stringValue(path).replace(/\/+$/, "");
      if (!clean) return "";
      const parts = clean.split("/").filter(Boolean);
      return parts.length >= 2 ? parts.slice(-2).join("/") : (parts[0] || clean);
    }

    function collectKnownWorkspaces(data, saved) {
      const seen = [];
      const add = (value) => {
        const text = stringValue(value).trim();
        if (text && !isScratchWorkspace(text) && !seen.includes(text)) seen.push(text);
      };
      (saved || []).forEach(add);
      add(rememberedWorkspace());
      (data?.plans || []).forEach((item) => {
        add(item?.workspace);
        (item?.workspaces || []).forEach(add);
      });
      (data?.pipelines || []).forEach((item) => {
        add(item?.workspace);
        (item?.workspaces || []).forEach(add);
      });
      (data?.workspaces || []).forEach(add);
      return seen.slice(0, 40);
    }

    function rememberedPlanId() {
      try { return sessionStorage.getItem(HOME_PLAN_KEY) || ""; }
      catch { return ""; }
    }

    function rememberPlan(id) {
      try { if (id) sessionStorage.setItem(HOME_PLAN_KEY, id); }
      catch { /* The current view still works if the browser blocks storage. */ }
    }

    // Actions sit in a sibling region of the selection button, never inside it.
    function ConversationActions({ actions, refresh }) {
      const retry = useAction(refresh);
      const review = useAction(refresh);
      const [note, setNote] = useState("");
      return h(React.Fragment, null,
        actions.retryable && h(Button, {
          disabled: retry.pending,
          onClick: () => {
            setNote("");
            retry.run(() => request("pipeline_retry", { body: { id: actions.pipeline_id } }), null, () => setNote("已重新排队"));
          },
        }, retry.pending ? "重跑中…" : "重跑"),
        actions.reviewable && h(Button, {
          disabled: review.pending,
          onClick: () => {
            setNote("");
            review.run(
              () => request("step_review", { body: { id: actions.pipeline_id, step: actions.review_step, tier: rememberedReviewQueue() } }),
              null,
              () => setNote("已发起 AI 验证"),
            );
          },
        }, review.pending ? "验证中…" : "AI 验证"),
        retry.error || review.error
          ? h("small", { className: "tbc-convoerror", role: "status" }, retry.error || review.error)
          : note && h("small", { className: "tbc-convonote", role: "status" }, note));
    }

    function Home({ data, refresh, openPipeline, onActive, composeToken = 0 }) {
      const [goal, setGoal] = useState("");
      const [workspace, setWorkspace] = useState(rememberedWorkspace);
      const [customWorkspace, setCustomWorkspace] = useState(false);
      const [extraWorkspaces, setExtraWorkspaces] = useState([]);
      const [extraDraft, setExtraDraft] = useState("");
      const [customExtra, setCustomExtra] = useState(false);
      const [showExtraInput, setShowExtraInput] = useState(false);
      const [savedWorkspaces, setSavedWorkspaces] = useState(loadSavedWorkspaces);
      const [submitted, setSubmitted] = useState(null);
      const [files, setFiles] = useState([]);
      const [fileError, setFileError] = useState("");
      const [formNote, setFormNote] = useState("");
      const [selected, setSelected] = useState(rememberedPlanId);
      const [composing, setComposing] = useState(false);
      const [dragging, setDragging] = useState(false);
      const [draftNotice, setDraftNotice] = useState("");
      const [draftDecision, setDraftDecision] = useState(false);
      const [lostAttachments, setLostAttachments] = useState(0);
      const draftReady = useRef(false);
      const storageWarned = useRef(false);

      function draftState() {
        return { goal, workspace, customWorkspace, extraWorkspaces, extraDraft, customExtra, showExtraInput };
      }
      function currentDraft() {
        return homeDraftPayload(draftState(), files.length, lostAttachments);
      }
      function draftSummary() {
        const parts = [];
        if (goal.trim()) parts.push("任务目标");
        if (workspace.trim() || extraWorkspaces.length || extraDraft.trim()) parts.push("工作目录");
        if (files.length) parts.push(files.length + " 个附件");
        return parts.join("、") || "已填写内容";
      }
      function focusComposer() {
        setTimeout(() => composer.current?.focus(), 0);
      }
      function applyDraft(saved) {
        const savedDraft = saved?.draft || blankHomeDraft();
        setGoal(savedDraft.goal);
        setWorkspace(savedDraft.workspace);
        setCustomWorkspace(savedDraft.customWorkspace === true);
        setExtraWorkspaces(savedDraft.extraWorkspaces || []);
        setExtraDraft(savedDraft.extraDraft || "");
        setCustomExtra(savedDraft.customExtra === true);
        setShowExtraInput(savedDraft.showExtraInput === true);
        // Files never leave memory: a restored draft intentionally starts with
        // an empty attachment list and reports what could not be restored.
        setFiles([]);
        setFileError("");
        setFormNote("");
      }
      function resetDraftFields() {
        setGoal("");
        setWorkspace(rememberedWorkspace());
        setCustomWorkspace(false);
        setExtraWorkspaces([]);
        setExtraDraft("");
        setCustomExtra(false);
        setShowExtraInput(false);
        setFiles([]);
        setFileError("");
        setFormNote("");
      }
      function keepDraft() {
        setDraftDecision(false);
        setDraftNotice("已恢复未提交草稿，可继续编辑。");
        focusComposer();
      }
      function discardDraft() {
        resetDraftFields();
        clearHomeDraft(homeDraftStorage());
        setDraftDecision(false);
        setDraftNotice("");
        setLostAttachments(0);
        storageWarned.current = false;
        focusComposer();
      }

      useEffect(() => {
        const saved = readHomeDraft(homeDraftStorage(), rememberedWorkspace());
        if (saved.corrupt) {
          clearHomeDraft(homeDraftStorage());
          setDraftNotice("上次的未提交草稿无法读取，已安全清空。");
        } else if (saved.present) {
          applyDraft(saved);
          const lost = (saved.draft.attachmentCount || 0) + (saved.draft.lostAttachments || 0);
          setLostAttachments(lost);
          setComposing(true);
          setSelected("");
          setDraftNotice(lost > 0
            ? "已恢复未提交草稿；" + lost + " 个附件未随草稿保存，请重新添加。"
            : "已恢复未提交草稿，可继续编辑或放弃。");
        }
        draftReady.current = true;
      }, []);

      const action = useAction(refresh);
      const recent = data?.plans || [];
      const plans = submitted && !recent.some((item) => item.task_id === submitted.task_id)
        ? [submitted, ...recent] : recent;
      const plan = composing ? null : plans.find((item) => item.task_id === selected) || plans[0] || null;
      useEffect(() => {
        // The optimistic submission is only a bridge until overview contains it.
        // Drop it afterwards so deleting its Pipeline cannot resurrect the plan.
        if (submitted && recent.some((item) => item.task_id === submitted.task_id)) setSubmitted(null);
      }, [recent, submitted]);
      useEffect(() => {
        if (!plan) { onActive?.(null); return; }
        rememberPlan(plan.task_id);
        onActive?.(plan);
      }, [plan?.task_id, plan?.pipeline_id, plan?.status]);
      useEffect(() => {
        if (!composeToken) return;
        setComposing(true);
        setSelected("");
        if (homeDraftHasContent(currentDraft(), rememberedWorkspace())) {
          // A Pipeline "新建" must not silently wipe an unsubmitted draft.
          setDraftDecision(true);
          setDraftNotice("");
          focusComposer();
          return;
        }
        const saved = readHomeDraft(homeDraftStorage(), rememberedWorkspace());
        if (saved.present) {
          applyDraft(saved);
          setLostAttachments((saved.draft.attachmentCount || 0) + (saved.draft.lostAttachments || 0));
          setDraftDecision(true);
          setDraftNotice("");
          focusComposer();
          return;
        }
        resetDraftFields();
        setDraftDecision(false);
        setDraftNotice("");
        setLostAttachments(0);
        focusComposer();
      }, [composeToken]);
      const pipeline = data?.pipelines?.find((item) => item.id === plan?.pipeline_id);
      const picker = useRef(null);
      const composer = useRef(null);
      const workspaceInput = useRef(null);
      const nextFile = useRef(0);
      const ready = !!goal.trim();
      useEffect(() => {
        if (!draftReady.current || !composing || action.pending) return;
        if (!homeDraftHasContent(currentDraft(), rememberedWorkspace())) {
          clearHomeDraft(homeDraftStorage());
          return;
        }
        if (!writeHomeDraft(homeDraftStorage(), draftState(), files.length, lostAttachments, rememberedWorkspace()) && !storageWarned.current) {
          storageWarned.current = true;
          setDraftNotice("浏览器存储不可用，未提交草稿只保留在当前页面。");
        }
      }, [composing, action.pending, goal, workspace, customWorkspace, extraWorkspaces, extraDraft, customExtra, showExtraInput, files.length, lostAttachments]);
      useEffect(() => {
        if (!selected) composer.current?.focus();
      }, [selected]);

      function startNew() {
        setComposing(true);
        setSelected("");
        action.clearError();
        if (homeDraftHasContent(currentDraft(), rememberedWorkspace())) {
          // Keep the draft visible and make the restore/discard choice explicit.
          setDraftDecision(true);
          setDraftNotice("");
          focusComposer();
          return;
        }
        const saved = readHomeDraft(homeDraftStorage(), rememberedWorkspace());
        if (saved.present) {
          applyDraft(saved);
          setLostAttachments((saved.draft.attachmentCount || 0) + (saved.draft.lostAttachments || 0));
          setDraftDecision(true);
          setDraftNotice("");
          focusComposer();
          return;
        }
        resetDraftFields();
        setDraftDecision(false);
        setDraftNotice("");
        setLostAttachments(0);
        focusComposer();
      }
      function addFiles(list) {
        if (action.pending || !list.length) return;
        const incoming = Array.from(list);
        if (files.length + incoming.length > MAX_FILES) {
          setFileError("每次最多选择 8 个附件。");
          return;
        }
        const total = [...files.map((item) => item.file), ...incoming].reduce((size, file) => size + file.size, 0);
        if (total > MAX_FILE_BYTES) {
          setFileError("附件合计不能超过 10 MiB。");
          return;
        }
        setFiles([...files, ...incoming.map((file) => ({ id: nextFile.current++, file }))]);
        setFileError("");
      }
      const knownWorkspaces = useMemo(
        () => collectKnownWorkspaces(data, savedWorkspaces),
        [data?.plans, data?.pipelines, data?.workspaces, savedWorkspaces],
      );
      const selectableExtras = knownWorkspaces.filter(
        (item) => item !== workspace.trim() && !extraWorkspaces.includes(item),
      );
      function selectPrimaryWorkspace(path) {
        const clean = stringValue(path).trim();
        setWorkspace(clean);
        setExtraWorkspaces((current) => current.filter((item) => item !== clean));
        setFormNote("");
      }
      function addExtraWorkspace(rawPath) {
        const clean = stringValue(rawPath).trim();
        if (!clean) return;
        if (clean === workspace.trim()) {
          setExtraDraft("");
          return;
        }
        if (extraWorkspaces.includes(clean)) {
          setExtraDraft("");
          return;
        }
        if (extraWorkspaces.length >= 7) {
          setFormNote("最多可附加 7 个关联仓库（含主目录共 8 个）。");
          return;
        }
        setExtraWorkspaces((current) => [...current, clean]);
        setExtraDraft("");
        setFormNote("");
      }
      function removeExtraWorkspace(path) {
        setExtraWorkspaces((current) => current.filter((item) => item !== path));
      }
      function submit(event) {
        event?.preventDefault?.();
        if (action.pending) return;
        if (!ready) {
          setFormNote("请先填写任务目标。");
          composer.current?.focus();
          return;
        }
        if (workspace.trim().length > 4096) {
          setFormNote("工作目录过长。请填写已有目录的路径。");
          return;
        }
        if (!workspace.trim()) {
          setFormNote("请填写工作目录：流水线会在该目录里读写文件，TB 不再自动创建临时工作区。");
          workspaceInput.current?.focus();
          return;
        }
        const primary = workspace.trim();
        const extras = extraWorkspaces.map((item) => item.trim()).filter((item) => item && item !== primary);
        setFormNote("");
        action.run(async () => {
          const attachments = await Promise.all(files.map(({ file }) => encodeFile(file)));
          const body = { goal: goal.trim(), workspace: primary, attachments };
          if (extras.length) body.workspaces = extras;
          return request("plan_submit", { body });
        }, null, (next) => {
          rememberWorkspace(primary, extras);
          setSavedWorkspaces(loadSavedWorkspaces());
          setSubmitted(next);
          setComposing(false);
          setSelected(next.task_id);
          rememberPlan(next.task_id);
          setGoal("");
          setExtraWorkspaces([]);
          setExtraDraft("");
          setShowExtraInput(false);
          setFiles([]);
          setFileError("");
          setFormNote("");
          // The draft is only cleared after the host accepted the submission.
          clearHomeDraft(homeDraftStorage());
          setDraftDecision(false);
          setDraftNotice("");
          setLostAttachments(0);
          storageWarned.current = false;
        });
      }
      function onComposerKeyDown(event) {
        if (!composerSubmits(event)) return;
        submit(event);
      }

      const useCustomPrimary = customWorkspace || !knownWorkspaces.length || (Boolean(workspace.trim()) && !knownWorkspaces.includes(workspace.trim()));
      const attentionCount = (data?.pipelines || []).filter(
        (pipeline) => pipeline.review_status !== "reviewing" && ATTENTION_STATES[pipeline.status] === true,
      ).length;
      return h("section", { className: "tbc-page tbc-home" },
        h("div", { className: "tbc-homebody" },
          h("aside", { className: "tbc-panel tbc-convo", "aria-label": "历史对话" },
            h("div", { className: "tbc-convohead" },
              h("h2", null, "历史对话"),
              h("span", { className: "tbc-convoheadmeta" },
                attentionCount > 0 && h("span", { className: "tbc-convoalert" }, "需处理流水线 " + attentionCount),
                h("span", null, plans.length))),
            h("div", { className: "tbc-convotools" },
              h(Button, { primary: true, onClick: startNew, disabled: action.pending }, "＋ 新建对话")),
            plans.length
              ? h("div", { className: "tbc-convolist", "data-refresh-keep": true }, plans.map((item) => {
                const progress = conversationState(item);
                const acts = conversationActionState(item);
                const associatedPipeline = data?.pipelines?.find((entry) => entry.id === item.pipeline_id);
                return h("div", { key: item.task_id, className: "tbc-convoitem" },
                  h("button", {
                    type: "button", className: "tbc-convobtn",
                    "data-attention": progress.needsAttention ? "true" : undefined,
                    "aria-pressed": !composing && plan?.task_id === item.task_id,
                    onClick: () => { setComposing(false); setSelected(item.task_id); rememberPlan(item.task_id); action.clearError(); } },
                    h("strong", null, item.title || item.goal),
                    h("span", { className: "tbc-rowmeta" },
                      h(PipelineStatus, { pipeline: associatedPipeline, fallback: progress.state }),
                      progress.total > 0 && h("span", { className: "tbc-progresscount" }, progress.done + "/" + progress.total),
                      h("time", null, formatDate(item.updated_at || item.created_at))),
                    progress.reason && h("span", { className: "tbc-convoreason", title: progress.reason }, progress.reason)),
                  (acts.retryable || acts.reviewable) && h("div", { className: "tbc-convoactions" },
                    h(ConversationActions, { actions: acts, refresh })));
              }))
              : h("div", { className: "tbc-convoempty" }, h(Empty, null, "还没有对话"))),
          h("div", { className: "tbc-chat" },
            h("div", { className: "tbc-chathead" },
              h("h1", null, "交给 TB"),
              plan && h(PipelineStatus, { pipeline, fallback: plan.task_status === "canceled" ? "canceled" : plan.status })),
            h("div", { className: "tbc-stream", "aria-label": "当前对话", "data-refresh-keep": true },
              plan ? h(PlanTimeline, { plan, pipeline, data, openPipeline, refresh }) :
                action.pending ? h("article", { className: "tbc-exchange" },
                  h("div", { className: "tbc-user" }, h("p", null, goal.trim())),
                  h("div", { className: "tbc-reply" }, h("span", { className: "tbc-mark tbc-smallmark", "aria-hidden": true }, "TB"),
                    h("div", { role: "status" }, h("span", { className: "tbc-pendingline" },
                      h("i", { className: "tbc-spinner", "aria-hidden": true }), "正在创建流水线…")))) :
                h(Empty, null, "描述目标，或附上文件和照片让 TB 一起参考。Enter 发送，Shift+Enter 换行。")),
            plan
              ? h("div", { className: "tbc-composeclosed" },
                h("small", null, "正在查看历史对话 · TB 不会往这段对话追加消息"),
                h(Button, { primary: true, onClick: startNew, disabled: action.pending }, "＋ 新建对话"))
              : h("form", { className: "tbc-compose", onSubmit: submit, "aria-busy": action.pending || undefined, "data-dragging": dragging,
              onDragOver: (e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setDragging(true); } },
              onDragLeave: (e) => { if (!e.currentTarget.contains(e.relatedTarget)) setDragging(false); },
              onDrop: (e) => { e.preventDefault(); setDragging(false); addFiles(e.dataTransfer.files); } },
              (draftDecision || draftNotice) && h("div", {
                className: "tbc-draftbar", role: draftDecision ? "alert" : "status",
              },
                h("span", null, draftDecision
                  ? "检测到未提交草稿（" + draftSummary() + "）。继续编辑会保留草稿；放弃会清空目标和工作目录后再开始新对话。"
                  : draftNotice),
                h("div", { className: "tbc-actions" },
                  draftDecision && h(Button, { primary: true, onClick: keepDraft, disabled: action.pending }, "继续编辑草稿"),
                  (draftDecision || homeDraftHasContent(currentDraft(), rememberedWorkspace())) && h(Button, {
                    className: "tbc-danger", onClick: discardDraft, disabled: action.pending,
                  }, "放弃草稿"),
                  !draftDecision && !homeDraftHasContent(currentDraft(), rememberedWorkspace()) && h(Button, {
                    onClick: () => setDraftNotice(""), disabled: action.pending,
                  }, "知道了"))),
              h(Field, { label: "任务目标" },
                h("textarea", { ref: composer, rows: 3, maxLength: 1200,
                  placeholder: "例如：阅读附件中的测试报告，汇总失败项。", value: goal, disabled: action.pending,
                  onChange: (e) => { setGoal(e.target.value); setFormNote(""); }, onKeyDown: onComposerKeyDown,
                  onPaste: (e) => {
                    if (e.clipboardData.files.length) {
                      if (!e.clipboardData.getData("text/plain")) e.preventDefault();
                      addFiles(e.clipboardData.files);
                    }
                  } })),
              h("small", { className: "tbc-sendhint" }, "Enter 发送，Shift+Enter 换行"),
              h(Notice, { error: true }, formNote || fileError || action.error),
              h("div", { className: "tbc-attachbar" },
                h("input", { type: "file", multiple: true, hidden: true, ref: picker, "aria-label": "选择附件",
                  onChange: (e) => { addFiles(e.target.files); e.target.value = ""; } }),
                h(Button, { onClick: () => picker.current?.click(), disabled: action.pending }, "添加文件或照片"),
                h("small", null, "支持拖放和粘贴图片 · 最多 8 个，合计 10 MiB")),
              files.length > 0 && h("ul", { className: "tbc-attachments", "aria-label": "待发送附件" },
                files.map((item) => h(Attachment, { key: item.id, item, disabled: action.pending, remove: () => {
                  setFiles((current) => current.filter((file) => file.id !== item.id)); setFileError("");
                } }))),
              h("div", { className: "tbc-wsbox" },
                h("div", { className: "tbc-composebar" },
                  h(Field, { label: "主工作目录" },
                    useCustomPrimary
                      ? h("div", { className: "tbc-wsrow" },
                        h("input", {
                          name: "workspace", ref: workspaceInput, required: true,
                          placeholder: "输入主仓库绝对路径，如 /Users/example/tbd",
                          maxLength: 4096, disabled: action.pending, onKeyDown: onComposerKeyDown,
                          value: workspace, onChange: (e) => selectPrimaryWorkspace(e.target.value),
                        }),
                        knownWorkspaces.length > 0 && h(Button, {
                          disabled: action.pending,
                          onClick: () => { setCustomWorkspace(false); if (!knownWorkspaces.includes(workspace.trim())) selectPrimaryWorkspace(knownWorkspaces[0]); },
                        }, "从列表选择"))
                      : h("select", {
                        name: "workspace", ref: workspaceInput, required: true,
                        disabled: action.pending,
                        value: workspace.trim(),
                        onChange: (e) => {
                          if (e.target.value === "__custom__") {
                            setCustomWorkspace(true);
                            setWorkspace("");
                            setTimeout(() => workspaceInput.current?.focus(), 0);
                          } else {
                            setCustomWorkspace(false);
                            selectPrimaryWorkspace(e.target.value);
                          }
                        },
                      },
                      h("option", { value: "" }, "选择工作目录…"),
                      knownWorkspaces.map((item) => h("option", { key: item, value: item }, workspaceLabel(item) + " — " + item)),
                      h("option", { value: "__custom__" }, "＋ 手动输入其他路径…"))),
                  h(Button, { primary: true, type: "button", "aria-busy": action.pending || undefined, disabled: action.pending, onClick: submit },
                    action.pending ? h(React.Fragment, null, h("i", { className: "tbc-spinner", "aria-hidden": true }), "提交中…") : "创建流水线")),
                knownWorkspaces.length > 0 && h("div", { className: "tbc-wschips", "aria-label": "常用工作目录" },
                  h("small", null, "快捷切换："),
                  knownWorkspaces.slice(0, 8).map((item) => {
                    const isPrimary = workspace.trim() === item;
                    const isExtra = extraWorkspaces.includes(item);
                    return h("span", { key: item, className: "tbc-wschip", "data-active": isPrimary || isExtra, title: item },
                      h("button", { type: "button", disabled: action.pending, onClick: () => { setCustomWorkspace(false); selectPrimaryWorkspace(item); } },
                        workspaceLabel(item)),
                      !isPrimary && !isExtra && h("button", {
                        type: "button", className: "tbc-wsact", disabled: action.pending,
                        title: "作为关联仓库附加到本次多仓库流水线",
                        onClick: () => addExtraWorkspace(item),
                      }, "+附加"));
                  }),
                  !showExtraInput && h(Button, { disabled: action.pending, onClick: () => { setShowExtraInput(true); setCustomExtra(!selectableExtras.length); } }, "＋ 附加其他仓库")),
                !knownWorkspaces.length && !showExtraInput && h("div", { className: "tbc-wschips" },
                  h(Button, { disabled: action.pending, onClick: () => { setShowExtraInput(true); setCustomExtra(true); } }, "＋ 附加关联仓库（多仓库协作）")),
                extraWorkspaces.length > 0 && h("div", { className: "tbc-wschips", "aria-label": "已附加仓库" },
                  h("small", null, "附加仓库："),
                  extraWorkspaces.map((item) => h("span", { key: item, className: "tbc-wschip", "data-active": true, title: item },
                    h("span", null, workspaceLabel(item)),
                    h("button", { type: "button", className: "tbc-wsact", "aria-label": "移除 " + item, disabled: action.pending,
                      onClick: () => removeExtraWorkspace(item) }, "×")))),
                showExtraInput && h("div", { className: "tbc-wsaddrow" },
                  (!customExtra && selectableExtras.length > 0)
                    ? h("select", {
                      "aria-label": "选择附加仓库",
                      value: "",
                      disabled: action.pending,
                      onChange: (e) => {
                        if (e.target.value === "__custom__") { setCustomExtra(true); }
                        else if (e.target.value) { addExtraWorkspace(e.target.value); }
                      },
                    },
                    h("option", { value: "" }, "选择要附加的仓库…"),
                    selectableExtras.map((item) => h("option", { key: item, value: item }, workspaceLabel(item) + " — " + item)),
                    h("option", { value: "__custom__" }, "＋ 手动输入其他路径…"))
                    : h(React.Fragment, null,
                      h("input", { value: extraDraft, disabled: action.pending,
                        placeholder: "输入关联仓库绝对路径（如 /Users/example/tbd）",
                        onChange: (e) => setExtraDraft(e.target.value),
                        onKeyDown: (e) => { if (e.key === "Enter") { e.preventDefault(); addExtraWorkspace(extraDraft); } } }),
                      h(Button, { disabled: action.pending || !extraDraft.trim(), onClick: () => addExtraWorkspace(extraDraft) }, "添加")),
                  h(Button, { disabled: action.pending, onClick: () => { setShowExtraInput(false); setCustomExtra(false); setExtraDraft(""); } }, "收起")))))));
    }

    function Graph({ pipeline, stepId: selected, select, children, hidden = false, id = undefined }) {
      const graph = useMemo(() => layoutDag(buildDag(pipeline.steps || [])), [pipeline.steps]);
      const viewport = useRef(null);
      const nodeRefs = useRef({});
      const drag = useRef(null);
      const fittedId = useRef("");
      const zoomAnchor = useRef(null);
      const resetPan = useRef(false);
      const suppressClick = useRef(false);
      const previousSelected = useRef(selected || "");
      const hadSelection = useRef(Boolean(selected));
      const [zoom, setZoom] = useState(1);
      const [dragging, setDragging] = useState(false);
      const [focusId, setFocusId] = useState(() => graphNodeEntryId(graph, selected));

      function revealNode(id, behavior = "auto") {
        const element = viewport.current;
        const node = nodeRefs.current[id];
        if (!element || !node) return;
        const viewportRect = element.getBoundingClientRect();
        const nodeRect = node.getBoundingClientRect();
        const target = graphRevealScroll({
          scrollLeft: element.scrollLeft, scrollTop: element.scrollTop,
          clientWidth: element.clientWidth, clientHeight: element.clientHeight,
          left: nodeRect.left - viewportRect.left + element.scrollLeft,
          top: nodeRect.top - viewportRect.top + element.scrollTop,
          right: nodeRect.right - viewportRect.left + element.scrollLeft,
          bottom: nodeRect.bottom - viewportRect.top + element.scrollTop,
          margin: GRAPH_REVEAL_MARGIN,
          rightInset: children ? Math.min(392, Math.max(0, element.clientWidth - 140)) : 0,
        });
        if (!target.changed) return;
        element.scrollTo({ left: target.left, top: target.top, behavior });
      }

      function focusNode(id, behavior = "auto") {
        const element = nodeRefs.current[id];
        if (element && typeof element.focus === "function") element.focus({ preventScroll: true });
        revealNode(id, behavior);
      }

      function fit(minimum = .45, maximum = 1.25) {
        const element = viewport.current;
        if (!element) return;
        const next = Math.min(maximum, Math.max(minimum, (element.clientWidth - 16) / graph.width));
        zoomAnchor.current = null;
        resetPan.current = true;
        setZoom(next);
        element.scrollTo(0, 0);
        window.requestAnimationFrame(() => element.scrollTo(0, 0));
      }

      function changeZoom(next) {
        const value = Math.min(GRAPH_ZOOM_MAX, Math.max(GRAPH_ZOOM_MIN, next));
        if (Math.abs(value - zoom) < .001) return;
        const element = viewport.current;
        if (element) {
          zoomAnchor.current = graphZoomScroll({
            scrollLeft: element.scrollLeft, scrollTop: element.scrollTop,
            clientWidth: element.clientWidth, clientHeight: element.clientHeight,
            oldZoom: zoom, newZoom: value,
          });
        }
        resetPan.current = false;
        setZoom(value);
      }

      useEffect(() => {
        // Background refreshes keep the same Pipeline mounted. Re-fitting on
        // every step/width update would reset the user's zoom and pan.
        if (fittedId.current === pipeline.id) return;
        fittedId.current = pipeline.id;
        fit(.6, 1.25);
      }, [pipeline.id]);

      useEffect(() => {
        const element = viewport.current;
        if (!element) return;
        if (resetPan.current) {
          resetPan.current = false;
          element.scrollTo(0, 0);
          return;
        }
        const target = zoomAnchor.current;
        zoomAnchor.current = null;
        if (target) element.scrollTo({ left: target.left, top: target.top, behavior: "auto" });
      }, [zoom]);

      // Status updates may replace step objects but keep node ids. Only repair
      // focus when the remembered node actually disappeared.
      useEffect(() => {
        const next = graphNodeEntryId(graph, focusId || selected);
        if (next !== focusId) setFocusId(next);
      }, [graph, focusId, selected]);

      useEffect(() => {
        if (!selected) {
          if (!hadSelection.current) return;
          hadSelection.current = false;
          focusNode(previousSelected.current || focusId);
          return;
        }
        hadSelection.current = true;
        previousSelected.current = selected;
        setFocusId(selected);
        revealNode(selected, "smooth");
      }, [selected]);

      function chooseNode(id) {
        setFocusId(id);
        revealNode(id, "smooth");
        select(id);
      }

      function handleGraphKeys(event) {
        const result = graphKeyAction(event, graph, focusId || selected, Boolean(selected));
        if (result.action === "ignore" || result.action === "none") return;
        event.preventDefault();
        event.stopPropagation();
        if (result.action === "close") {
          select("");
          focusNode(result.id);
          return;
        }
        if (!result.id) return;
        if (result.action === "move") {
          setFocusId(result.id);
          focusNode(result.id, "smooth");
          return;
        }
        if (result.action === "open") {
          setFocusId(result.id);
          revealNode(result.id, "smooth");
          select(result.id);
        }
      }

      function grab(event) {
        if (!graphCanStartDrag(event)) return;
        const element = event.currentTarget;
        if (element.scrollWidth <= element.clientWidth && element.scrollHeight <= element.clientHeight) return;
        drag.current = {
          x: event.clientX, y: event.clientY, left: element.scrollLeft, top: element.scrollTop,
          pointerId: event.pointerId, active: false,
        };
        suppressClick.current = false;
        if (typeof element.setPointerCapture === "function") element.setPointerCapture(event.pointerId);
      }

      function move(event) {
        const session = drag.current;
        if (!session) return;
        const dx = event.clientX - session.x;
        const dy = event.clientY - session.y;
        if (!session.active) {
          if (!graphDragExceeded(dx, dy)) return;
          session.active = true;
          suppressClick.current = true;
          setDragging(true);
          document.getSelection()?.removeAllRanges();
        }
        event.preventDefault();
        event.currentTarget.scrollTo({ left: session.left - dx, top: session.top - dy });
      }

      function release(event) {
        const session = drag.current;
        drag.current = null;
        if (!session) return;
        const element = event?.currentTarget;
        if (element && typeof element.hasPointerCapture === "function" && element.hasPointerCapture(session.pointerId)) {
          element.releasePointerCapture(session.pointerId);
        }
        if (!session.active) return;
        setDragging(false);
        window.setTimeout(() => { suppressClick.current = false; }, 0);
      }

      function suppressDragClick(event) {
        if (!suppressClick.current) return;
        suppressClick.current = false;
        event.preventDefault();
        event.stopPropagation();
      }

      return h("div", { className: "tbc-graph", hidden, id },
        h("div", { className: "tbc-graphbar" },
          h("span", { className: "tbc-graphhint", "data-active": dragging, role: "status",
            title: "点击节点查看详情；方向键定位，Enter 打开" },
            dragging ? "拖动画布 · 松开结束" : graph.nodes.length + " 步 · 点击查看详情"),
          h("div", { className: "tbc-zoom", "aria-label": "画布缩放" },
            h(Button, { "aria-label": "缩小", onClick: () => changeZoom(zoom - .2) }, "−"),
            h("span", null, Math.round(zoom * 100) + "%"),
            h(Button, { "aria-label": "放大", onClick: () => changeZoom(zoom + .2) }, "+"),
            h(Button, { onClick: () => fit() }, "适应"))),
        h("div", { className: "tbc-viewport", ref: viewport, "data-refresh-keep": true,
          "data-dragging": dragging, role: "group", "aria-label": "流水线步骤画布",
          onPointerDown: grab, onPointerMove: move, onPointerUp: release, onPointerCancel: release,
          onLostPointerCapture: release, onClickCapture: suppressDragClick, onKeyDown: handleGraphKeys },
          h("div", { className: "tbc-graphsize", style: { width: graph.width * zoom, height: graph.height * zoom } },
            h("div", { className: "tbc-graphbody", style: { width: graph.width, height: graph.height, transform: "scale(" + zoom + ")" } },
              h("svg", { className: "tbc-wires", width: graph.width, height: graph.height, "aria-hidden": true },
                graph.edges.map((edge) => {
                  const focused = edge.source.id === selected || edge.target.id === selected;
                  return h("g", { key: edge.source.id + ":" + edge.target.id, "data-focus": focused },
                    h("path", { className: "tbc-wire", d: edge.path }), h("path", { className: "tbc-arrow", d: edge.arrow }));
                })),
              graph.nodes.map((node) => h("button", {
                key: node.id, type: "button", className: "tbc-node", "aria-pressed": node.id === selected,
                "data-graph-node": node.id, "data-graph-focus": node.id === focusId,
                tabIndex: node.id === focusId ? 0 : -1,
                ref: (element) => { if (element) nodeRefs.current[node.id] = element; else delete nodeRefs.current[node.id]; },
                title: node.step.title || node.id,
                onFocus: () => setFocusId(node.id),
                onClick: () => chooseNode(node.id),
                style: { left: node.x, top: node.y, width: graph.nodeWidth, height: graph.nodeHeight },
              }, h("strong", null, node.step.title || node.id),
              h("span", null,
                h("span", null, h(StepStatus, { step: node.step })),
                h("span", { className: "tbc-node-meta" }))))))),
        children);
    }

    function StepDrawer({ step, close, openTask, openFile, pipelineId, tasks, refresh, onReviewed, isolation }) {
      const action = useAction(refresh);
      const panel = useRef(null);
      useModalFocus(panel, true, {
        onClose: close,
        pending: action.pending,
        initialFocus: ".tbc-drawerhead button",
      });
      const stepTask = (tasks || []).find((item) => item.id === step.task_id);
      const stepFiles = (Array.isArray(step.files) ? step.files : [])
        .filter((item) => item && typeof item === "object" && typeof item.path === "string" && item.path.trim());
      const previewFileButton = (path, key) => step.task_id && typeof openFile === "function"
        ? h(FileLink, { key, path, onClick: () => openFile({ taskId: step.task_id, path }) })
        : h("span", { key, className: "tbc-convofilepath", title: path }, path);
      const reviews = step.reviews || [];
      const outside = scopeOutside(step);
      const originalError = step.error || step.review_adoption?.original_error;
      const reviewPending = reviews.some((item) => ["pending", "running"].includes(reviewState(item, tasks || [])));
      const [reviewQueue, setReviewQueue] = useState(rememberedReviewQueue);
      function chooseReviewQueue(next) {
        setReviewQueue(next);
        rememberReviewQueue(next);
      }
      function requestReview() {
        const tier = QUEUES[reviewQueue] || reviewQueue;
        if (!window.confirm("发起 AI 验收？会用「" + tier + "」档核对本次执行的产物。复核通过后自动继续流水线。")) return;
        action.run((body) => request("step_review", { body }), { id: pipelineId, step: step.id, tier: reviewQueue },
          (next) => onReviewed?.(next));
      }
      const reviewList = h("div", { className: "tbc-reviews" },
        h("div", { className: "tbc-reviewhead" }, h("h2", null, "AI 复核"),
          h("span", { className: "tbc-count" }, reviews.length)),
        step.review_adoption && h("small", null, "已采纳复核结论，步骤通过。"),
        reviews.length ? reviews.map((item) => {
          const live = (tasks || []).find((candidate) => candidate.id === item.task_id);
          const state = reviewState(item, tasks || []) || "pending";
          const conclusion = item.conclusion;
          const duration = taskDuration(live) || formatDuration(item.duration_seconds);
          return h("article", { key: item.task_id, className: "tbc-review", "data-state": state, "data-conclusion": conclusion || "" },
            h("div", { className: "tbc-reviewhead" },
              h("strong", null, conclusion ? CONCLUSION_LABELS[conclusion] || conclusion : REVIEW_STATES[state] || LABELS[state] || "复核中"),
              h("small", null, item.requested_at ? formatExact(item.requested_at) : "")),
            item.summary && h("p", null, item.summary),
            item.evidence?.length > 0 && h("ul", { className: "tbc-evidence", "aria-label": "复核证据" },
              item.evidence.map((evidence, index) => h("li", { key: index }, evidence))),
            item.error && h(Notice, { error: true }, item.error),
            item.adoption_error && h(Notice, { error: true }, "未能放行：" + item.adoption_error),
            h("div", { className: "tbc-reviewfoot" },
              h("small", null, (QUEUES[item.tier || item.queue] || item.tier || item.queue) + " · 复核执行 " + stringValue(item.reviewed_task_id).slice(-6)),
              item.fallback?.to && h("small", null, "额度不足，已自动改用 " + item.fallback.to),
              live?.started_at && h("small", null, "开始 " + formatExact(live.started_at)),
              live?.finished_at && h("small", null, "结束 " + formatExact(live.finished_at)),
              duration && h("small", null, "用时 " + duration),
              h(Button, { onClick: () => openTask(item.task_id, item.tier || item.queue) }, "查看复核任务 →")));
        }) : h(Empty, null, "还没有 AI 复核。复核会读取这次执行留下的产物，并在这里给出结论与证据。"));
      return h("aside", { className: "tbc-drawer", role: "dialog", ref: panel, tabIndex: -1,
        "aria-modal": true, "aria-label": "步骤详情", "aria-labelledby": "tbc-stepdrawer-title" },
        h("div", { className: "tbc-drawerhead" },
          h("div", null, h("small", null, (QUEUES[step.tier || step.queue] || step.tier || step.queue) + " · 步骤"),
            h("strong", { id: "tbc-stepdrawer-title" }, step.title || step.id)),
          h(StepStatus, { step }),
          h(Button, { "aria-label": "关闭步骤详情", onClick: close }, "×")),
        h("div", { className: "tbc-drawerbody", "data-refresh-keep": true },
          originalError && h("div", null, h("span", { className: "tbc-blocklabel" }, "原验收记录"),
            h(Notice, { error: step.status === "rejected" }, originalError)),
          h("div", { className: "tbc-actions" },
            step.task_id && h(Button, { onClick: () => openTask(step.task_id, step.tier || step.queue) }, "查看任务 →"),
            step.status === "rejected" && h("label", { className: "tbc-reviewtier", title: "高级额度不足时改用低档复核；选择会被记住" },
              h("span", null, "复核档位"),
              h("select", { "aria-label": "复核档位", value: reviewQueue, disabled: action.pending || reviewPending,
                onChange: (event) => chooseReviewQueue(event.target.value) },
              TIERS.map((tier) => h("option", { key: tier, value: tier }, QUEUES[tier])))),
            step.status === "rejected" && h(Button, { primary: !reviewPending,
              disabled: action.pending || reviewPending, onClick: requestReview },
            action.pending ? "提交中…" : reviewPending ? "AI 验收进行中…" : "发起 AI 验收")),
          h(Notice, { error: true }, action.error && action.error.includes("未知 action")
            ? "AI 验收接口尚未加载（" + action.error + "）。DSH Host 需要重启一次才能拿到新的 step_review 接口；重启前可以用 tb api 直接发起。"
            : action.error),
          h("div", { className: "tbc-stepdata" },
            h(Data, { label: "工作目录", value: step.workspace }),
            h(Data, { label: "前置步骤", value: stepDependencies(step).join("、") || "无" }),
            h(Data, { label: "验收条件", value: step.accept ? [ACCEPT[step.accept.type] || step.accept.type, ...(step.accept.values || step.accept.fields || step.accept.argv || [])].join(" · ") : null }),
            h(Data, { label: "开始时间", value: stepTask?.started_at ? formatExact(stepTask.started_at) : null }),
            h(Data, { label: "结束时间", value: stepTask?.finished_at ? formatExact(stepTask.finished_at) : null }),
            h(Data, { label: "执行时长", value: taskDuration(stepTask) || null }),
            (step.deliverables || []).length
              ? h("div", { className: "tbc-data" }, h("span", null, "交付物"),
                h("div", { className: "tbc-filelinks" },
                  step.deliverables.filter((path) => typeof path === "string" && path.trim()).map((path) => previewFileButton(path, path))))
              : h(Data, { label: "交付物", value: "未声明" }),
            h(Data, { label: "改动范围（scope）", value: stepScope(step) || "不限" }),
            outside.length > 0 && h("div", { className: "tbc-scopehint", role: "status" },
              h("span", { className: "tbc-blocklabel" },
                isolation === "worktree" ? "scope 之外的改动（worktree 会拒绝）" : "scope 之外的改动（仅供参考）"),
              h("p", null, "这些路径不在声明的 scope 内："),
              h("ul", { "aria-label": "scope 之外的改动路径" },
                outside.map((path) => h("li", { key: path }, path))),
              h("p", null, isolation === "worktree"
                ? "worktree 隔离会把 scope 之外的改动判为验收失败，这些路径会被拒绝。"
                : "shared 模式下这通常是同目录并发写入，仅供参考，不是失败。")),
            stepFiles.length
              ? h("div", { className: "tbc-data" }, h("span", null, "已核对文件"),
                h("ul", { className: "tbc-convofiles", "aria-label": "已核对文件" },
                  stepFiles.map((file) => h("li", { key: file.path, className: "tbc-convofile" },
                    previewFileButton(file.path, "file-" + file.path),
                    h("small", { className: "tbc-convofilesize" }, file.size + " B")))))
              : h(Data, { label: "已核对文件",
                value: step.status === "done" ? "未声明交付物，产物仅为上面的文字" : null }),
            h(Data, { label: "工作区变化", value: workspaceChangeText(step) }),
            h(Data, { label: "产物", value: step.artifact }),
            h(Data, { label: "任务说明", value: step.prompt })),
          reviewList));
    }

        function ImportPipeline({ refresh, open }) {
      const [raw, setRaw] = useState("");
      const [visible, setVisible] = useState(false);
      const action = useAction(refresh);
      const panel = useRef(null);
      useModalFocus(panel, visible, {
        onClose: () => setVisible(false),
        pending: action.pending,
        initialFocus: "textarea",
      });
      function submit(event) {
        event.preventDefault();
        action.run(async () => {
          let document;
          try { document = JSON.parse(raw); } catch { throw new Error("请输入有效的流水线 JSON"); }
          return request("pipeline_submit", { body: { document } });
        }, null, (pipeline) => { open(pipeline.id); setVisible(false); setRaw(""); });
      }
      return h(React.Fragment, null, h(Button, { onClick: () => setVisible(!visible), "aria-expanded": visible }, "导入 JSON"),
        visible && h("div", { className: "tbc-shade", onClick: (e) => { if (e.target === e.currentTarget && !action.pending) setVisible(false); } },
          h("form", { className: "tbc-dialog tbc-panel", ref: panel, tabIndex: -1,
            role: "dialog", "aria-modal": true, "aria-label": "导入流水线", "aria-labelledby": "tbc-import-title", onSubmit: submit },
            h("h2", { id: "tbc-import-title" }, "导入流水线"),
            h(Field, { label: "流水线 JSON" }, h("textarea", { rows: 12, value: raw, required: true, onChange: (e) => setRaw(e.target.value) })),
            h(Notice, { error: true }, action.error),
            h("div", { className: "tbc-actions" },
              h(Button, { onClick: () => setRaw(JSON.stringify(EXAMPLE, null, 2)) }, "填入分叉示例"),
              h(Button, { onClick: () => setVisible(false), disabled: action.pending }, "取消"),
              h(Button, { type: "submit", primary: true, disabled: action.pending }, action.pending ? "提交中…" : "提交并执行")))));
    }

    function PipelineDeliveries({ pipeline, steps, onPreview }) {
      const source = pipeline && typeof pipeline === "object" ? pipeline : { steps: [] };
      const items = planStepOutputs(source, null);
      const shownSteps = Array.isArray(steps) ? steps : [];
      const finalView = planFinalView(source, items);
      const done = items.filter((item) => item.status === "done").length;
      return h(React.Fragment, null,
        h("section", { className: "tbc-flowdeliveries", "aria-label": "逐步交付" },
          h("div", { className: "tbc-flowdeliverieshead" },
            h("div", null, h("small", null, "STEP DELIVERY"), h("h2", null, "逐步交付")),
            h("span", null, done + " / " + items.length + " 步完成")),
          items.length > 0 ? h("ol", { className: "tbc-flowdeliverylist" },
            items.map((item, index) => {
              const shown = shownSteps.find((step) => step.id === item.key) || item;
              const hasDelivery = item.status === "done" || Boolean(item.artifact) || item.files.length > 0;
              const settled = ["done", "failed", "rejected", "canceled"].includes(item.status);
              return h("li", { key: item.key, className: "tbc-flowdelivery", "data-state": item.status },
                h("div", { className: "tbc-flowdeliveryhead" },
                  h("span", { className: "tbc-flowdeliveryindex" }, String(index + 1).padStart(2, "0")),
                  h("div", { className: "tbc-flowdeliverytitle" },
                    h("strong", null, item.title),
                    h("small", null, [QUEUES[item.tier || item.queue] || item.tier || item.queue,
                      item.task_id, shown.task_duration && "用时 " + shown.task_duration]
                      .filter(Boolean).join(" · ") || item.key)),
                  h("div", { className: "tbc-flowdeliverystatus" },
                    h(Status, { state: item.status }),
                    (item.status === "done" || item.files.length > 0) && h("small", null, item.files.length + " 个文件"))),
                h("div", { className: "tbc-flowdeliverybody" },
                  !hasDelivery && h("small", { className: "tbc-flowdeliverypending" }, settled
                    ? "该步骤没有可展示的交付文件或相关链接。"
                    : "步骤完成后，相关链接和交付文件会显示在这里。"),
                  h(StepDelivery, {
                    item,
                    taskId: item.task_id,
                    onPreview: typeof onPreview === "function"
                      ? (path, hostArtifact) => onPreview({
                        taskId: item.task_id, path, ...(hostArtifact ? { hostArtifact: true } : {}),
                      }) : null,
                  })));
            }))
            : h("small", { className: "tbc-flowdeliverypending" }, "尚未下发执行步骤。")),
        finalView.visible && h(FinalOutcomeCard, {
          view: finalView,
          className: "tbc-pipelinefinal",
          titleId: "tbc-pipeline-final-title-" + (source.id || "current"),
        }));
    }

    function Pipeline({ data, refresh, requested, openPipeline, openTask, openFile, goHome }) {
      const [id, setId] = useState(requested || "");
      useEffect(() => { if (requested) setId(requested); }, [requested]);
      const [filter, setFilter] = useState("");
      const [selected, setSelected] = useState("");
      const [panelView, setPanelView] = useState("graph");
      const [detail, setDetail] = useState(null);
      const [detailError, setDetailError] = useState("");
      const [removed, setRemoved] = useState([]);
      const action = useAction(refresh);
      const pipelines = (data?.pipelines || []).filter((item) => !removed.includes(item.id));
      const summary = pipelines.find((item) => item.id === id) || (!id ? pipelines[0] : null);
      const currentId = id || summary?.id || "";
      const pipeline = summary || (detail?.id === currentId ? withReviewStatuses(detail, data?.tasks || []) : null);
      const match = filter.trim().toLowerCase();
      const filtered = pipelines.filter((p) => (p.title + " " + p.id).toLowerCase().includes(match));
      const steps = (pipeline?.steps || []).map((step) => {
        const tasks = data?.tasks || [];
        const task = tasks.find((item) => item.id === step.task_id);
        const shown = task?.status === "running" && step.status === "queued" ? { ...step, status: "running" } : step;
        const duration = taskDuration(task);
        return { ...shown, task_duration: duration };
      });
      const step = steps.find((item) => item.id === selected);
      useEffect(() => { setPanelView("graph"); openFile(null); }, [currentId]);
      useEffect(() => {
        if (!currentId || summary) return;
        const controller = new AbortController();
        setDetailError("");
        request("pipeline", { id: currentId, signal: controller.signal }).then(setDetail, (error) => {
          if (!controller.signal.aborted) setDetailError(error.message);
        });
        return () => controller.abort();
      }, [currentId, !!summary]);
      function choose(next) { setId(next); setSelected(""); setPanelView("graph"); openFile(null); openPipeline(next); }
      function toggleDeliveries() {
        setPanelView((current) => current === "graph" ? "delivery" : "graph");
        setSelected("");
        openFile(null);
      }
      function switchPause(body, paused) {
        return paused ? request("pipeline_resume", { body }) : request("pipeline_pause", { body });
      }
      function remove(current) {
        if (!window.confirm("删除流水线「" + current.title + "」？其规划记录和全部关联任务都会永久删除，运行中的任务会被取消。")) return;
        const remaining = pipelines.filter((item) => item.id !== current.id);
        action.run((body) => request("pipeline_delete", { body }), { id: current.id }, () => {
          const next = remaining[0]?.id || "";
          setRemoved((items) => [...items, current.id]);
          setDetail(null);
          setDetailError("");
          setSelected("");
          setId(next);
          openPipeline(next);
        });
      }
      return h("section", { className: "tbc-page tbc-pagefill" },
        h("div", { className: "tbc-pipeline" },
          h("aside", { className: "tbc-panel tbc-listpanel", "aria-label": "流水线列表" },
            h("div", { className: "tbc-listhead" },
              h("strong", null, "流水线"), h("span", { className: "tbc-count" }, pipelines.length),
              h(ImportPipeline, { refresh, open: choose }),
              h(Button, { primary: true, onClick: goHome, title: "从首页创建流水线" }, "新建")),
            h("input", { className: "tbc-search", "aria-label": "搜索流水线", placeholder: "搜索名称或 ID", value: filter, onChange: (e) => setFilter(e.target.value) }),
            h("div", { className: "tbc-pipeline-list", "data-refresh-keep": true },
              filtered.length ? filtered.map((item) => h("button", { className: "tbc-flowrow", type: "button",
                key: item.id, "aria-pressed": item.id === currentId, onClick: () => choose(item.id) },
              h("strong", null, item.title), h("span", { className: "tbc-rowmeta" },
                h(PipelineStatus, { pipeline: item }), h("time", null, formatDate(item.updated_at || item.created_at))),
              h(Progress, { pipeline: item }))) : h(Empty, null, match ? "没有匹配的流水线" : "暂无流水线"))),
          pipeline ? h("div", { className: "tbc-flow-main" },
            h("div", { className: "tbc-panel tbc-flowpanel" },
              h("div", { className: "tbc-flowhead" },
                h("div", { className: "tbc-flowtitle" }, h("h2", null, pipeline.title),
                  h(PipelineStatus, { pipeline })),
                h("div", { className: "tbc-actions" },
                  h(Button, {
                    primary: panelView === "delivery",
                    "aria-pressed": panelView === "delivery",
                    "aria-controls": panelView === "delivery" ? "tbc-canvas-" + pipeline.id : "tbc-delivery-" + pipeline.id,
                    onClick: toggleDeliveries,
                  }, panelView === "delivery" ? "返回依赖图" : "交付成果"),
                  h(Progress, { pipeline }),
                  h(Button, { disabled: action.pending || !steps.some((item) => ["queued", "running"].includes(item.status)),
                    onClick: () => action.run((body) => request("pipeline_resume", { body }), { id: pipeline.id }, setDetail) }, "校准状态"),
                  h(Button, {
                    disabled: action.pending || ["done", "blocked", "pausing"].includes(pipeline.status),
                    onClick: () => action.run(
                      (body) => switchPause(body, pipeline.status === "paused"),
                      { id: pipeline.id },
                      setDetail,
                    ),
                  }, pipeline.status === "paused" ? "继续执行" : pipeline.status === "pausing" ? "正在暂停…" : "暂停"),
                  h(RetryPipeline, { pipeline, steps, pending: action.pending, run: action.run, onDone: setDetail }),
                  h(Button, { className: "tbc-danger", disabled: action.pending, onClick: () => remove(pipeline) }, "删除"))),
              h(Notice, { error: true }, action.error),
              h(Graph, { pipeline: { ...pipeline, steps }, stepId: step?.id, select: setSelected,
                id: "tbc-canvas-" + pipeline.id, hidden: panelView !== "graph" },
                step && h(StepDrawer, { step, close: () => setSelected(""), openTask, openFile, pipelineId: pipeline.id,
                  isolation: pipeline.isolation, tasks: data?.tasks || [], refresh, onReviewed: setDetail })),
              h("div", { className: "tbc-flowdeliveryview", id: "tbc-delivery-" + pipeline.id,
                hidden: panelView !== "delivery", "data-refresh-keep": true, "aria-label": "流水线交付成果" },
                h(GateLine, { pipeline }),
                h(IsolationLine, { pipeline }),
                h(PipelineDeliveries, { pipeline, steps, onPreview: openFile })))) :
            h("div", { className: "tbc-panel tbc-flow-empty" }, detailError ? h(Notice, { error: true }, detailError) : h(Empty, null, currentId ? "正在读取流水线…" : "从首页创建流水线，或导入流水线 JSON。"))));
    }

    function RetryPipeline({ pipeline, steps, pending, run, onDone }) {
      const [tier, setTier] = useState("");
      const retryable = steps.some((step) => ["failed", "rejected", "canceled"].includes(step.status));
      if (!retryable || pipeline.has_active_review) return null;
      return h(React.Fragment, null,
        h("select", { "aria-label": "失败步骤使用的模型", value: tier, onChange: (e) => setTier(e.target.value) },
          h("option", { value: "" }, "原模型"),
          TIERS.map((item) => h("option", { key: item, value: item }, "失败步骤改用" + QUEUES[item]))),
        h(Button, { disabled: pending, onClick: () => run(
          (body) => request("pipeline_retry", { body }),
          { id: pipeline.id, ...(tier ? { tier } : {}) },
          onDone,
        ) }, pending ? "重跑中…" : "重跑失败步骤"));
    }

    function WorkerSwitch({ worker, refresh }) {
      const action = useAction(refresh);
      const running = !!worker?.running;
      const runningLabel = running
        ? ["运行中", worker?.tier && (QUEUES[worker.tier] || worker.tier), worker?.model].filter(Boolean).join(" · ")
        : "已停止";
      return h("div", { className: "tbc-worker" },
        h("span", { title: worker?.current_task ? "当前任务 " + worker.current_task : "" },
          h("i", { "data-running": running, "aria-hidden": true }), runningLabel),
        running
          ? h(Button, { disabled: action.pending, onClick: () => action.run((body) => request("worker_stop", { body }), {}) }, "停止 Worker")
          : h(Button, { disabled: action.pending, onClick: () => action.run((body) => request("worker_start", { body }), {}) }, "启动 Worker"),
        h(Notice, { error: true }, action.error));
    }

    const EXECUTION_EVENT_LIMIT = 10;
    const STEP_OUTPUT_LIMIT = 10;

    function taskExecutionView(execution, limit = EXECUTION_EVENT_LIMIT) {
      const source = execution && typeof execution === "object" ? execution : {};
      const max = Number.isFinite(Number(limit)) ? Math.max(0, Math.floor(Number(limit))) : EXECUTION_EVENT_LIMIT;
      const counts = source.event_types && typeof source.event_types === "object" && !Array.isArray(source.event_types)
        ? source.event_types : {};
      const types = Object.keys(counts)
        .filter((key) => key.trim() && Number.isFinite(Number(counts[key])) && Number(counts[key]) > 0)
        .map((key) => ({ type: key.trim(), count: Math.floor(Number(counts[key])) }))
        .sort((left, right) => right.count - left.count || left.type.localeCompare(right.type));
      const rawEvents = Array.isArray(source.events) ? source.events : [];
      const visible = max ? rawEvents.slice(-max) : [];
      const start = rawEvents.length - visible.length;
      const events = visible.map((item, offset) => {
        const record = item && typeof item === "object" ? item : {};
        const rawIndex = Number(record.index);
        const index = Number.isFinite(rawIndex) && rawIndex >= 0 ? Math.floor(rawIndex) : start + offset;
        const summary = typeof record.summary === "string" && record.summary.trim()
          ? record.summary.trim()
          : record.event && typeof record.event === "object" && typeof record.event.type === "string" && record.event.type.trim()
            ? record.event.type.trim() : "unknown";
        return { index, summary };
      });
      const eventCount = Math.max(rawEvents.length,
        Number.isFinite(Number(source.event_count)) ? Math.max(0, Math.floor(Number(source.event_count))) : 0);
      return {
        found: source.found === true,
        attemptId: typeof source.attempt_id === "string" ? source.attempt_id : "",
        eventCount,
        toolCalls: Number.isFinite(Number(source.tool_calls)) ? Math.max(0, Math.floor(Number(source.tool_calls))) : 0,
        types,
        events,
        remaining: Math.max(0, eventCount - events.length),
        stderrTail: typeof source.stderr_tail === "string" ? source.stderr_tail : "",
        truncated: source.truncated === true,
      };
    }

    function stepChangeView(changes, keys, limit) {
      const source = changes && typeof changes === "object" ? changes : {};
      const raw = keys.reduce((found, key) => found || (Array.isArray(source[key]) ? source[key] : null), null) || [];
      const paths = [];
      const seen = new Set();
      raw.forEach((item) => {
        if (typeof item !== "string") return;
        const path = item.trim();
        if (!path || seen.has(path)) return;
        seen.add(path);
        paths.push(path);
      });
      const counts = source.counts && typeof source.counts === "object" ? source.counts : {};
      let total = paths.length;
      keys.forEach((key) => {
        const value = Number(counts[key]);
        if (Number.isFinite(value) && value >= 0) total = Math.max(total, Math.floor(value));
      });
      return {
        paths: paths.slice(0, limit),
        total,
        remaining: Math.max(0, total - Math.min(paths.length, limit)),
      };
    }

    // 中间产物只消费 API 返回的 step.files / step.changes / step.artifact /
    // step.deliverables 快照；不读取本地文件内容，敏感字段沿用 API 脱敏结果。
    function stepArtifactView(step, limit = STEP_OUTPUT_LIMIT) {
      const source = step && typeof step === "object" ? step : {};
      const max = Number.isFinite(Number(limit)) ? Math.max(0, Math.floor(Number(limit))) : STEP_OUTPUT_LIMIT;
      const files = (Array.isArray(source.files) ? source.files : [])
        .filter((item) => item && typeof item === "object"
          && typeof item.path === "string" && item.path.trim())
        .map((item) => ({
          path: item.path.trim(),
          size: Number.isFinite(Number(item.size)) && Number(item.size) > 0
            ? Math.floor(Number(item.size)) : 0,
        }));
      const changes = source.changes && typeof source.changes === "object" ? source.changes : {};
      return {
        files: files.slice(0, max),
        filesTotal: files.length,
        filesRemaining: Math.max(0, files.length - max),
        changes: {
          added: stepChangeView(changes, ["added", "created"], max),
          modified: stepChangeView(changes, ["modified", "changed"], max),
          deleted: stepChangeView(changes, ["deleted", "removed"], max),
        },
        artifact: typeof source.artifact === "string" ? source.artifact : "",
        deliverables: (Array.isArray(source.deliverables) ? source.deliverables : [])
          .map((item) => typeof item === "string" ? item.trim() : "")
          .filter(Boolean),
      };
    }

    function TaskDetail({ taskId, stamp, close, refresh, openPipeline, reviewStatus, panelRef, returnFocus }) {
      const [task, setTask] = useState(null);
      const [error, setError] = useState("");
      const [tier, setTier] = useState("mid");
      const [previewPath, setPreviewPath] = useState("");
      const action = useAction(refresh);
      const narrow = useNarrowPanel(panelRef);
      useModalFocus(panelRef, narrow, {
        onClose: close,
        pending: action.pending,
        initialFocus: ".tbc-sectionhead button",
        returnFocus,
        // Escape keeps its existing rule: never close from a typing control.
        handleEscape: false,
      });
      const currentTier = task?.tier || task?.queue || "mid";
      useEffect(() => { if (task?.tier || task?.queue) setTier(task.tier || task.queue); }, [task?.id, task?.tier, task?.queue]);
      useEffect(() => { setPreviewPath(""); }, [taskId]);
      useEffect(() => {
        const controller = new AbortController();
        request("task", { id: taskId, signal: controller.signal }).then((next) => {
          if (!controller.signal.aborted) { setTask(next); setError(""); }
        }, (failure) => { if (!controller.signal.aborted) setError(failure.message); });
        return () => controller.abort();
      }, [taskId, stamp]);
      const acceptance = task?.acceptance;
      const acceptanceLabel = task?.pipeline_id ? "流水线验收" : "验收";
      const acceptanceState = acceptance?.status;
      const acceptanceText = acceptanceState === "done" ? "验收通过"
        : acceptanceState === "rejected" ? "验收不通过"
          : LABELS[acceptanceState] || acceptanceState || "未知";
      const step = task?.step;
      const execution = taskExecutionView(task?.execution);
      const artifacts = stepArtifactView(step);
      const changeKinds = [["added", "新增", "+"], ["modified", "修改", "~"], ["deleted", "删除", "-"]];
      return h("aside", { className: "tbc-panel tbc-taskdetail", role: narrow ? "dialog" : "region",
        "aria-label": "任务详情", "aria-labelledby": "tbc-taskdetail-title",
        "aria-modal": narrow ? true : undefined, "data-modal": narrow ? "true" : "false",
        "data-refresh-keep": true, ref: panelRef, tabIndex: -1,
        onKeyDown: (event) => {
          if (event.defaultPrevented) return;
          if (event.key !== "Escape" || queueTypingTarget(event.target)) return;
          event.preventDefault();
          event.stopPropagation();
          if (action.pending) return;
          close();
        } },
        h("div", { className: "tbc-sectionhead" }, h("h2", { id: "tbc-taskdetail-title" }, task?.title || "任务详情"),
          h(Button, { onClick: close, "aria-label": "关闭任务详情" }, "关闭")),
        h("div", { className: "tbc-taskbody" },
          h("div", { className: "tbc-rowmeta" }, h("span", { className: "tbc-id" }, taskId),
            task && h("small", null, "执行状态"), task && h(Status, { state: task.status })),
          (acceptance || reviewStatus) && h("div", { className: "tbc-rowmeta", "aria-label": acceptanceLabel + "状态" },
            h("small", null, reviewStatus ? "AI 复核" : acceptanceLabel),
            reviewStatus ? h(Status, { state: reviewStatus })
              : h("span", { className: "tbc-status", "data-state": acceptanceState }, acceptanceText)),
          h(Notice, { error: true }, error || action.error),
          acceptanceState === "rejected" && h(Notice, { error: true },
            (allowedStepFailed(step) ? "原验收未通过（不阻塞流水线）：" : "原验收阻塞：")
              + (acceptance.error || "验收未提供具体原因")),
          task ? h(React.Fragment, null,
            h(Data, { label: "Agent 结果", value: task.result }),
            step && h("section", { className: "tbc-taskexecution", "aria-label": "执行情况" },
              h("h3", null, "执行情况"),
              step.allow_failure && h("p", { className: "tbc-taskempty" }, "此步骤允许失败，失败后其他步骤可继续。"),
              execution.found
                ? h(React.Fragment, null,
                  h("div", { className: "tbc-stepdata" },
                    h(Data, { label: "事件类型", value: execution.types.length
                      ? execution.types.map((item) => item.type + " " + item.count).join(" · ") : "无" }),
                    h(Data, { label: "工具调用", value: execution.toolCalls }),
                    h(Data, { label: "事件数", value: execution.eventCount }),
                    execution.attemptId && h(Data, { label: "执行尝试", value: execution.attemptId })),
                  h("div", { className: "tbc-taskevents" },
                    h("strong", null, "最近事件"),
                    execution.events.length
                      ? h("ol", { className: "tbc-taskeventlist", "aria-label": "最近事件" },
                        execution.events.map((item) => h("li", { key: item.index, className: "tbc-taskevent" },
                          h("span", { className: "tbc-taskeventindex" }, "#" + item.index),
                          h("span", { className: "tbc-taskeventtext" }, item.summary))))
                      : h("small", { className: "tbc-taskempty" }, "没有事件记录"),
                    execution.remaining > 0 && h("small", { className: "tbc-convomore" },
                      "仅显示最近 " + execution.events.length + " 条，另有 " + execution.remaining + " 条未显示")),
                  h(Data, { label: "stderr_tail", value: execution.stderrTail || "无" }),
                  execution.truncated && h("small", { className: "tbc-convomore" }, "日志已截断"))
                : h("p", { className: "tbc-taskempty tbc-tasknoexec" }, "没有执行日志")),
            step && h("section", { className: "tbc-taskartifacts", "aria-label": "中间产物" },
              h("h3", null, "中间产物"),
              h("div", { className: "tbc-stepdata" },
                h(Data, { label: "产物", value: artifacts.artifact }),
                h("div", { className: "tbc-data", "aria-label": "交付物" },
                  h("span", null, "交付物"),
                  artifacts.deliverables.length
                    ? h("div", { className: "tbc-filelinks" }, artifacts.deliverables.map((path) => h(FileLink, {
                      key: path, path, onClick: () => setPreviewPath(path),
                    })))
                    : h("pre", null, "未声明"))),
              h("div", { className: "tbc-taskfiles" },
                h("strong", null, "文件"),
                artifacts.files.length
                  ? h("ul", { className: "tbc-convofiles", "aria-label": "中间产物文件" },
                    artifacts.files.map((file, index) => h("li", { key: index + "-" + file.path, className: "tbc-convofile" },
                      h(FileLink, { path: file.path, onClick: () => setPreviewPath(file.path) }),
                      h("small", { className: "tbc-convofilesize" }, file.size + " B"))))
                  : h("small", { className: "tbc-taskempty" }, "未记录文件"),
                artifacts.filesRemaining > 0 && h("small", { className: "tbc-convomore" },
                  "还有 " + artifacts.filesRemaining + " 个文件未显示")),
              h("div", { className: "tbc-taskchanges" },
                h("strong", null, "工作区变化"),
                changeKinds.map(([key, label, prefix]) => {
                  const change = artifacts.changes[key];
                  return h("div", { key, className: "tbc-taskchange", "data-kind": key },
                    h("strong", null, prefix + " " + label + " " + change.total),
                    change.paths.length
                      ? h("ul", { className: "tbc-taskeventlist", "aria-label": label + "路径" },
                        change.paths.map((path) => h("li", { key: path, className: "tbc-taskpath" }, path)))
                      : h("small", { className: "tbc-taskempty" }, "无"),
                    change.remaining > 0 && h("small", { className: "tbc-convomore" },
                      "还有 " + change.remaining + " 个未显示"));
                }))),
            h("div", { className: "tbc-actions" },
              task.pipeline_id && h(Button, { onClick: () => openPipeline(task.pipeline_id) }, "打开关联流水线 →"),
              !DONE.has(task.status) && h(Button, { disabled: action.pending, onClick: () => {
                if (window.confirm("取消任务「" + task.title + "」？")) action.run((body) => request("cancel", { body }), { id: taskId }, (next) => setTask(next?.task || next));
              } }, "取消任务"),
              DONE.has(task.status) && reviewStatus !== "reviewing" && h(React.Fragment, null,
                h("select", { "aria-label": "重试使用的模型", value: tier, onChange: (e) => setTier(e.target.value) },
                  TIERS.map((item) => h("option", { key: item, value: item }, QUEUES[item] + " · " + TIER_HINT[item]))),
                h(Button, { disabled: action.pending, onClick: () => action.run(
                  (body) => request("task_retry", { body }),
                  { id: taskId, tier },
                  setTask,
                ) }, tier === currentTier ? "重新执行" : "换模型重试"))),
            h("div", { className: "tbc-stepdata" },
              h(Data, { label: "执行器", value: task.executor ? TASK_EXECUTORS[task.executor] || task.executor : null }),
              h(Data, { label: "工作目录", value: task.workspace }), h(Data, { label: "产物", value: task.artifact }),
              h(Data, { label: "开始时间", value: task.started_at ? formatExact(task.started_at) : null }),
              h(Data, { label: "结束时间", value: task.finished_at ? formatExact(task.finished_at) : null }),
              h(Data, { label: "执行时长", value: taskDuration(task) || null }),
              h(Data, { label: "执行错误", value: task.error !== acceptance?.error ? task.error : null })),
            h("details", null, h("summary", null, "执行信息"),
              h(Data, { label: "任务说明", value: task.prompt }))) :
            !error && h(Empty, null, "正在读取任务…")),
        previewPath && h(FilePreview, {
          taskId,
          path: previewPath,
          close: () => setPreviewPath(""),
        }));
    }

    function ManualTask({ data, refresh, select }) {
      const action = useAction(refresh);
      const [visible, setVisible] = useState(false);
      const [wsValue, setWsValue] = useState(rememberedWorkspace);
      const [customWs, setCustomWs] = useState(false);
      const panel = useRef(null);
      useModalFocus(panel, visible, {
        onClose: () => setVisible(false),
        pending: action.pending,
        initialFocus: "input[name=title]",
      });
      const known = useMemo(() => collectKnownWorkspaces(data, loadSavedWorkspaces()), [data?.plans, data?.pipelines, data?.workspaces, visible]);
      const useCustomWs = customWs || !known.length || (Boolean(wsValue.trim()) && !known.includes(wsValue.trim()));
      function submit(event) {
        event.preventDefault();
        const fields = Object.fromEntries(new FormData(event.currentTarget));
        if (!(fields.accept_command || "").trim()) delete fields.accept_command;
        const payload = { ...fields, manual: event.nativeEvent.submitter?.value !== "auto" };
        action.run((body) => request("enqueue", { body }), payload, (created) => {
          rememberWorkspace(fields.workspace);
          select(created.id || created.task_id);
          setVisible(false);
        });
      }
      return h(React.Fragment, null,
        h(Button, { onClick: () => setVisible(!visible), "aria-expanded": visible, title: "可手动交接或自动执行" }, "新建任务"),
        visible && h("div", { className: "tbc-shade", onClick: (e) => { if (e.target === e.currentTarget && !action.pending) setVisible(false); } },
          h("form", { className: "tbc-dialog tbc-panel", ref: panel, tabIndex: -1,
            role: "dialog", "aria-modal": true, "aria-label": "新建任务", "aria-labelledby": "tbc-newtask-title", onSubmit: submit },
            h("h2", { id: "tbc-newtask-title" }, "新建任务"),
            h(Field, { label: "执行器" }, h("select", { name: "executor", defaultValue: "dsh" },
              Object.entries(TASK_EXECUTORS).map(([value, label]) => h("option", { value, key: value }, label)))),
            h(Field, { label: "模型档位" }, h("select", { name: "tier", defaultValue: "mid" }, TIERS.map((tier) => h("option", { value: tier, key: tier }, QUEUES[tier] + " · " + TIER_HINT[tier])))),
            h(Field, { label: "标题" }, h("input", { name: "title", required: true })),
            h(Field, { label: "工作目录" },
              useCustomWs
                ? h("div", { className: "tbc-wsrow" },
                  h("input", { name: "workspace", required: true, value: wsValue,
                    onChange: (e) => setWsValue(e.target.value), placeholder: "输入项目绝对路径" }),
                  known.length > 0 && h(Button, { disabled: action.pending, onClick: () => { setCustomWs(false); setWsValue(known[0]); } }, "从列表选择"))
                : h("select", {
                  name: "workspace", required: true, disabled: action.pending, value: wsValue.trim(),
                  onChange: (e) => {
                    if (e.target.value === "__custom__") { setCustomWs(true); setWsValue(""); }
                    else { setCustomWs(false); setWsValue(e.target.value); }
                  },
                },
                h("option", { value: "" }, "选择工作目录…"),
                known.map((item) => h("option", { key: item, value: item }, workspaceLabel(item) + " — " + item)),
                h("option", { value: "__custom__" }, "＋ 手动输入其他路径…"))),
            h(Field, { label: "任务说明" }, h("textarea", { name: "prompt", maxLength: 4000, required: true })),
            h(Field, { label: "验收命令（可选）" }, h("input", { name: "accept_command" })),
            h(Notice, { error: true }, action.error),
            h("div", { className: "tbc-actions" },
              h(Button, { onClick: () => setVisible(false), disabled: action.pending }, "取消"),
              h(Button, { type: "submit", disabled: action.pending }, "手动交接"),
              h(Button, { type: "submit", value: "auto", primary: true, disabled: action.pending }, "自动执行")))));
    }

    function Queue({ data, refresh, requested, openPipeline }) {
      const all = Array.isArray(data?.tasks) ? data.tasks : [];
      const [initialView] = useState(() => loadQueueView().view);
      const requestedIndex = requested ? all.findIndex((task) => task.id === requested) : -1;
      const [selected, setSelected] = useState(requested || "");
      const [status, setStatus] = useState(requested ? "all" : initialView.status);
      const [query, setQuery] = useState(requested ? "" : initialView.query);
      const [anchor, setAnchor] = useState(requested || initialView.anchor || "");
      const [limit, setLimit] = useState(() => requested
        ? (requestedIndex < 0
          ? Math.max(QUEUE_PAGE, initialView.limit)
          : Math.max(QUEUE_PAGE, Math.min(all.length, Math.ceil((requestedIndex + 1) / QUEUE_PAGE) * QUEUE_PAGE)))
        : initialView.limit);
      const sentinel = useRef(null);
      const root = useRef(null);
      const rows = useRef(Object.create(null));
      const detail = useRef(null);
      const pinned = useRef(requested || "");
      const lastFilter = useRef({ status, query });
      const liveView = useRef(null);
      const pipelines = data?.pipelines || [];
      const reviewStatuses = new Map(pipelines.flatMap((pipeline) => (pipeline.steps || [])
        .map((step) => [step.task_id, step.review_status])));
      const statusOf = (task) => reviewStatuses.get(task.id) === "reviewing" ? "reviewing" : task.status;
      const tasks = filterQueueTasks(all, status, query, statusOf);
      const shown = tasks.slice(0, limit);
      const activeId = shown.some((task) => task.id === anchor) ? anchor : (shown[0]?.id || "");
      const rest = tasks.length - shown.length;
      const totals = countStates(all, statusOf);
      const selectedTask = all.find((task) => task.id === selected);
      const selectedPipeline = selected && pipelines.find((pipeline) =>
        selectedTask ? pipeline.id === selectedTask.pipeline_id : pipeline.steps?.some((step) => step.task_id === selected));
      const stamp = (selectedTask?.updated_at || "") + "|" + (selectedPipeline?.updated_at || "");
      liveView.current = {
        status, query, limit, anchor,
        scrollTop: liveView.current?.scrollTop ?? initialView.scrollTop,
      };
      useEffect(() => {
        const previous = lastFilter.current;
        if (previous.status === status && previous.query === query) return;
        lastFilter.current = { status, query };
        setLimit(QUEUE_PAGE);
      }, [status, query]);
      useEffect(() => {
        const ids = shown.map((task) => task.id);
        if (pinned.current && ids.includes(pinned.current)) pinned.current = "";
        setSelected((current) => {
          if (!current || ids.includes(current) || current === pinned.current) return current;
          return "";
        });
        setAnchor((current) => {
          if (ids.includes(current)) return current;
          if (selected && ids.includes(selected)) return selected;
          return ids[0] || "";
        });
      }, [status, query, shown.length]);
      useEffect(() => {
        if (!requested) return;
        const index = tasks.findIndex((task) => task.id === requested);
        if (index < limit) return;
        setLimit(Math.max(QUEUE_PAGE, Math.min(tasks.length, Math.ceil((index + 1) / QUEUE_PAGE) * QUEUE_PAGE)));
      }, [requested, tasks.length, limit]);
      useEffect(() => {
        if (rest <= 0 || !sentinel.current) return;
        if (typeof IntersectionObserver !== "function") return;
        const observer = new IntersectionObserver((entries) => {
          if (entries.some((entry) => entry.isIntersecting)) {
            setLimit((value) => Math.min(value + QUEUE_PAGE, tasks.length));
          }
        }, { rootMargin: "200px 0px" });
        observer.observe(sentinel.current);
        return () => observer.disconnect();
      }, [rest, limit, tasks.length]);
      useEffect(() => {
        saveQueueView(liveView.current);
      }, [status, query, limit, anchor]);
      useEffect(() => {
        if (requested || !initialView.scrollTop) return;
        const scroller = root.current?.closest?.(".tbc-content");
        if (!scroller) return;
        const frame = window.requestAnimationFrame(() => { scroller.scrollTop = initialView.scrollTop; });
        return () => window.cancelAnimationFrame(frame);
      }, []);
      useEffect(() => {
        const scroller = root.current?.closest?.(".tbc-content");
        if (!scroller) return;
        let timer = 0;
        const readScroll = () => {
          const top = Number(scroller.scrollTop);
          if (liveView.current) liveView.current.scrollTop = Number.isFinite(top) && top > 0 ? top : 0;
        };
        const onScroll = () => {
          readScroll();
          window.clearTimeout(timer);
          timer = window.setTimeout(() => {
            if (liveView.current) saveQueueView(liveView.current);
          }, 150);
        };
        scroller.addEventListener("scroll", onScroll, { passive: true });
        return () => {
          scroller.removeEventListener("scroll", onScroll);
          window.clearTimeout(timer);
          readScroll();
          if (liveView.current) saveQueueView(liveView.current);
        };
      }, []);
      function focusRow(id) {
        const target = rows.current[id] || rows.current[shown[0]?.id];
        if (target && typeof target.focus === "function") target.focus();
      }
      function select(id) {
        pinned.current = id || "";
        setSelected(id);
        setAnchor(id);
      }
      function openDetail(id, focusPanel) {
        pinned.current = "";
        setSelected(id);
        setAnchor(id);
        if (!focusPanel) return;
        setTimeout(() => {
          const panel = detail.current;
          const target = panel?.querySelector(".tbc-sectionhead button") || panel;
          if (target && typeof target.focus === "function") target.focus();
        }, 0);
      }
      function closeDetail() {
        const id = selected || anchor;
        pinned.current = "";
        setSelected("");
        if (id) setAnchor(id);
        setTimeout(() => focusRow(id), 0);
      }
      function handleListKeys(event) {
        const row = event.target?.closest?.("[data-task-id]");
        const targetId = row?.getAttribute("data-task-id") || anchor;
        const ids = shown.map((task) => task.id);
        const result = queueKeyAction(event, ids.indexOf(targetId), ids.length, !!selected);
        if (result.action === "ignore" || result.action === "none") return;
        if (result.action === "move") {
          event.preventDefault();
          const id = ids[result.index];
          setAnchor(id);
          focusRow(id);
          return;
        }
        if (result.action === "open") {
          event.preventDefault();
          openDetail(ids[result.index], true);
          return;
        }
        if (result.action === "close") {
          event.preventDefault();
          event.stopPropagation();
          closeDetail();
        }
      }
      function applyFilter(value) {
        pinned.current = "";
        setStatus(value);
      }
      function updateQuery(value) {
        pinned.current = "";
        setQuery(value);
      }
      return h("section", { className: "tbc-page tbc-queue-page", ref: root },
        h(PageHeading, { title: "任务队列" }, h("div", { className: "tbc-actions" }, h(ManualTask, { data, refresh, select }))),
        h("div", { className: "tbc-qstats", role: "group", "aria-label": "任务状态总览" },
          [["pending", "排队中"], ["running", "执行中"], ["reviewing", "验收中"], ["needs_input", "待回答"], ["input_blocked", "输入阻塞"], ["done", "已完成"], ["failed", "失败"]].map(([state, label]) =>
            h("div", { key: state, className: "tbc-qstat", "data-state": state },
              h("b", null, totals[state] ?? 0), h("span", null, label)))),
        h("div", { className: "tbc-queuebar" },
          h("div", { className: "tbc-filters", role: "group", "aria-label": "任务状态筛选" },
            [["all", "全部"], ["active", "进行中"], ["reviewing", "验收中"], ["needs_input", "待回答"], ["input_blocked", "输入阻塞"], ["done", "已完成"], ["failed", "失败"], ["canceled", "已取消"]].map(([id, title]) =>
              h(Button, { key: id, "aria-pressed": status === id, onClick: () => applyFilter(id) }, title))),
          h("input", { "aria-label": "搜索任务", placeholder: "搜索任务名称或 ID", value: query,
            onChange: (e) => updateQuery(e.target.value) })),
        h("div", { className: "tbc-queuegrid" },
          h("div", { className: "tbc-panel tbc-queuepanel" },
            h("div", { className: "tbc-qhead" },
              h("div", null, h("h2", null, "单队列任务"), h("small", null, "单 Worker 按到达顺序认领 · 档位只决定模型")),
              h("div", { className: "tbc-actions" },
                h(WorkerSwitch, { worker: data?.worker, refresh }),
                h("span", { className: "tbc-count", title: "当前筛选结果" }, tasks.length))),
            h("div", { className: "tbc-tasklist", role: "listbox", "aria-label": "任务列表",
              tabIndex: shown.length ? -1 : 0, onKeyDown: handleListKeys }, shown.length ? shown.map((task) =>
              h("button", { key: task.id, type: "button", className: "tbc-taskrow", "data-state": statusOf(task),
                "data-task-id": task.id, "data-active": task.id === activeId,
                "aria-selected": task.id === activeId, "aria-pressed": selected === task.id,
                tabIndex: task.id === activeId ? 0 : -1, title: task.id,
                ref: (node) => { if (node) rows.current[task.id] = node; else delete rows.current[task.id]; },
                onFocus: () => setAnchor(task.id), onClick: () => select(task.id) },
              h("strong", null, task.title), h("span", { className: "tbc-rowmeta" },
                h("span", { className: "tbc-rowtags" },
                  h("small", { className: "tbc-tag", "data-tier": task.tier || task.queue }, QUEUES[task.tier || task.queue] || task.tier || task.queue),
                  h(Status, { state: reviewStatuses.get(task.id) || task.status }),
                  taskDuration(task) && h("small", { className: "tbc-duration", title: "执行时长（开始 " + formatExact(task.started_at) + "）" }, taskDuration(task))),
                h("time", { title: taskTimingTitle(task) }, formatDate(task.started_at || task.created_at || task.updated_at))))) :
              h(Empty, null, query.trim() || status !== "all" ? "没有符合条件的任务" : "队列为空。新建手动任务，或从首页创建流水线。")),
            rest > 0
              ? h("div", { className: "tbc-loadmore", ref: sentinel },
                h("span", null, "继续向下滚动自动加载 · 剩余 " + rest + " 条"),
                h(Button, { onClick: () => setLimit((value) => value + QUEUE_PAGE) }, "加载更多"))
              : tasks.length > 0 && h("p", { className: "tbc-loadend" }, "已显示全部 " + tasks.length + " 条")),
          selected ? h(TaskDetail, { key: selected, taskId: selected, stamp, reviewStatus: reviewStatuses.get(selected), close: closeDetail, refresh, openPipeline, panelRef: detail, returnFocus: () => rows.current[selected] }) :
            h("aside", { className: "tbc-panel tbc-qplaceholder", "aria-label": "任务详情" },
              h("strong", null, "选择一条任务"),
              h("small", null, "点击左侧任意任务，查看产物、结果和执行记录。"))));
    }

    function Config({ data, refresh }) {
      const tierConfig = data?.tiers || data?.workers || {};
      const [tab, setTab] = useState("dsh");
      const [forms, setForms] = useState(() => allWorkerForms(tierConfig));
      const [claudeBaseline, setClaudeBaseline] = useState(() => allClaudeForms(data?.config?.claude_cli));
      const [claude, setClaude] = useState(claudeBaseline);
      const [routes, setRoutes] = useState([]);
      const [catalogError, setCatalogError] = useState("");
      const [saved, setSaved] = useState("");
      const [busyCatalog, setBusyCatalog] = useState(true);
      const [catalogRevision, reloadCatalog] = useState(0);
      const action = useAction(refresh);
      useEffect(() => {
        const controller = new AbortController();
        setBusyCatalog(true);
        request("models", { signal: controller.signal }).then((catalog) => {
          if (controller.signal.aborted) return;
          setRoutes(catalog.routes || []);
          setCatalogError((catalog.errors || []).map((item) => [item.provider, item.message].filter(Boolean).join(" / ")).join("；"));
          setBusyCatalog(false);
        }, (failure) => {
          if (!controller.signal.aborted) { setCatalogError(failure.message); setBusyCatalog(false); }
        });
        return () => controller.abort();
      }, [catalogRevision]);
      function update(tier, values) {
        setForms((current) => ({ ...current, [tier]: { ...current[tier], ...values } }));
        setSaved("");
      }
      function save(event) {
        event.preventDefault();
        const tiers = Object.fromEntries(TIERS
          .filter((tier) => JSON.stringify(workerForm(forms[tier])) !== JSON.stringify(workerForm(tierConfig?.[tier])))
          .map((tier) => [tier, workerForm(forms[tier])]));
        if (!Object.keys(tiers).length) return;
        for (const worker of Object.values(tiers)) {
          worker.dsh_timeout_seconds = Number(worker.dsh_timeout_seconds || 0);
          worker.dsh_home = worker.dsh_home.trim();
          worker.dsh_profile = worker.dsh_profile.trim();
          worker.model = worker.model.trim();
          worker.dsh_provider = worker.model ? worker.dsh_provider.trim() : "";
          worker.proxy_url = worker.proxy_url.trim();
        }
        action.run((body) => request("save_setup", { body }), { tiers }, (result) => {
          setForms(allWorkerForms(result.tiers || result.workers || {}));
          setSaved("dsh");
        });
      }
      function updateClaude(tier, values) {
        setClaude((current) => ({ ...current, [tier]: { ...current[tier], ...values } }));
        setSaved("");
      }
      function saveClaude(event) {
        event.preventDefault();
        const tiers = Object.fromEntries(changedClaudeTiers.map((tier) => [tier, claudeForm(tier, claude[tier])]));
        if (!Object.keys(tiers).length) return;
        action.run((body) => request("config_save", { body }), { executor: "claude_cli", tiers }, (result) => {
          const savedForms = allClaudeForms(result.claude_cli);
          setClaudeBaseline(savedForms);
          setClaude(savedForms);
          setSaved("claude");
        });
      }
      const noModels = !routes.some((route) => route.models?.length);
      const changed = TIERS.some((tier) => JSON.stringify(workerForm(forms[tier])) !== JSON.stringify(workerForm(tierConfig?.[tier])));
      const changedClaudeTiers = TIERS.filter((tier) => JSON.stringify(claudeForm(tier, claude[tier])) !== JSON.stringify(claudeBaseline[tier]));
      const key = (provider, model) => JSON.stringify([provider, model]);
      const tabs = h("div", { className: "tbc-filters tbc-configtabs", role: "tablist", "aria-label": "执行器配置" },
        h(Button, { role: "tab", "aria-selected": tab === "dsh", "aria-pressed": tab === "dsh",
          onClick: () => { setTab("dsh"); setSaved(""); action.clearError(); } }, "DSH"),
        h(Button, { role: "tab", "aria-selected": tab === "claude_cli", "aria-pressed": tab === "claude_cli",
          onClick: () => { setTab("claude_cli"); setSaved(""); action.clearError(); } }, "Claude Code CLI"));
      function proxyFields(settings, updateSettings) {
        return [
          h("div", { key: "proxy-toggle", className: "tbc-checks" },
            h("label", null,
              h("input", { type: "checkbox", checked: settings.use_proxy,
                onChange: (e) => updateSettings({ use_proxy: e.target.checked }) }),
              "使用代理")),
          settings.use_proxy && h(Field, { key: "proxy-url", label: "代理地址" },
            h("input", { value: settings.proxy_url, placeholder: "留空读取当前系统代理",
              onChange: (e) => updateSettings({ proxy_url: e.target.value }) })),
        ];
      }
      const dshForm = h("form", { className: "tbc-configform", onSubmit: save },
        TIERS.map((tier) => {
          const worker = forms[tier];
          const value = worker.model ? key(worker.dsh_provider, worker.model) : "";
          const known = routes.some((route) => route.provider === worker.dsh_provider && route.models?.some((model) => model.id === worker.model));
          return h("section", { key: tier, className: "tbc-panel tbc-configrow", "data-tier": tier },
            h("div", { className: "tbc-configlabel" }, h("h2", null, QUEUES[tier]), h("small", null, TIER_HINT[tier])),
            h("div", { className: "tbc-configfields" },
              h(Field, { label: "模型" }, h("select", { value, onChange: (e) => {
                const [dsh_provider, model] = e.target.value ? JSON.parse(e.target.value) : ["", ""];
                update(tier, { dsh_provider, model });
              } },
              h("option", { value: "" }, "跟随 Profile 默认模型"),
              value && !known && h("option", { value }, worker.dsh_provider + " / " + worker.model),
              routes.filter((route) => route.models?.length).map((route) => h("optgroup", { key: route.provider, label: route.provider },
                route.models.map((model) => h("option", { key: model.id, value: key(route.provider, model.id) }, model.name || model.id)))))),
              h(Field, { label: "DSH Profile" }, h("input", { placeholder: "headless", value: worker.dsh_profile, onChange: (e) => update(tier, { dsh_profile: e.target.value }) })),
              proxyFields(worker, (settings) => update(tier, settings)),
              h("details", { className: "tbc-wide" }, h("summary", null, "高级设置"),
                h("div", { className: "tbc-configfields" },
                  h(Field, { label: "DSH_HOME" }, h("input", { value: worker.dsh_home, onChange: (e) => update(tier, { dsh_home: e.target.value }) })),
                  h(Field, { label: "超时（秒，0 为不限时）" }, h("input", { type: "number", min: 0, value: worker.dsh_timeout_seconds, onChange: (e) => update(tier, { dsh_timeout_seconds: e.target.value }) })),
                  h(Field, { label: "Provider ID" }, h("input", { value: worker.dsh_provider, onChange: (e) => update(tier, { dsh_provider: e.target.value }) })),
                  h(Field, { label: "Model ID" }, h("input", { value: worker.model, onChange: (e) => update(tier, { model: e.target.value }) }))))));
        }),
        h("div", { className: "tbc-configfoot" },
          h("div", null, h(Notice, { error: true }, action.error),
            saved === "dsh" ? h(Notice, null, "配置已保存。新启动的模型调用将读取新配置。") :
              noModels && !busyCatalog && h("small", null, "模型目录为空，可在高级设置输入 Provider ID 和 Model ID。")),
          h(Button, { type: "submit", primary: true, disabled: action.pending || !changed }, action.pending ? "保存中…" : "保存配置")));
      const claudeFormView = h("form", { className: "tbc-configform", onSubmit: saveClaude },
        h("datalist", { id: "tbc-claude-models" }, ["opus", "sonnet", "haiku"].map((model) =>
          h("option", { key: model, value: model }))),
        TIERS.map((tier) => {
          const settings = claude[tier];
          return h("section", { key: tier, className: "tbc-panel tbc-configrow", "data-tier": tier },
            h("div", { className: "tbc-configlabel" },
              h("h2", null, QUEUES[tier]),
              h("small", null, TIER_HINT[tier] + " · 默认 " + CLAUDE_MODELS[tier])),
            h("div", { className: "tbc-configfields" },
              h(Field, { label: "模型" }, h("input", { required: true, list: "tbc-claude-models",
                placeholder: CLAUDE_MODELS[tier], value: settings.model,
                onChange: (e) => updateClaude(tier, { model: e.target.value }) })),
              h(Field, { label: "Reasoning Effort" }, h("select", { value: settings.reasoning_effort,
                onChange: (e) => updateClaude(tier, { reasoning_effort: e.target.value }) },
              REASONING_EFFORTS.map(([value, label]) => h("option", { key: value || "default", value }, label)))),
              proxyFields(settings, (values) => updateClaude(tier, values)),
              h(Field, { label: "Claude CLI 路径", wide: true }, h("input", { value: settings.claude_command,
                placeholder: "留空则使用 PATH 中的 claude", onChange: (e) => updateClaude(tier, { claude_command: e.target.value }) }))));
        }),
        h("div", { className: "tbc-configfoot" },
          h("div", null, h(Notice, { error: true }, action.error),
            saved === "claude" ? h(Notice, null, "Claude 配置已保存。新建任务选择 Claude Code CLI 后生效。") :
              h("small", null, "Claude Code CLI 需已安装 claude 命令；命令留空时使用 PATH 中的 claude。")),
          h(Button, { type: "submit", primary: true, disabled: action.pending || !changedClaudeTiers.length }, action.pending ? "保存中…" : "保存 Claude 配置")));
      return h("section", { className: "tbc-page tbc-config" },
        h(PageHeading, { title: "模型配置" },
          tab === "dsh" && h(Button, { disabled: busyCatalog, onClick: () => reloadCatalog((n) => n + 1) }, busyCatalog ? "读取模型中…" : "刷新模型目录")),
        tabs,
        tab === "dsh" && h(Notice, { error: true }, catalogError),
        tab === "dsh" ? dshForm : claudeFormView);
    }

    function App({ initial = "home", close }) {
      const [page, setPage] = useState(initial in PAGES ? initial : "home");
      const [data, setData] = useState(null);
      const [error, setError] = useState("");
      const [loading, setLoading] = useState(false);
      const [pipeline, setPipeline] = useState("");
      const [linkedPipeline, setLinkedPipeline] = useState("");
      const [composeToken, setComposeToken] = useState(0);
      const [task, setTask] = useState("");
      const [filePreview, setFilePreview] = useState(null);
      const [refreshNote, setRefreshNote] = useState({ phase: "idle", text: "" });
      const sequence = useRef(0);
      const latest = useRef(0);
      const inFlight = useRef(null);
      const noteTimer = useRef(0);
      const content = useRef(null);
      const view = useMemo(() => {
        if (!data) return null;
        const tasks = data.tasks || [];
        const pipelines = (data.pipelines || []).map((pipeline) => withReviewStatuses(pipeline, tasks));
        const byId = new Map(pipelines.map((pipeline) => [pipeline.id, pipeline]));
        const plans = (data.plans || []).map((plan) => {
          const pipeline = byId.get(plan.pipeline_id);
          if (!pipeline?.has_active_review) return plan;
          const progress = { ...plan.progress, retryable: false };
          if (pipeline.review_status === "reviewing") {
            Object.assign(progress, { state: "reviewing", attention: [], review_step: null });
          }
          return { ...plan, progress };
        });
        return { ...data, pipelines, plans };
      }, [data]);

      // Take a note of the interactive state before a request starts. Scroll
      // offsets include the page container plus explicit keep containers (chat
      // stream, lists, graph viewport and drawers). The user can keep working
      // while the request is in flight; anything they move is left alone.
      function captureViewContext() {
        const root = content.current;
        if (!root) return null;
        const active = typeof document === "undefined" ? null : document.activeElement;
        const focus = active && active !== root && root.contains(active)
          ? {
            element: active,
            value: typeof active.value === "string" ? active.value : "",
            start: typeof active.selectionStart === "number" ? active.selectionStart : null,
            end: typeof active.selectionEnd === "number" ? active.selectionEnd : null,
            direction: active.selectionDirection || "none",
          }
          : null;
        const snapshot = { root, focus, scrolls: [], touched: false, listeners: [] };
        snapshot.scrolls.push({ element: root, ...refreshScrollOffset(root) });
        root.querySelectorAll("[data-refresh-keep]").forEach((element) => {
          snapshot.scrolls.push({ element, ...refreshScrollOffset(element) });
        });
        const markTouched = () => { snapshot.touched = true; };
        ["wheel", "touchmove", "pointerdown", "keydown"].forEach((type) => {
          root.addEventListener(type, markTouched, { passive: true });
          snapshot.listeners.push([type, markTouched]);
        });
        return snapshot;
      }

      function releaseViewContext(snapshot) {
        if (!snapshot) return;
        snapshot.listeners.forEach(([type, listener]) => {
          snapshot.root.removeEventListener(type, listener);
        });
        snapshot.listeners = [];
      }

      function restoreViewContext(snapshot) {
        if (!snapshot) return;
        if (!snapshot.touched) {
          snapshot.scrolls.forEach((slot) => {
            const element = slot.element;
            if (!element?.isConnected) return;
            element.scrollTop = slot.top;
            element.scrollLeft = slot.left;
          });
        }
        const focus = snapshot.focus;
        if (focus?.element?.isConnected && document.activeElement !== focus.element) {
          const active = document.activeElement;
          const elsewhere = active && active !== document.body;
          const changed = typeof focus.element.value === "string" && focus.element.value !== focus.value;
          // Focus never left the field: the browser/React kept the caret, so
          // moving it back would interrupt the user. Only recover a focus that
          // was actually lost, and only when the user did not type meanwhile.
          if (!elsewhere && !changed) {
            focus.element.focus({ preventScroll: true });
            if (focus.start != null && typeof focus.element.setSelectionRange === "function") {
              try { focus.element.setSelectionRange(focus.start, focus.end, focus.direction); } catch { /* non-text inputs */ }
            }
          }
        }
        releaseViewContext(snapshot);
      }

      function restoreAfterCommit(snapshot) {
        if (!snapshot) return;
        const apply = () => restoreViewContext(snapshot);
        if (typeof window.requestAnimationFrame === "function") window.requestAnimationFrame(apply);
        else window.setTimeout(apply, 0);
      }

      function manualNote(ticket, phase, detail) {
        window.clearTimeout(noteTimer.current);
        noteTimer.current = 0;
        setRefreshNote({ phase, text: refreshFeedback(ticket, phase, detail) });
      }

      const refresh = useCallback(async function refreshOverview(mode) {
        const requestMode = normalizeRefreshMode(mode);
        // Manual refresh supersedes an in-flight background request; polling
        // never interrupts a manual refresh and repeats on its next tick.
        if (requestMode === REFRESH_MODES.background && inFlight.current) return;
        if (requestMode === REFRESH_MODES.manual && inFlight.current?.mode === REFRESH_MODES.manual) return;
        const ticket = nextRefreshTicket(sequence.current, requestMode);
        sequence.current = ticket.seq;
        latest.current = ticket.seq;
        if (inFlight.current) inFlight.current.controller.abort();
        const controller = new AbortController();
        inFlight.current = { ticket, controller };
        const snapshot = captureViewContext();
        if (requestMode === REFRESH_MODES.manual) {
          setLoading(true);
          manualNote(ticket, "pending");
        }
        try {
          const next = await request("overview", { signal: controller.signal });
          if (refreshOutcome(latest.current, ticket, false) !== "fresh") {
            releaseViewContext(snapshot);
            return;
          }
          setData(next);
          setError("");
          restoreAfterCommit(snapshot);
          if (requestMode === REFRESH_MODES.manual) {
            manualNote(ticket, "success", refreshClock(new Date()));
            noteTimer.current = window.setTimeout(() => setRefreshNote({ phase: "idle", text: "" }), 3200);
          } else {
            // A poll that reconnects naturally retires an older manual failure.
            setRefreshNote((note) => note.phase === "failure" ? { phase: "idle", text: "" } : note);
          }
        } catch (failure) {
          if (controller.signal.aborted || failure?.name === "AbortError") {
            releaseViewContext(snapshot);
            return;
          }
          if (refreshOutcome(latest.current, ticket, true) === "stale") {
            releaseViewContext(snapshot);
            return;
          }
          // Keep the last good data on screen; the banner offers a retry. The
          // current focus/scroll is restored around the added banner too.
          setError(failure.message);
          restoreAfterCommit(snapshot);
          if (requestMode === REFRESH_MODES.manual) manualNote(ticket, "failure");
          else setRefreshNote((note) => note.phase === "success" ? { phase: "idle", text: "" } : note);
        } finally {
          if (inFlight.current?.ticket.seq === ticket.seq) inFlight.current = null;
          if (refreshTicketIsCurrent(latest.current, ticket) && requestMode === REFRESH_MODES.manual) setLoading(false);
        }
      }, []);
      useEffect(() => {
        refresh(REFRESH_MODES.background);
        const events = typeof EventSource === "function" && /^https?:$/.test(window.location.protocol)
          ? new EventSource("/api/tb-console/events") : null;
        const refreshVisible = () => { if (!document.hidden) refresh(REFRESH_MODES.background); };
        events?.addEventListener("open", refreshVisible);
        events?.addEventListener("change", refreshVisible);
        let ticks = 0;
        const timer = window.setInterval(() => {
          ticks += 1;
          if (!events || events.readyState !== EventSource.OPEN || ticks % 3 === 0) refreshVisible();
        }, 5500);
        document.addEventListener("visibilitychange", refreshVisible);
        return () => {
          events?.close();
          window.clearInterval(timer);
          window.clearTimeout(noteTimer.current);
          noteTimer.current = 0;
          document.removeEventListener("visibilitychange", refreshVisible);
          if (inFlight.current) inFlight.current.controller.abort();
          inFlight.current = null;
        };
      }, [refresh]);
      useEffect(() => { content.current?.scrollTo(0, 0); setFilePreview(null); }, [page]);
      function openPipeline(id) { setFilePreview(null); setPipeline(id); if (!id) setLinkedPipeline(""); setPage("pipeline"); }
      function openTask(id) { setFilePreview(null); setTask(id); setPage("queue"); }
      return h("div", { className: "tbc" },
        h("header", { className: "tbc-header" },
          h("div", { className: "tbc-brand" }, h("span", { className: "tbc-mark", "aria-hidden": true }, "TB"), h("strong", null, "TB 控制台")),
          h("nav", { className: "tbc-nav", "aria-label": "TB 导航" },
            Object.entries(PAGES).map(([id, label]) => h("button", { type: "button", key: id, "aria-current": page === id ? "page" : undefined,
              onClick: () => setPage(id) }, label))),
          h("div", { className: "tbc-tools" },
            h("span", { className: "tbc-linkstate", "data-online": !error && !!data }, error ? "连接异常" : data ? "已连接" : "连接中"),
            refreshNote.text && h("span", { className: "tbc-refreshstate", "data-phase": refreshNote.phase,
              role: "status", "aria-live": "polite", "aria-atomic": "true" },
            refreshNote.phase === "pending" && h("i", { className: "tbc-spinner", "aria-hidden": true }),
            h("span", null, refreshNote.text)),
            h(Button, { "aria-label": "刷新控制台", title: "刷新控制台", "aria-busy": loading || undefined,
              disabled: loading, onClick: () => refresh(REFRESH_MODES.manual) }, "↻"),
            close && h(Button, { "aria-label": "返回 DSH 对话", title: "返回 DSH 对话", onClick: close }, "×"))),
        h("div", { className: "tbc-content", ref: content },
          error && h("div", { className: "tbc-banner" }, h(Notice, { error: true }, error),
            h(Button, { onClick: () => refresh(REFRESH_MODES.manual) }, "重试")),
          !data && !error && h(Empty, null, "正在读取 TB 数据…"),
          view && h(React.Fragment, null,
            h("div", { hidden: page !== "home", className: "tbc-homehost" }, h(Home, { data: view, refresh, openPipeline, composeToken, onActive: (plan) => setLinkedPipeline(plan?.pipeline_id || "") })),
            page === "pipeline" && h(Pipeline, { data: view, refresh, requested: pipeline || linkedPipeline, openPipeline, openTask, openFile: setFilePreview, goHome: () => { setComposeToken((current) => current + 1); setPage("home"); } }),
            page === "queue" && h(Queue, { key: task, data: view, refresh, requested: task, openPipeline }),
            page === "config" && h(Config, { data: view, refresh }))),
        filePreview && h(FilePreview, {
          taskId: filePreview.taskId,
          path: filePreview.path,
          hostArtifact: filePreview.hostArtifact,
          close: () => setFilePreview(null),
        }));
    }

    function ConsolePanel() {
      return h(App, { embedded: true, close: () => ctx.layout.selectPanel(null) });
    }
    function SidebarIcon() {
      return h("span", { className: "tbc-mark tbc-navmark", "aria-hidden": true }, "TB");
    }
    function ConsoleOverlay() {
      const [page, setPage] = useState(null);
      useEffect(() => {
        const open = (event) => { const requested = event.detail?.page; setPage(({ brain: "home", setup: "config" })[requested] || requested || "home"); };
        const close = () => setPage(null);
        window.addEventListener("tb-console:open", open);
        window.addEventListener("tb-console:close", close);
        return () => { window.removeEventListener("tb-console:open", open); window.removeEventListener("tb-console:close", close); };
      }, []);
      return page && h("div", { className: "tbc-overlay" }, h(App, { key: page, initial: page, close: () => setPage(null) }));
    }
    function installSlots() {
      const main = ctx.slots.inject("main", () => ctx.slots.register({ name: "main", key: "tb-console", label: () => "TB / 控制台" }, ConsolePanel));
      const sidebar = ctx.slots.inject("sidebar.panellist", () => ctx.slots.register({ name: "sidebar.panellist", id: "tb-console", order: 40, label: () => "TB / 控制台" }, SidebarIcon));
      const overlay = ctx.slots.inject("shell.overlay", () => ctx.slots.register({ name: "shell.overlay", id: "tb-console-overlay", order: 40 }, ConsoleOverlay));
      return () => { main?.(); sidebar?.(); overlay?.(); };
    }
    if (typeof ctx.effect === "function") return ctx.effect(installSlots, "dsh-tb-console: slots");
    return installSlots();
  }

  window.__ModuleLoader__.load({
    id: "dsh-tb-console",
    factory(require) {
      const React = require("react");
      return { name: "dsh-tb-console", inject: ["slots", "layout"], apply: (ctx) => applyPlugin(ctx, React) };
    },
  });
})();
