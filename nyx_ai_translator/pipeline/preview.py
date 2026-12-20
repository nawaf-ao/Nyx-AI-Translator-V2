"""Bounded local batch preview, separate from provider streaming and persistence."""

from __future__ import annotations

from typing import Any, Callable

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.subtitles import restore_tags


def publish_draft(callback: Callable[[dict[str, Any]], None] | None, units: list[TranslationUnit],
                  mapping: dict[str, str], *, target: str, source_name: str) -> None:
    if callback is None:
        return
    known = {unit.id for unit in units}
    if set(mapping) - known or not all(isinstance(value, str) and value.strip() for value in mapping.values()):
        return  # Never display malformed/foreign IDs as accepted draft cues.
    visible = [unit for unit in units if unit.id in mapping][-20:]
    rows = [{"id": unit.id, "start": unit.tags.get("__start__", ""),
             "source": unit.original_text[:2000],
             "text": restore_tags(mapping[unit.id], unit.tags)[:2000]} for unit in visible]
    try:
        callback({"kind": "validated-batch-draft", "target_language": target,
                  "source_name": source_name, "completed_cues": len(mapping),
                  "total_cues": len(units), "rows": rows, "final": False})
    except Exception:
        # A closed/disconnected preview sink must never fail a paid translation.
        # Preview contents are intentionally excluded from diagnostic logs.
        return
