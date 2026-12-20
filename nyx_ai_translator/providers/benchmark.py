"""Comparable provider/quality benchmark rows for reports and UI consumers."""

from __future__ import annotations

from typing import Any

from nyx_ai_translator.models import reported_metric


def benchmark_matrix(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize run traces into user-facing speed, cost, and QA columns."""
    rows = []
    for run in runs:
        usage = run.get("usage") or {}
        qa = run.get("multilingual_qa") or {}
        rows.append({
            "provider": (run.get("routing") or {}).get("provider") or usage.get("provider"),
            "model": (run.get("routing") or {}).get("model") or usage.get("model"),
            "quality_mode": (run.get("quality_mode") or {}).get("name", "balanced"),
            "elapsed_seconds": usage.get("elapsed_seconds"),
            "requests": usage.get("request_count"), "tokens": reported_metric(usage, "total_tokens"),
            "cost": reported_metric(usage, "cost"), "qa_status": qa.get("status", "not-evaluated"),
            "warning_count": len(qa.get("warnings") or []),
        })
    return sorted(rows, key=lambda row: (str(row["provider"]), str(row["model"]), str(row["quality_mode"])))

