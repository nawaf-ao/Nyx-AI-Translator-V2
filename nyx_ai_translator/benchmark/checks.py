"""Measure a deterministic QA check on the benchmark (no provider calls)."""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

from .dataset import BenchmarkItem

TARGET_TYPES = frozenset({"name", "addressee", "gender", "number", "role"})
NOT_ERRORS = frozenset({"optional", "layout-only", "minor", "not-established"})


def is_target(item: BenchmarkItem) -> bool:
    """A known speaker/addressee/name error (not a style preference)."""
    return item.label != "control" and item.failure_type in TARGET_TYPES and item.severity not in NOT_ERRORS


def evaluate_address_check(items: Iterable[BenchmarkItem]) -> dict[str, Any]:
    from nyx_ai_translator.pipeline.address_check import cue_issues

    target = flagged_target = controls = flagged_controls = 0
    other_errors = flagged_other = 0
    rules_target: Counter[str] = Counter()
    rules_controls: Counter[str] = Counter()
    by_type: dict[str, list[int]] = {}
    examples: dict[str, list[dict[str, str]]] = {"caught": [], "false_flags": []}
    for item in items:
        issues = cue_issues(item.source, item.nyx_output, neighbors=[*item.neighbors_before, *item.neighbors_after],
                            known_names={item.speaker.casefold()} if item.speaker else None)
        rules = {issue.split(":", 1)[0] for issue in issues}
        if item.label == "control":
            controls += 1
            if issues:
                flagged_controls += 1
                rules_controls.update(rules)
                if len(examples["false_flags"]) < 25:
                    examples["false_flags"].append({"id": item.item_id, "source": item.source,
                                                    "draft": item.nyx_output, "issues": "; ".join(issues)})
        elif is_target(item):
            target += 1
            counts = by_type.setdefault(item.failure_type, [0, 0])
            counts[0] += 1
            if issues:
                flagged_target += 1
                counts[1] += 1
                rules_target.update(rules)
                if len(examples["caught"]) < 25:
                    examples["caught"].append({"id": item.item_id, "source": item.source, "draft": item.nyx_output,
                                               "reference": item.reference or "", "issues": "; ".join(issues)})
        else:
            other_errors += 1
            flagged_other += bool(issues)
    return {
        "target_items": target, "target_flagged": flagged_target,
        "catch_rate": round(flagged_target / target, 4) if target else None,
        "controls": controls, "controls_flagged": flagged_controls,
        "false_flag_rate": round(flagged_controls / controls, 4) if controls else None,
        "other_edits": other_errors, "other_edits_flagged": flagged_other,
        "rules_on_target": dict(rules_target), "rules_on_controls": dict(rules_controls),
        "target_by_type": {k: {"items": v[0], "flagged": v[1]} for k, v in sorted(by_type.items())},
        "examples": examples,
    }
