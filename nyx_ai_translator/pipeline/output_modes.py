"""Multi-target selection and token-free bilingual subtitle composition."""

from __future__ import annotations

from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.models import SubtitleDocument


def normalize_targets(primary: str | None, additional: str | None = None) -> list[str]:
    raw = []
    if primary:
        raw.append(primary)
    if additional:
        raw.extend(additional.split(","))
    result: list[str] = []
    for value in raw:
        normalized = normalize_language(value.strip())
        if normalized and normalized != "auto" and normalized not in result:
            result.append(normalized)
    return result


def bilingual_translations(doc: SubtitleDocument, translations: dict[str, str]) -> dict[str, str]:
    separator = r"\N" if doc.format == "ass" else "\n"
    return {
        unit.id: f"{unit.text}{separator}{translations.get(unit.id, unit.original_text)}"
        for unit in doc.units
    }

