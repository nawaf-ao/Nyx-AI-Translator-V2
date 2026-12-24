"""Source-aware subtitle readability profiles and structure-safe target reflow."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Mapping

from nyx_ai_translator.languages import script_language
from nyx_ai_translator.models import SubtitleDocument, TranslationUnit
from .wrap_groups import balanced_phrase_end, cjk_gaps, internal_boundaries


PROTECTED_RE = re.compile(r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>|\{[^{}]*\}|[\u200e\u200f\u061c\u2066-\u2069\u202a-\u202e]")
ASS_BREAK_RE = re.compile(r"<ASS_BREAK_\d+>|\\[Nn]")
SPACE_RE = re.compile(r"\s+")
CJK_LANGUAGES = {"ja", "zh", "ko"}
RTL_LANGUAGES = {"ar", "fa", "he", "ur"}


@dataclass(frozen=True)
class ReadabilityProfile:
    name: str
    characters_per_line: int
    maximum_lines: int
    characters_per_second: float
    minimum_duration: float
    maximum_duration: float
    target_expansion: float
    line_balance_ratio: float = 0.35

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


BUILTIN_PROFILES: dict[str, ReadabilityProfile] = {
    "general": ReadabilityProfile("general", 42, 2, 21.0, 1.0, 7.0, 2.50),
    "compact": ReadabilityProfile("compact", 36, 2, 18.0, 1.0, 6.0, 2.25),
    "arabic": ReadabilityProfile("arabic", 42, 2, 20.0, 1.0, 7.0, 2.50),
    "cjk": ReadabilityProfile("cjk", 20, 2, 13.0, 1.0, 7.0, 2.25),
    "rtl": ReadabilityProfile("rtl", 42, 2, 20.0, 1.0, 7.0, 2.50),
}

CUSTOM_KEYS = {
    "characters_per_line",
    "maximum_lines",
    "characters_per_second",
    "minimum_duration",
    "maximum_duration",
    "target_expansion",
    "line_balance_ratio",
}


def resolve_readability_profile(
    target_language: str,
    requested: str = "auto",
    custom: Mapping[str, Any] | None = None,
) -> ReadabilityProfile:
    """Resolve conservative public defaults, optionally applying bounded overrides."""
    selected = requested.strip().casefold() or "auto"
    language = script_language(target_language)
    if selected == "auto":
        selected = (
            "cjk" if language in CJK_LANGUAGES
            else "arabic" if language == "ar"
            else "rtl" if language in RTL_LANGUAGES
            else "general"
        )
    if selected == "custom":
        selected = "general"
    if selected not in BUILTIN_PROFILES:
        raise ValueError(
            "readability profile must be auto, general, compact, or custom"
        )
    profile = BUILTIN_PROFILES[selected]
    overrides = dict(custom or {})
    unknown = sorted(set(overrides) - CUSTOM_KEYS)
    if unknown:
        raise ValueError(
            "unknown readability setting(s): " + ", ".join(unknown)
        )
    if overrides:
        values = profile.as_dict()
        values.update(overrides)
        values["name"] = "custom"
        profile = ReadabilityProfile(
            name="custom",
            characters_per_line=int(values["characters_per_line"]),
            maximum_lines=int(values["maximum_lines"]),
            characters_per_second=float(values["characters_per_second"]),
            minimum_duration=float(values["minimum_duration"]),
            maximum_duration=float(values["maximum_duration"]),
            target_expansion=float(values["target_expansion"]),
            line_balance_ratio=float(values["line_balance_ratio"]),
        )
    if not 20 <= profile.characters_per_line <= 80:
        raise ValueError("characters per line must be between 20 and 80")
    if not 1 <= profile.maximum_lines <= 4:
        raise ValueError("maximum lines must be between 1 and 4")
    if not 8 <= profile.characters_per_second <= 40:
        raise ValueError("characters per second must be between 8 and 40")
    if not 0.2 <= profile.minimum_duration <= 5:
        raise ValueError("minimum duration must be between 0.2 and 5 seconds")
    if not profile.minimum_duration < profile.maximum_duration <= 30:
        raise ValueError(
            "maximum duration must exceed minimum duration and be at most 30 seconds"
        )
    if not 1.1 <= profile.target_expansion <= 5:
        raise ValueError("target expansion must be between 1.1 and 5")
    if not 0.15 <= profile.line_balance_ratio <= 0.75:
        raise ValueError("line balance ratio must be between 0.15 and 0.75")
    return profile


def configured_line_width(cfg, target_language):
    general = cfg.get("general") or {}
    return resolve_readability_profile(target_language, general.get("readability_profile") or "auto",
                                       general.get("readability_config") or {}).characters_per_line


def with_hard_spaces(value: str, tags: Mapping[str, str]) -> str:
    """For measurement only. The parser stores ASS hard spaces as break tokens."""
    if "<ASS_BREAK_" in value:
        for key, control in tags.items():
            if control == r"\h" and key.startswith("<ASS_BREAK_"):
                value = value.replace(key, "\u00a0")
    return value


def visible_text(value: str) -> str:
    value = ASS_BREAK_RE.sub(" ", value).replace(r"\h", " ")
    return SPACE_RE.sub(" ", PROTECTED_RE.sub("", value)).strip()


def visible_lines(value: str) -> list[str]:
    normalized = ASS_BREAK_RE.sub("\n", value)
    return [text for line in normalized.splitlines() if (text := visible_text(line))]


def line_metrics(value: str) -> tuple[int, int, float]:
    lines = visible_lines(value) or [""]
    lengths = [len(line) for line in lines]
    balance = (
        min(lengths) / max(lengths)
        if len(lengths) == 2 and max(lengths) > 0
        else 1.0
    )
    return len(lines), max(lengths, default=0), balance


def review_limits(language: str, settings: Mapping[str, Any]) -> tuple[ReadabilityProfile, bool]:
    from nyx_ai_translator.languages import target_is_arabic

    requested = settings.get("readability_profile") or "auto"
    overrides = settings.get("readability_config") or {}
    if not isinstance(requested, str) or not isinstance(overrides, dict):
        raise ValueError("invalid reading profile")
    try:
        profile = resolve_readability_profile(language, requested, overrides)
    except (TypeError, OverflowError) as exc:
        raise ValueError("invalid reading profile") from exc
    return profile, settings.get("style_profile") == "netflix-arabic" and target_is_arabic(language)


def cue_reading(text: str, fmt: str, duration: float, profile: ReadabilityProfile, *,
                unit: TranslationUnit | None = None, arabic_style: bool = False) -> dict[str, Any]:
    """Profile comparisons for local review. Never change translation QA or retry selection."""
    from nyx_ai_translator.subtitles.ass import protect_ass_tags, protect_inline_tags_and_linebreaks

    if unit is not None and text == unit.original_text:
        value, tags = unit.text, unit.tags
    else:
        value, tags = protect_ass_tags(text) if fmt == "ass" else protect_inline_tags_and_linebreaks(
            text, srt=fmt == "srt",
        )
    value = with_hard_spaces(value, tags)
    lines, longest, _ = line_metrics(value)
    speed = len(visible_text(value)) / duration if duration > 0 else None
    limits = [profile.characters_per_second, profile.characters_per_line, profile.maximum_lines]
    issues = [key for key, count, limit in zip(("cps", "cpl", "lines"), (speed, longest, lines), limits)
              if count is not None and count > limit]
    if arabic_style and unit is not None:
        from .style_profile import ARABIC_LETTER_RE, line_issues, presentation_kind
        if presentation_kind(unit) == "dialogue" and ARABIC_LETTER_RE.search(value):
            issues.extend(code for code, _ in line_issues(value, duration))
    return {"cps": round(speed, 1) if speed is not None else None, "cpl": longest,
            "lines": lines, "limits": limits, "issues": issues, "profile": profile.name}


def is_dense_source(unit: TranslationUnit, duration: float) -> bool:
    """Conservatively identify title cards/crawls/signs that need wider limits."""
    text = visible_text(unit.text)
    prefix = unit.tags.get("__ass_prefix__", "").casefold()
    presentation = unit.original_text.casefold()
    style_signal = any(
        marker in prefix or marker in presentation
        for marker in ("title", "sign", "song", "karaoke", "\\pos(", "\\move(")
    )
    return (
        duration >= 15
        or (duration >= 8 and len(text) >= 100)
        or (style_signal and (duration >= 5 or len(text) >= 60))
    )


def reflow_text(
    value: str,
    profile: ReadabilityProfile,
    *,
    ass: bool = False,
) -> str:
    """Split one eligible one-line target into balanced lines without text loss."""
    if "\n" in value or ASS_BREAK_RE.search(value):
        return value
    line_count, longest, _balance = line_metrics(value)
    if line_count != 1 or longest <= profile.characters_per_line:
        return value
    if profile.maximum_lines < 2:
        return value
    joined = visible_text(value)
    # Score cuts in the original string so tags, spacing and joiners survive.
    spaced = " " in joined
    gaps = [m.start() for m in re.finditer(" ", value)] if spaced else cjk_gaps(value)
    protected = [m.span() for m in PROTECTED_RE.finditer(value)]
    inside = internal_boundaries(joined, profile.characters_per_line)
    candidates: list[tuple[int, int, int, int, int]] = []
    for pos in gaps:
        if any(a <= pos < b for a, b in protected):
            continue
        left_len = len(visible_text(value[:pos]))
        right_len = len(visible_text(value[pos + int(spaced):]))
        if not left_len or not right_len:
            continue
        overflow = max(0, left_len - profile.characters_per_line) + max(
            0, right_len - profile.characters_per_line
        )
        pause = balanced_phrase_end(joined, left_len, left_len, right_len, profile.characters_per_line)
        candidates.append((overflow, int(left_len in inside), int(not pause), abs(left_len - right_len), pos))
    if not candidates:
        return value
    pos = min(candidates)[-1]
    return value[:pos] + ("\\N" if ass else "\n") + value[pos + int(spaced):]


def reflow_translations(
    doc: SubtitleDocument,
    translations: Mapping[str, str],
    profile: ReadabilityProfile,
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Apply opt-in reflow only where the source did not define explicit lines."""
    result = dict(translations)
    changed: list[str] = []
    for unit in doc.units:
        source_has_break = "\n" in unit.original_text or bool(
            re.search(r"\\[Nn]", unit.original_text)
        )
        if source_has_break:
            continue
        before = result.get(unit.id, unit.original_text)
        after = reflow_text(before, profile, ass=doc.format == "ass")
        if after != before:
            result[unit.id] = after
            changed.append(unit.id)
    return result, tuple(changed)
