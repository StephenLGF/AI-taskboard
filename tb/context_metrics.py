"""Comparable, text-free measurements for a delegation's context injection.

The persisted metric block deliberately contains only scalar facts:

* where the parent context came from and how many characters were injected;
* the executor/model, tool-call count and provider-reported token usage;
* the first and final acceptance outcomes;
* the wall-clock duration of the attempt.

Context text, prompts, results and raw errors never enter the metrics block.
A missing value stays ``None`` so old task records remain readable and two
records always expose the same schema.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping

from tb.guardrails import redact_text

SCHEMA_VERSION = 1

_MAX_ERROR_CHARS = 500
_PASSING = frozenset({"done", "passed", "pass", "ok", "success", "accepted"})
_REJECTED = frozenset({"rejected", "reject", "failed", "failure", "error"})


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and value >= 0 and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            parsed = int(value.strip())
        except ValueError:
            return None
        return parsed if parsed >= 0 else None
    return None


def _duration(task: Mapping[str, Any]) -> float | None:
    """Return elapsed seconds, or null when either timestamp is unusable."""
    start = _timestamp(task.get("started_at"))
    finish = _timestamp(task.get("finished_at"))
    if start is None or finish is None:
        return None
    seconds = (finish - start).total_seconds()
    return round(max(0.0, seconds), 3)


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    # now_iso() writes local time; a missing offset must be interpreted in the
    # same local frame rather than compared with an aware timestamp.
    if stamp.tzinfo is None:
        return stamp.astimezone()
    return stamp


def _acceptance_entry(value: Any) -> dict[str, Any] | None:
    """Normalize an acceptance verdict without copying prompts or context."""
    if isinstance(value, Mapping):
        status = _text(value.get("status")) or _text(value.get("verdict"))
        error = value.get("error")
    elif isinstance(value, str):
        status = value
        error = None
    else:
        return None
    normalized = _text(status)
    if normalized is None:
        return None
    lowered = normalized.lower()
    if lowered in _PASSING:
        label = "passed"
    elif lowered in _REJECTED:
        label = "rejected"
    else:
        label = None
    if label is None:
        return None
    reason = _text(error)
    if reason is not None:
        reason = redact_text(reason).strip()
        reason = reason[-_MAX_ERROR_CHARS:] if len(reason) > _MAX_ERROR_CHARS else reason
    return {"status": label, "error": reason}


def _usage(task: Mapping[str, Any]) -> dict[str, int | None] | None:
    execution = _as_mapping(task.get("execution"))
    raw = execution.get("usage")
    if not isinstance(raw, Mapping) or not raw:
        return None
    aliases = {
        "input_tokens": ("input_tokens", "inputTokens"),
        "cache_read_tokens": ("cache_read_tokens", "cacheReadTokens"),
        "cache_write_tokens": ("cache_write_tokens", "cacheWriteTokens"),
        "output_tokens": ("output_tokens", "outputTokens"),
        "total_tokens": ("total_tokens", "totalTokens"),
        "steps": ("steps",),
    }
    usage: dict[str, int | None] = {}
    for field, keys in aliases.items():
        value = None
        for key in keys:
            value = _integer(raw.get(key))
            if value is not None:
                break
        usage[field] = value
    if usage["total_tokens"] is None:
        components = [
            usage.get("input_tokens"),
            usage.get("cache_read_tokens"),
            usage.get("cache_write_tokens"),
            usage.get("output_tokens"),
        ]
        observed = [value for value in components if value is not None]
        if observed:
            usage["total_tokens"] = sum(observed)
    if all(value is None for value in usage.values()):
        return None
    return usage


def _first_and_final_acceptance(
    task: Mapping[str, Any],
    *,
    final_acceptance: Any = None,
    first_acceptance: Any = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    execution = _as_mapping(task.get("execution"))
    history = _as_mapping(execution.get("acceptance_history"))
    final = _acceptance_entry(final_acceptance)
    if final is None:
        final = _acceptance_entry(task.get("acceptance"))
    if final is None:
        final = _acceptance_entry(history.get("final"))

    first = _acceptance_entry(first_acceptance)
    if first is None:
        first = _acceptance_entry(history.get("first"))

    retries = _integer(execution.get("accept_retries")) or 0
    if first is None:
        # Without evidence of a retry, the one acceptance check is both first
        # and final. With a retry but no captured first verdict, unknown is
        # safer than inventing a rejection.
        first = final if retries == 0 else None
    return first, final


def build_context_metrics(
    task: Mapping[str, Any],
    *,
    final_acceptance: Any = None,
    first_acceptance: Any = None,
) -> dict[str, Any]:
    """Build the stable metric block for one task record.

    The result is JSON-serializable, has no context text, and uses ``None`` for
    every metric the record does not provide.  It is safe to call on legacy
    records that predate parent-context accounting or token usage.
    """
    execution = _as_mapping(task.get("execution"))
    usage = _usage(task)
    first, final = _first_and_final_acceptance(
        task,
        final_acceptance=final_acceptance,
        first_acceptance=first_acceptance,
    )
    source = _text(task.get("parent_context_source"))
    chars = _integer(task.get("parent_context_injected_chars"))
    truncated = (
        task.get("parent_context_truncated")
        if isinstance(task.get("parent_context_truncated"), bool)
        else None
    )
    # A completed task with no context body and no accounting fields is the
    # baseline cell of an A/B: zero injected characters, not an unknown value.
    # A legacy task that still carries a raw context string without its length
    # stays null because its injected size cannot be verified.
    has_context_body = isinstance(task.get("parent_context"), str) and bool(task["parent_context"])
    if chars is None and source is None and not has_context_body and task.get("finished_at"):
        chars = 0
        if truncated is None:
            truncated = False
    return {
        "schema_version": SCHEMA_VERSION,
        "injection": {
            "source": source,
            "chars": chars,
            "truncated": truncated,
        },
        "execution": {
            "executor": _text(execution.get("executor")),
            "model": _text(execution.get("model")),
            "tool_calls": _integer(execution.get("tool_calls")),
            "usage": usage,
        },
        "acceptance": {"first": first, "final": final},
        "duration_seconds": _duration(task),
    }


def attach_context_metrics(
    task: dict[str, Any],
    *,
    final_acceptance: Any = None,
    first_acceptance: Any = None,
) -> dict[str, Any]:
    """Attach a fresh metric block to ``task`` and return it."""
    task["context_metrics"] = build_context_metrics(
        task,
        final_acceptance=final_acceptance,
        first_acceptance=first_acceptance,
    )
    return task


def _values(metrics: Mapping[str, Any]) -> dict[str, float | None]:
    injection = _as_mapping(metrics.get("injection"))
    execution = _as_mapping(metrics.get("execution"))
    usage = _as_mapping(execution.get("usage"))
    acceptance = _as_mapping(metrics.get("acceptance"))
    final = _acceptance_entry(acceptance.get("final"))
    return {
        "injected_chars": _number(injection.get("chars")),
        "tool_calls": _number(execution.get("tool_calls")),
        "total_tokens": _number(usage.get("total_tokens")),
        "duration_seconds": _number(metrics.get("duration_seconds")),
        "final_acceptance_passed": (
            1.0 if final and final.get("status") == "passed"
            else 0.0 if final
            else None
        ),
    }


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _metric_block(task: Mapping[str, Any]) -> Mapping[str, Any]:
    block = task.get("context_metrics")
    if isinstance(block, Mapping) and block.get("schema_version") == SCHEMA_VERSION:
        return block
    return build_context_metrics(task)


def _cell(task: Mapping[str, Any]) -> str:
    ab = _as_mapping(task.get("context_ab"))
    declared = _text(ab.get("cell"))
    if declared in {"with_summary", "without_summary"}:
        return declared
    injection = _as_mapping(_metric_block(task).get("injection"))
    chars = _integer(injection.get("chars")) or 0
    source = _text(injection.get("source"))
    return "with_summary" if source and chars > 0 else "without_summary"


def _family(task: Mapping[str, Any]) -> str | None:
    ab = _as_mapping(task.get("context_ab"))
    declared = _text(ab.get("family"))
    if declared:
        return declared
    title = _text(task.get("title"))
    if title and "::" in title:
        return title.split("::", 1)[0].strip() or None
    return None


def _model(task: Mapping[str, Any]) -> str | None:
    execution = _as_mapping(_metric_block(task).get("execution"))
    return _text(execution.get("model")) or _text(task.get("model"))


def _finished(task: Mapping[str, Any]) -> bool:
    return bool(_text(task.get("finished_at"))) or task.get("status") in {
        "done",
        "failed",
        "canceled",
    }


def _summary(values: list[float | None]) -> dict[str, Any]:
    present = [value for value in values if value is not None]
    return {
        "n": len(present),
        "missing": len(values) - len(present),
        "mean": round(sum(present) / len(present), 3) if present else None,
        "min": min(present) if present else None,
        "max": max(present) if present else None,
    }


def compare_context_metrics(
    tasks: Iterable[Mapping[str, Any]],
    *,
    model: str | None = None,
    family: str | None = None,
) -> dict[str, Any]:
    """Compare completed, same-model, same-family delegations with/without a brief.

    One task is one delegation and therefore one sample.  The report contains
    descriptive statistics only: sample counts, per-cell means/ranges and a raw
    difference of means.  It never turns a small or unmatched sample into a
    benefit claim; ``conclusion`` remains ``None``.
    """
    selected: list[Mapping[str, Any]] = []
    for task in tasks:
        if not isinstance(task, Mapping) or not _finished(task):
            continue
        if family is not None and _family(task) != family:
            continue
        if model is not None and _model(task) != model:
            continue
        selected.append(task)

    models = {value for value in (_model(task) for task in selected) if value}
    if model is None and len(models) > 1:
        raise ValueError("对照必须使用同一模型；请用 model= 或 --model 指定其中一个")
    if model is None:
        model = next(iter(models)) if models else None

    families = {value for value in (_family(task) for task in selected) if value}
    if family is None and len(families) > 1:
        raise ValueError("对照必须使用同一基线；请用 family= 或 --family 指定其中一个")
    if family is None:
        family = next(iter(families)) if families else None

    groups: dict[str, list[Mapping[str, Any]]] = {
        "with_summary": [],
        "without_summary": [],
    }
    for task in selected:
        groups[_cell(task)].append(task)

    metric_names = (
        "injected_chars",
        "tool_calls",
        "total_tokens",
        "duration_seconds",
        "final_acceptance_passed",
    )
    blocks = {
        cell: [_values(_metric_block(task)) for task in group]
        for cell, group in groups.items()
    }
    metrics: dict[str, Any] = {}
    deltas: dict[str, Any] = {}
    for name in metric_names:
        with_stats = _summary([block.get(name) for block in blocks["with_summary"]])
        without_stats = _summary([block.get(name) for block in blocks["without_summary"]])
        metrics[name] = {
            "with_summary": with_stats,
            "without_summary": without_stats,
        }
        if with_stats["mean"] is not None and without_stats["mean"] is not None:
            deltas[name] = {
                "with_summary_mean": with_stats["mean"],
                "without_summary_mean": without_stats["mean"],
                "delta": round(with_stats["mean"] - without_stats["mean"], 3),
                "n_with": with_stats["n"],
                "n_without": without_stats["n"],
            }

    samples = {
        "with_summary": len(groups["with_summary"]),
        "without_summary": len(groups["without_summary"]),
    }
    warnings: list[str] = []
    if not samples["with_summary"] or not samples["without_summary"]:
        warnings.append("缺少对照组样本，不能比较")
    elif samples["with_summary"] < 2 or samples["without_summary"] < 2:
        warnings.append("样本量不足（每组至少 2 个代表性委派），当前仅作描述性统计")
    if any(
        item["missing"]
        for cell in metrics.values()
        for item in cell.values()
    ):
        warnings.append("部分委派缺少指标，已按 null 排除出对应均值")

    return {
        "schema_version": SCHEMA_VERSION,
        "unit": "delegation",
        "model": model,
        "family": family,
        "samples": samples,
        "metrics": metrics,
        "deltas": deltas,
        "warnings": warnings,
        "notes": [
            "每个已完成委派计 1 个样本，仅比较同模型同基线的任务",
            "delta 是描述性均值差，不代表因果收益；conclusion 固定为 null",
        ],
        "conclusion": None,
    }


def _format_text(report: Mapping[str, Any]) -> str:
    lines = [
        f"model: {report.get('model') or '-'}",
        f"family: {report.get('family') or '-'}",
        (
            "samples: with_summary={with_summary} without_summary={without_summary}"
        ).format(**report["samples"]),
    ]
    labels = {
        "injected_chars": "注入字符数",
        "tool_calls": "工具调用",
        "total_tokens": "可用 token",
        "duration_seconds": "用时(秒)",
        "final_acceptance_passed": "最终验收通过率",
    }
    for name, label in labels.items():
        cell = report["metrics"][name]
        lines.append(
            f"{label}: with={cell['with_summary']['mean']} "
            f"(n={cell['with_summary']['n']}, missing={cell['with_summary']['missing']}) "
            f"without={cell['without_summary']['mean']} "
            f"(n={cell['without_summary']['n']}, missing={cell['without_summary']['missing']})"
        )
    for warning in report["warnings"]:
        lines.append(f"warning: {warning}")
    lines.append("conclusion: null（只报告样本与指标，不推断收益）")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tb.context_metrics",
        description="Report same-model, same-family delegations with/without a parent brief.",
    )
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--family", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    from tb.paths import DATA_DIR
    from tb.store import iter_tasks

    data_dir = Path(args.data_dir).expanduser() if args.data_dir else DATA_DIR
    try:
        report = compare_context_metrics(
            iter_tasks(data_dir),
            model=args.model,
            family=args.family,
        )
    except ValueError as exc:
        print(f"tb: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(_format_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
