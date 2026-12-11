"""Review a rejected Pipeline step and advance it when the review passes."""
from __future__ import annotations
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from tb.config import task_executor
from tb.paths import DATA_DIR, QUEUES
from tb.store import FileLock, TaskStateConflict, atomic_write_text, create_task, find_task, now_iso, write_task_file
from tb.task_policy import validate_task_prompt
REVIEW_QUEUE = 'high'
REVIEW_ACCEPT = {'type': 'fields', 'fields': ['结论', '证据']}
CONCLUSIONS = ('pass', 'fail', 'inconclusive')
MAX_EVIDENCE_ITEMS = 12
MAX_EVIDENCE_CHARS = 600
_PROMPT_FIELD_CHARS = 700

def _short(value: Any, limit: int=_PROMPT_FIELD_CHARS) -> str:
    text = str(value or '').strip()
    if len(text) <= limit:
        return text
    return text[:limit] + f'…（已截断，完整内容见证据包）'

def accept_summary(accept: Any) -> str:
    """Render an accept object the way the step detail does, for prompts."""
    if not isinstance(accept, dict):
        return '结果非空'
    kind = str(accept.get('type') or 'text')
    if kind == 'contains':
        return '内容匹配：' + '、'.join((str(item) for item in accept.get('values') or []))
    if kind == 'fields':
        return '结果需为 JSON 对象，包含字段：' + '、'.join((str(item) for item in accept.get('fields') or []))
    if kind == 'command':
        return '命令验收：' + ' '.join((str(item) for item in accept.get('argv') or []))
    return '结果非空'

def _packet_text(step: dict[str, Any], task: dict[str, Any], pipeline: dict[str, Any]) -> str:
    parts = [f"# AI 复核证据包：{pipeline.get('title')} / {step.get('title')}", '', f"- 流水线：{pipeline.get('id')}", f"- 步骤：{step.get('id')}", f"- 任务：{task.get('id')}", f"- Attempt：{task.get('attempt_id')}", f"- 工作目录：{step.get('workspace')}", f"- 验收条件：{json.dumps(step.get('accept') or {'type': 'text'}, ensure_ascii=False)}", f"- 原验收结论：{step.get('error') or '无'}", '', '## 原始任务说明', str(step.get('prompt') or ''), '', '## 执行器结果', str(task.get('result') or '（无结果）'), '', '## 产物引用', str(step.get('artifact') or task.get('artifact') or '（无产物引用）')]
    return '\n'.join(parts) + '\n'

def _review_prompt(pipeline: dict[str, Any], step: dict[str, Any], task: dict[str, Any], packet: Path | None) -> str:
    packet_line = f'\n完整证据包（未截断，请优先读取）：{packet}' if packet else ''
    return f"""你是 TB 验收复核员。只读任务：不要修改文件，也不要执行会改变状态的命令。\n流水线「{pipeline.get('title')}」的步骤「{step.get('title')}」（{step.get('id')}）被独立验收判为未通过；请复核这次执行真正留下的产物，判断它是否满足验收条件，并给出可用证据。\n\n验收条件：{accept_summary(step.get('accept'))}\n原验收结论：{_short(step.get('error'), 400) or '无'}\n工作目录：{step.get('workspace') or '未指定'}\n结果摘录：{_short(task.get('result'), 500) or '（无结果）'}\n产物摘录：{_short(step.get('artifact') or task.get('artifact'), 400) or '（无产物引用）'}{packet_line}\n\n要求：\n1. 自己读取工作目录与产物中的实际内容核对，不要只复述上面的摘录。\n2. 证据必须具体：文件路径与行号、命令及输出片段、缺失的字段或检查项；每条不超过 200 字。\n3. 结论只能是 pass（产物确实满足验收条件）、fail（不满足）或 inconclusive（证据不足以下结论）。\n4. 最终回复只能是一个 JSON 对象，不要 Markdown、不要额外说明：\n{{"结论":"pass","摘要":"不超过 200 字的判断依据","证据":["具体证据 1","具体证据 2"]}}"""

def _seconds(started: Any, finished: Any) -> float | None:
    try:
        start = datetime.fromisoformat(str(started))
        end = datetime.fromisoformat(str(finished))
    except (TypeError, ValueError):
        return None
    delta = (end - start).total_seconds()
    return round(delta, 3) if delta >= 0 else None

