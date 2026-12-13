"""Budget, timeout, dedupe, assumption and redaction rules for step questions.

The rules live outside the append-only supplement store so the executor, the
CLI and the storage layer can share one policy without duplicating constants.
The store still owns the eight-field record schema; this module only decides
whether a question may be written, how it is keyed and how text is scrubbed
before it reaches disk.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta
from typing import Any, Iterable, Mapping

# Public guardrail defaults.  These are intentionally part of the protocol: a
# plan/step cannot raise them, and retries or revisions do not reset them.
MAX_QUESTIONS_PER_STEP = 3
MAX_QUESTIONS_PER_PLAN = 10
MAX_OPEN_PER_STEP = 1
MAX_OPEN_PER_PLAN = 3
WAIT_TIMEOUT_MINUTES = 10
WAIT_TIMEOUT = timedelta(minutes=WAIT_TIMEOUT_MINUTES)
QUESTION_PREFIX = "step-question-"
ASSUMPTION_PREFIX = "【假设】"
REDACTED = "[REDACTED]"

_QUESTION_FIELDS = ("field", "question", "reason", "expected_answer")
_SENSITIVE_KEY = re.compile(
    r"(?i)^(?:password|passwd|pwd|secret|client_secret|secret_key|token|"
    r"access_token|refresh_token|id_token|api_key|apikey|api-key|access_key|"
    r"private_key|authorization|cookie|credentials|session_id)$"
)
_KV = re.compile(
    r"(?i)((?:password|passwd|pwd|secret|client_secret|secret_key|token|"
    r"access_token|refresh_token|api[_-]?key|apikey|access_key|private_key|"
    r"authorization|cookie|credentials|session_id)\s*[:=]\s*)([^\s,;]+)"
)
_HEADER = re.compile(
    r"(?i)((?:authorization|proxy-authorization|cookie|set-cookie)\s*[:=]\s*)([^\n]+)"
)
_BEARER = re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._~+/=-]+)")
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)
_URL_PASSWORD = re.compile(r"(?i)(://[^:/@\s]+:)([^@\s]+)(@)")
_TOKEN_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{8,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{8,}"),
    re.compile(r"AKIA[0-9A-Z]{8,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{8,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),
)


def normalize_text(value: str) -> str:
    """Collapse whitespace and case so hashes are stable across attempts."""
    return " ".join(str(value).casefold().split())


def canonical_request(request: Mapping[str, Any]) -> str:
    """Return the canonical, hashable content of a question request."""
    content = {
        key: normalize_text(request[key])
        for key in _QUESTION_FIELDS
        if isinstance(request.get(key), str)
    }
    return json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_hash(request: Mapping[str, Any]) -> str:
    """Content hash used to dedupe repeated questions within a step."""
    return hashlib.sha256(canonical_request(request).encode("utf-8")).hexdigest()


def payload_hash(content: str) -> str:
    """Hash one persisted question payload.

    New records carry ``content_hash`` inside the JSON payload.  Older records
    (and planner questions) are hashed from their normalized visible text so a
    mixed-version plan still dedupes deterministically.
    """
    try:
        value = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        value = None
    if isinstance(value, dict):
        stored = value.get("content_hash")
        if isinstance(stored, str) and re.fullmatch(r"[0-9a-f]{64}", stored):
            return stored
        if any(isinstance(value.get(key), str) for key in _QUESTION_FIELDS):
            return content_hash(value)
    return hashlib.sha256(normalize_text(str(content)).encode("utf-8")).hexdigest()


def question_records(records: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Return executor-issued questions, excluding planner question batches."""
    return [
        record
        for record in records
        if record.get("kind") == "question"
        and str(record.get("id") or "").startswith(QUESTION_PREFIX)
    ]


def budget_state(records: Iterable[Mapping[str, Any]], step_id: str) -> dict[str, int]:
    """Count current usage; every status, including expired, consumes budget."""
    questions = question_records(records)
    same_step = [record for record in questions if record.get("step_id") == step_id]
    return {
        "step_questions": len(same_step),
        "plan_questions": len(questions),
        "step_open": sum(record.get("status") == "open" for record in same_step),
        "plan_open": sum(record.get("status") == "open" for record in questions),
    }


def budget_reason(state: Mapping[str, int]) -> str | None:
    """Return a stable refusal reason, or ``None`` when a new question fits."""
    if state.get("step_questions", 0) >= MAX_QUESTIONS_PER_STEP:
        return f"每步提问轮次上限 {MAX_QUESTIONS_PER_STEP} 次已用尽，需人工处理"
    if state.get("plan_questions", 0) >= MAX_QUESTIONS_PER_PLAN:
        return f"每个计划提问轮次上限 {MAX_QUESTIONS_PER_PLAN} 次已用尽，需人工处理"
    if state.get("step_open", 0) >= MAX_OPEN_PER_STEP:
        return "该步骤已有未回答的问题，不能并发提问"
    if state.get("plan_open", 0) >= MAX_OPEN_PER_PLAN:
        return f"计划内未回答的问题已达并发上限 {MAX_OPEN_PER_PLAN} 个"
    return None


def find_duplicate(
    records: Iterable[Mapping[str, Any]], step_id: str, request: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """Find an earlier question in the same step with the same content hash."""
    wanted = content_hash(request)
    for record in question_records(records):
        if record.get("step_id") != step_id:
            continue
        if payload_hash(str(record.get("content") or "")) == wanted:
            return record
    return None


def assumption_text(wait: Mapping[str, Any], default: str | None = None) -> str:
    """Return the explicitly labelled value used when nobody answers."""
    if default is not None:
        return str(default).strip()
    field = str(wait.get("field") or "关键参数").strip() or "关键参数"
    return (
        f"{ASSUMPTION_PREFIX}未在 {WAIT_TIMEOUT_MINUTES} 分钟内收到回答，按原契约继续："
        f"{field} 保持现有信息，不引入新值；如不适用需人工更正。"
    )


def redact_text(text: str) -> str:
    """Scrub common credentials from a free-form string before persistence."""
    if not isinstance(text, str) or not text:
        return text
    result = _HEADER.sub(lambda match: match.group(1) + REDACTED, text)
    result = _PRIVATE_KEY.sub("[REDACTED PRIVATE KEY]", result)
    result = _KV.sub(lambda match: match.group(1) + REDACTED, result)
    result = _BEARER.sub(lambda match: match.group(1) + REDACTED, result)
    result = _URL_PASSWORD.sub(lambda match: match.group(1) + REDACTED + match.group(3), result)
    for pattern in _TOKEN_PATTERNS:
        result = pattern.sub(REDACTED, result)
    return result


def redact_obj(value: Any) -> Any:
    """Recursively scrub mapping values whose keys name a credential."""
    if isinstance(value, Mapping):
        cleaned: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and _SENSITIVE_KEY.match(key.strip()):
                cleaned[key] = REDACTED
            else:
                cleaned[key] = redact_obj(item)
        return cleaned
    if isinstance(value, list):
        return [redact_obj(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_payload(content: str) -> str:
    """Redact JSON structurally, or free text when the payload is not JSON."""
    if not isinstance(content, str) or not content:
        return content
    stripped = content.lstrip()
    if stripped.startswith(("{", "[")):
        try:
            value = json.loads(content)
        except (json.JSONDecodeError, TypeError):
            value = None
        if value is not None:
            return json.dumps(redact_obj(value), ensure_ascii=False, separators=(",", ":"))
    return redact_text(content)


def redact_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    """Redact a request object while preserving its protocol field names."""
    return {key: redact_obj(item) for key, item in value.items()}