def _conclusion(value: Any) -> str:
    text = str(value or '').strip().lower()
    aliases = {'pass': 'pass', 'passed': 'pass', '通过': 'pass', '满足': 'pass', 'fail': 'fail', 'failed': 'fail', '未通过': 'fail', '不通过': 'fail', '不满足': 'fail', 'inconclusive': 'inconclusive', 'unknown': 'inconclusive', '证据不足': 'inconclusive', '无法判断': 'inconclusive'}
    return aliases.get(text, 'inconclusive')

def _parse_object(result: str) -> dict[str, Any] | None:
    text = result.strip()
    if text.startswith('```'):
        text = '\n'.join((line for line in text.splitlines() if not line.startswith('```'))).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        (start, end) = (text.find('{'), text.rfind('}'))
        if start < 0 or end <= start:
            return None
        try:
            value = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None

def _evidence(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    items: list[str] = []
    for item in value:
        text = str(item or '').strip()
        if text:
            items.append(text[:MAX_EVIDENCE_CHARS])
        if len(items) >= MAX_EVIDENCE_ITEMS:
            break
    return items

def _save(pipeline: dict[str, Any], data_dir: Path) -> None:
    from tb.paths import pipelines_dir
    write_task_file(pipelines_dir(data_dir) / f"{pipeline['id']}.json", pipeline)

def request_step_review(pipeline_id: str, step_id: str, data_dir: Path=DATA_DIR, *, tier: str | None=None, queue: str | None=None, executor: str | None=None) -> dict[str, Any]:
    """Queue one high-tier review task for a rejected step.

    Dependents wait while the review is pending.
    """
    from tb.pipeline import find_step, load_pipeline
    if tier is not None and queue is not None and (tier != queue):
        raise ValueError(f'tier={tier!r} 与 queue={queue!r} 别名不一致')
    chosen_tier = tier if tier is not None else queue if queue is not None else REVIEW_QUEUE
    if chosen_tier not in QUEUES:
        raise ValueError('tier 必须是 high、mid 或 low')
    resolved_executor = task_executor(executor) if executor is not None else None
    with FileLock(data_dir):
        pipeline = load_pipeline(pipeline_id, data_dir)
        step = find_step(pipeline, step_id)
        if step is None:
            raise FileNotFoundError(f'step not found: {step_id}')
        if step.get('status') != 'rejected':
            raise ValueError('只有验收未通过（rejected）的步骤可以发起 AI 验收')
        reviews = step.get("reviews")
        if not isinstance(reviews, list):
            reviews = []
            step['reviews'] = reviews
        if any((str(item.get('status')) in {'pending', 'running'} for item in reviews)):
            raise TaskStateConflict(f'步骤 {step_id} 已有进行中的 AI 验收')
        task_id = step.get('task_id')
        task = find_task(str(task_id), data_dir) if task_id else None
        if task is None:
            raise ValueError(f'步骤 {step_id} 没有可复核的执行记录')
        if task.get('status') in {'pending', 'running'}:
            raise ValueError(f'步骤 {step_id} 的任务仍在执行，无法复核')
        packet: Path | None = None
        try:
            packet = data_dir / 'artifacts' / pipeline_id / f'{step_id}.review-{len(reviews) + 1}.md'
            atomic_write_text(packet, _packet_text(step, task, pipeline))
        except OSError:
            packet = None
        prompt = _review_prompt(pipeline, step, task, packet)
        validate_task_prompt(prompt, label='AI 验收 prompt')
        review_meta: dict[str, Any] = {'workspace': step.get('workspace'), 'review_of': {'pipeline_id': pipeline_id, 'step_id': step_id, 'task_id': task_id, 'attempt_id': task.get('attempt_id')}, 'accept': dict(REVIEW_ACCEPT)}
        if resolved_executor is not None:
            review_meta['executor'] = resolved_executor
        review = create_task(chosen_tier, '复核：' + str(step.get('title') or step_id)[:60], prompt, data_dir, meta=review_meta)
        reviews.append({'task_id': review['id'], 'tier': chosen_tier, 'status': 'pending', 'requested_at': now_iso(), 'reviewed_task_id': task_id, 'reviewed_attempt_id': task.get('attempt_id'), 'conclusion': None, 'summary': None, 'evidence': [], 'error': None, 'fallback': None, 'started_at': None, 'finished_at': None, 'duration_seconds': None})
        pipeline['updated_at'] = now_iso()
        _save(pipeline, data_dir)
    from tb.worker import maybe_autostart
    try:
        maybe_autostart(chosen_tier, data_dir)
    except (OSError, ValueError):
        pass
    return load_pipeline(pipeline_id, data_dir)

def mark_review_requeued(task_id: str, tier: str, data_dir: Path=DATA_DIR) -> bool:
    """Reset a retried review task's step record back to pending."""
    from tb.pipeline import find_step, load_pipeline
    task = find_task(task_id, data_dir)
    info = task.get('review_of') if task else None
    if not isinstance(info, dict):
        return False
    pipeline_id = str(info.get('pipeline_id') or '')
    step_id = str(info.get('step_id') or '')
    with FileLock(data_dir):
        try:
            pipeline = load_pipeline(pipeline_id, data_dir)
        except FileNotFoundError:
            return False
        step = find_step(pipeline, step_id)
        if step is None:
            return False
        entry = next((item for item in step.get('reviews') or [] if item.get('task_id') == task_id), None)
        if entry is None:
            return False
        entry.pop('adoption_error', None)
        entry.update({'tier': tier, 'status': 'pending', 'conclusion': None, 'summary': None, 'evidence': [], 'error': None, 'fallback': None, 'started_at': None, 'finished_at': None, 'duration_seconds': None})
        pipeline['updated_at'] = now_iso()
        _save(pipeline, data_dir)
    return True

def settle_review(task_id: str, data_dir: Path=DATA_DIR, *, autostart: bool=True) -> bool:
    """Write a finished review task's verdict back to its step.

    Returns True when the task was a review task, so the Pipeline scheduler
    does not also treat it as a step execution.
    """
    from tb.pipeline import _apply_step_review_locked, _autostart, find_step, load_pipeline
    task = find_task(task_id, data_dir)
    info = task.get('review_of') if task else None
    if not isinstance(info, dict):
        return False
    pipeline_id = str(info.get('pipeline_id') or '')
    step_id = str(info.get('step_id') or '')
    advanced = False
    with FileLock(data_dir):
        try:
            pipeline = load_pipeline(pipeline_id, data_dir)
        except FileNotFoundError:
            return True
        step = find_step(pipeline, step_id)
        if step is None:
            return True
        entry = next((item for item in step.get('reviews') or [] if item.get('task_id') == task_id), None)
        if entry is None:
            return True
        status = str(task.get('status') or 'failed')
        entry['status'] = status
        entry['started_at'] = task.get('started_at')
        entry['finished_at'] = task.get('finished_at')
        entry['duration_seconds'] = _seconds(task.get('started_at'), task.get('finished_at'))
        execution = task.get('execution') if isinstance(task.get('execution'), dict) else {}
        entry['fallback'] = {'from': execution.get('fallback_from'), 'to': execution.get('fallback_to')} if execution.get('fallback_to') else None
        if status == 'done':
            parsed = _parse_object(str(task.get('result') or ''))
            if parsed is None:
                entry['status'] = 'failed'
                entry['error'] = '复核结果不是 JSON 对象'
            else:
                entry['conclusion'] = _conclusion(parsed.get('结论'))
                entry['summary'] = str(parsed.get('摘要') or '').strip()[:1000] or None
                entry['evidence'] = _evidence(parsed.get('证据'))
                entry['error'] = None
        elif status == 'canceled':
            entry['error'] = '复核任务已取消'
        else:
            entry['error'] = task.get('error') or '复核任务未完成'
        if entry['status'] == 'done' and entry.get('conclusion') == 'pass' and (step['status'] == 'rejected'):
            try:
                advanced = _apply_step_review_locked(pipeline, step, task_id, data_dir)
                entry.pop('adoption_error', None)
            except TaskStateConflict as exc:
                entry['adoption_error'] = str(exc)
        pipeline['updated_at'] = now_iso()
        _save(pipeline, data_dir)
    if advanced and autostart:
        _autostart(pipeline, data_dir)
    return True
__all__ = ['REVIEW_ACCEPT', 'accept_summary', 'mark_review_requeued', 'request_step_review', 'settle_review']

# xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx