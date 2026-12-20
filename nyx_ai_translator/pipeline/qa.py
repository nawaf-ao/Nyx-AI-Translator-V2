"""Subtitle-output validation, review artifacts, and media terminology QA."""

from __future__ import annotations

from collections import Counter
import csv
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from nyx_ai_translator.pipeline.output_guards import FRAGMENT_PADDING, cue_issues, leftover_marker, short_reply
from nyx_ai_translator.languages import script_language, target_is_arabic as target_is_arabic
from nyx_ai_translator.pipeline.edge_breaks import displaced_edge_break, punctuation_edge
from nyx_ai_translator.models import SubtitleDocument, TranslationUnit, ValidationResult
from nyx_ai_translator.pipeline.readability import (
    ReadabilityProfile,
    is_dense_source,
    line_metrics,
    resolve_readability_profile,
    visible_text,
    with_hard_spaces,
)
from .wrap_groups import whole_span
from nyx_ai_translator.pipeline.source_language import detect_unit_languages
from nyx_ai_translator.subtitles import parse_srt_timestamp, parse_subtitle_text, restore_tags
from nyx_ai_translator.subtitles.ass import INLINE_TAG_RE, physical_lines, strip_bidi_presentation_controls
from nyx_ai_translator.subtitles.integrity import payload, structure_errors
from nyx_ai_translator.subtitles.vtt import escape_visible

from nyx_ai_translator.subtitles.credits import (
    DEFAULT_TRANSLATOR_NOTE, METADATA as NYX_TRANSLATION_METADATA, aligned_units, ass_credit_override,
    authored_credit_id, decorate_srt, has_authored_marker,
)

ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
RTL_TARGET_LANGUAGES = frozenset({"ar", "fa", "he", "ur"})
RTL_INLINE_STYLE_CLEANUP_MODES = ("remove", "keep", "automatic", "off", "emphasis")
RTL_SCRIPT_RE = re.compile(r"[\u0590-\u08FF]")
RIGHT_TO_LEFT_MARK = "\u200f"
RIGHT_TO_LEFT_EMBEDDING = "\u202b"
POP_DIRECTIONAL_FORMATTING = "\u202c"
# Former names (Nyx 0.14-0.19 called the embedding "legacy" while it wrote RLM boundaries).
LEGACY_RTL_EMBEDDING = RIGHT_TO_LEFT_EMBEDDING
LEGACY_POP_DIRECTIONAL_FORMATTING = POP_DIRECTIONAL_FORMATTING
# Arabic-script targets that write Arabic punctuation (Hebrew uses Latin punctuation).
ARABIC_PUNCTUATION_LANGUAGES = frozenset({"ar", "fa", "ur"})
ARABIC_PUNCTUATION = {"?": "\u061f", ",": "\u060c", ";": "\u061b"}
_ARABIC_LETTER_RE = re.compile(r"[\u0620-\u064a\u066e-\u06d3\u06d5\u06fa-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufefc]")
_LATIN_OR_DIGIT_RE = re.compile(r"[A-Za-z0-9\u00c0-\u024f\u0660-\u0669\u06f0-\u06f9]")
_PUNCTUATION_TOKEN_RE = re.compile(r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>|\{[^{}]*\}|<[^<>]*>|\\[Nnh]|\r?\n")
_PUNCTUATION_BREAK_RE = re.compile(r"<ASS_BREAK_\d+>|\\[Nn]|\r?\n")
TERMINAL_PUNCTUATION_RE = re.compile(r"[!?؟؛،,.:…]+$")
SPACE_BEFORE_TERMINAL_PUNCTUATION_RE = re.compile(
    r"[ \t]+(?=[!?؟؛،,.:…]+$)"
)
LEADING_TERMINAL_PUNCTUATION_RE = re.compile(
    r"^(?P<space>\s*)(?P<punct>[!?؟؛،,.:…]+)(?P<body>\s*.*)$",
    re.DOTALL,
)
TRAILING_PLACEHOLDER_RE = re.compile(
    r"(?P<body>.*?)(?P<suffix>(?:\s*<(?:TAG|INLINE_TAG)_\d+>\s*)*)$",
    re.DOTALL,
)
ASS_INLINE_EMPHASIS_RE = re.compile(
    r"^\{(?:\\(?:i|b|u|s)-?\d+)+\}$",
    re.IGNORECASE,
)
HTML_INLINE_EMPHASIS_RE = re.compile(
    r"^</?(?:i|b|u|s)>$",
    re.IGNORECASE,
)
ENGLISH_WORD_RE = re.compile(r"\b[A-Za-z][A-Za-z']{2,}\b")
# Short English clauses can contain no lowercase word of four letters, e.g.
# "I am Mǎ Cheng.". Do not mistake the whole clause for an allowed proper name.
ENGLISH_SHORT_CLAUSE_RE = re.compile(
    r"\b(?:i|you|we|they|he|she|it)\s+"
    r"(?:am|is|are|was|were|do|does|did|have|has|had|can|will|must)\b",
    re.IGNORECASE,
)
# These short conversational leftovers evade the four-letter Latin threshold.
# Keep this narrow: capitalized names (e.g. Mr Huh) and acronyms remain allowed.
ENGLISH_INTERJECTION_LEFTOVER_RE = re.compile(
    r"\b(?:[Uu]h[-‐‑– ]huh|huh)\b|^\s*Huh[?!.…]+\s*$"
)
WORD_RE = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?", re.UNICODE)
FORBIDDEN_CONTROL_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")
ASS_LITERAL_CONTROL_RE = re.compile(r"\\[Nnh]")
PRESENTATION_CONTROL_RE = re.compile(
    r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>|\{[^{}]*\}|\\[Nnh]|</?(?:i|b|u|s|font)(?:\s+[^<>]*)?>",
    re.IGNORECASE,
)
ENGLISH_FIRST_PERSON_RE = re.compile(
    r"\b(?:i|i'm|i’ve|i'd|me|my|mine|myself)\b", re.IGNORECASE,
)
ENGLISH_SECOND_PERSON_RE = re.compile(
    r"\b(?:you|you're|you've|you'd|your|yours|yourself|yourselves)\b",
    re.IGNORECASE,
)
ENGLISH_IMPERATIVE_RE = re.compile(
    r"^\s*(?:please\s+)?(?:"
    r"arrive|be|bring|call|close|come|do|don't|give|go|hold|keep|leave|"
    r"listen|look|move|open|remember|say|sit|sleep|stand|stay|stop|take|"
    r"tell|try|turn|wait|wake|walk|watch"
    r")\b",
    re.IGNORECASE,
)
ENGLISH_CLEAR_FEMALE_RE = re.compile(
    r"\b(?:she|she's|herself|woman|women|girl|girls|female|lady|ladies|wife|"
    r"wives|mother|mothers|sister|sisters|daughter|daughters|queen|queens|"
    r"actress|actresses)\b",
    re.IGNORECASE,
)
ENGLISH_FEMALE_ADDRESSEE_RE = re.compile(r"\byour husband\b", re.IGNORECASE)
ENGLISH_FIRST_PERSON_PREDICATE_RE = re.compile(
    r"\b(?:i am|i'm|i was|i felt|myself\s+i\s+was)\s+"
    r"(?!(?:in|at|on|from|with|for|to|inside|outside)\b)",
    re.IGNORECASE,
)
ENGLISH_SECOND_PERSON_PREDICATE_RE = re.compile(
    r"\b(?:you are|you're|you were|you feel)\s+"
    r"(?!(?:in|at|on|from|with|for|to|inside|outside)\b)",
    re.IGNORECASE,
)
ARABIC_EXPLICIT_FEMININE_RE = re.compile(
    r"(?:أنتِ|إنتِ|لستِ|كنتِ|كِ(?:\b|$)|تِ(?:\b|$))"
)
ARABIC_SECOND_PERSON_FEMININE_VERB_RE = re.compile(
    r"(?<![\u0621-\u064A])ت[\u0621-\u064A]{2,}ين(?![\u0621-\u064A])"
)
ARABIC_PREDICATE_MARKER_RE = re.compile(
    r"(?:أنا|إنني|أنني|إني|أني|و?لكنني|لست|أنت)\b"
)
ARABIC_PREDICATE_FILLERS = frozenset(
    {"ما", "زلت", "كنت", "لست", "مجرد", "فقط", "سوى", "إلا", "الا", "لا"}
)
ARABIC_NON_PREDICATE_LINKS = frozenset(
    {"في", "على", "إلى", "من", "عن", "مع", "لدى", "عند", "قيد", "داخل", "خارج"}
)

SCRIPT_SPECS: dict[str, tuple[str, re.Pattern[str]]] = {
    "ar": ("Arabic", re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]")),
    "he": ("Hebrew", re.compile(r"[\u0590-\u05FF]")),
    "ru": ("Cyrillic", re.compile(r"[\u0400-\u052F]")),
    "uk": ("Cyrillic", re.compile(r"[\u0400-\u052F]")),
    "bg": ("Cyrillic", re.compile(r"[\u0400-\u052F]")),
    "el": ("Greek", re.compile(r"[\u0370-\u03FF]")),
    "ja": ("Japanese", re.compile(r"[\u3040-\u30FF\u31F0-\u31FF\u3400-\u9FFF]")),
    "zh": ("Han", re.compile(r"[\u3400-\u9FFF]")),
    "ko": ("Hangul", re.compile(r"[\u1100-\u11FF\u3130-\u318F\uAC00-\uD7AF]")),
    "hi": ("Devanagari", re.compile(r"[\u0900-\u097F]")),
    "mr": ("Devanagari", re.compile(r"[\u0900-\u097F]")),
    "ne": ("Devanagari", re.compile(r"[\u0900-\u097F]")),
    "bn": ("Bengali", re.compile(r"[\u0980-\u09FF]")),
    "th": ("Thai", re.compile(r"[\u0E00-\u0E7F]")),
    "ka": ("Georgian", re.compile(r"[\u10A0-\u10FF]")),
    "hy": ("Armenian", re.compile(r"[\u0530-\u058F]")),
}


@dataclass(frozen=True)
class MultilingualQaResult:
    """Conservative language QA; semantic correctness still needs human review."""

    status: str
    target_language: str
    source_language: str | None
    mixed_source: bool
    expected_script: str | None = None
    script_ratio: float | None = None
    detected_language: str | None = None
    detection_confidence: float | None = None
    copy_through_ids: tuple[str, ...] = ()
    likely_source_leftover_ids: tuple[str, ...] = ()
    unexpected_script_ids: tuple[str, ...] = ()
    checks: dict[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    inline_spacing_ids: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ProfessionalQaIssue:
    cue_id: str
    origin: str
    severity: str
    code: str
    message: str


@dataclass(frozen=True)
class ProfessionalQaReport:
    mode: str
    profile: dict[str, Any] = field(default_factory=dict)
    issues: tuple[ProfessionalQaIssue, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "profile": self.profile,
            "issues": [asdict(issue) for issue in self.issues],
        }


def _timestamp_seconds(value: str) -> float | None:
    match = re.match(r"(?:(\d+):)?(\d+):(\d+)[,.](\d+)", value.strip())
    if not match:
        return None
    hours = int(match.group(1) or 0)
    fraction = float("0." + match.group(4))
    return hours * 3600 + int(match.group(2)) * 60 + int(match.group(3)) + fraction


def numeric_tokens(value: str) -> tuple[str, ...]:
    normalized = "".join(
        str(unicodedata.decimal(character)) if character.isdecimal() else character
        for character in value
    )
    return tuple(re.findall(r"\d+(?:[.,]\d+)*", normalized))


def dialogue_turns(value: str) -> int:
    with_breaks = re.sub(r"<ASS_BREAK_\d+>|\\[Nn]", "\n", value)
    with_breaks = re.sub(r"<(?:INLINE_)?TAG_\d+>|[\u200e\u200f\u061c\u2066-\u2069\u202a-\u202e]", "", with_breaks)
    return sum(
        bool(re.match(r"\s*[-–—]\s*\S", line))
        for line in with_breaks.splitlines()
    )


def professional_subtitle_qa(
    doc: SubtitleDocument,
    translations: dict[str, str],
    *,
    mode: str = "normal",
    target_language: str = "auto",
    profile: ReadabilityProfile | None = None,
    for_selection: bool = False,
    multilingual_qa: MultilingualQaResult | None = None,
) -> ProfessionalQaReport:
    """Classify source observations separately from translation regressions."""
    mode = mode if mode in {"relaxed", "normal", "pro"} else "normal"
    profile = profile or resolve_readability_profile(target_language)
    strictness = {"relaxed": 1.30, "normal": 1.12, "pro": 1.0}[mode]
    cps_limit = profile.characters_per_second * strictness
    expansion_limit = profile.target_expansion * strictness
    cpl_limit = round(profile.characters_per_line * strictness)
    issues: list[ProfessionalQaIssue] = []
    # Final reporting only. Never feed copied fragments to retry selection.
    if (multilingual_qa and not for_selection and not multilingual_qa.mixed_source
            and multilingual_qa.source_language == "en" and multilingual_qa.target_language == "ar"):
        issues.extend(_fragment_issue(uid) for uid in multilingual_qa.likely_source_leftover_ids)
    if multilingual_qa and not for_selection:
        issues.extend(inline_spacing_issue(uid) for uid in multilingual_qa.inline_spacing_ids)
    consistency: dict[str, dict[str, list[str]]] = {}
    target_collisions: dict[str, dict[str, list[str]]] = {}
    for unit in doc.units:
        start, end = unit_time_bounds(doc, unit)
        begin, finish = _timestamp_seconds(start), _timestamp_seconds(end)
        if begin is None or finish is None:
            continue
        duration = finish - begin
        if duration <= 0:
            if duration == 0 and doc.format == "srt":
                issues.append(ProfessionalQaIssue(unit.id, "source", "warning", "zero-duration", "source cue has zero duration; timing preserved"))
                continue
            issues.append(ProfessionalQaIssue(unit.id, "pipeline", "error", "invalid-duration", "cue end time is not after its start time"))
            continue
        source_value = unit.text
        translated_value = translations.get(unit.id, unit.original_text)
        if displaced_edge_break(unit, translated_value):
            issues.append(ProfessionalQaIssue(unit.id, "translation", "warning", "displaced-edge-break",
                "An originally nonempty line is empty. Review this cue without moving protected breaks automatically."))
        if punctuation_edge(unit, translated_value):
            issues.append(ProfessionalQaIssue(unit.id, "translation", "warning", "punctuation-only-line",
                "A line containing words now contains only punctuation. Check the line break."))
        if FRAGMENT_PADDING in cue_issues(source_value, translated_value, target_language):
            issues.append(ProfessionalQaIssue(unit.id, "translation", "warning", "punctuation-only-fragment",
                "A word became punctuation only. Review adjacent fragments together."))
        source_value = with_hard_spaces(source_value, unit.tags)
        translated_value = with_hard_spaces(translated_value, unit.tags)
        source = visible_text(source_value)
        translated = visible_text(translated_value)
        if numeric_tokens(source) != numeric_tokens(translated):
            issues.append(ProfessionalQaIssue(
                unit.id, "translation", "warning", "numeric-content-changed",
                "numeric notation differs; verify the value (digits may have been written as words)",
            ))
        bracket_pairs = (("[", "]"), ("{", "}"))
        # Parentheses: names are written as (Name) by default, so extra balanced pairs are expected.
        # A lost parenthesis or an unbalanced pair is still a change worth checking.
        source_round = source.replace("\uff08", "(").replace("\uff09", ")")
        translated_round = translated.replace("\uff08", "(").replace("\uff09", ")")
        round_changed = (
            translated_round.count("(") != translated_round.count(")")
            or translated_round.count("(") < source_round.count("(")
            or translated_round.count(")") < source_round.count(")")
        )
        if round_changed or any(
            source.count(left) != translated.count(left)
            or source.count(right) != translated.count(right)
            for left, right in bracket_pairs
        ):
            issues.append(ProfessionalQaIssue(
                unit.id, "translation", "warning", "bracket-balance-changed",
                "translation changed paired bracket/parenthesis structure",
            ))
        source_turns = dialogue_turns(source_value)
        target_turns = dialogue_turns(translated_value)
        if source_turns >= 2 and target_turns < 2:
            issues.append(ProfessionalQaIssue(
                unit.id, "translation", "warning", "dual-speaker-dialogue-lost",
                "source has multiple dialogue turns but the translation does not",
            ))
        source_key = " ".join(source.casefold().split())
        target_key = " ".join(translated.casefold().split())
        if source_key and target_key:
            consistency.setdefault(source_key, {}).setdefault(target_key, []).append(unit.id)
            if len(target_key) >= 8:
                target_collisions.setdefault(target_key, {}).setdefault(source_key, []).append(unit.id)
        source_cps = len(source) / duration
        translated_cps = len(translated) / duration
        source_lines, source_longest, source_balance = line_metrics(source_value)
        target_lines, target_longest, target_balance = line_metrics(translated_value)
        dense_source = is_dense_source(unit, duration)
        # Inherited timing is source evidence. A five-minute "Hi" or a dense
        # title crawl may be unusual, but translation did not create it.
        if (
            duration < profile.minimum_duration
            or duration > profile.maximum_duration
            or source_cps > cps_limit
            or source_lines > profile.maximum_lines
            or source_longest > cpl_limit
        ):
            kind = "dense/title-card source cue" if dense_source else "source cue"
            issues.append(ProfessionalQaIssue(
                unit.id, "source", "info", "unusual-source-readability",
                f"{kind}: {duration:.1f}s, {source_cps:.1f} chars/s, "
                f"{source_lines} line(s), longest line {source_longest}",
            ))
        expansion = len(translated) / max(1, len(source))
        materially_worse = (
            translated_cps > max(cps_limit, source_cps * 1.25)
            or target_longest > max(cpl_limit, round(source_longest * 1.25))
            or target_lines > max(profile.maximum_lines, source_lines)
        )
        # Dense title cards and crawls can legitimately exceed normal dialogue
        # limits. Only report the translation when it materially worsens them.
        if translated_cps > cps_limit and (
            (expansion > expansion_limit and not dense_source) or materially_worse
        ):
            issues.append(ProfessionalQaIssue(
                unit.id, "translation", "warning", "reading-speed-regression",
                f"translation reads at {translated_cps:.1f} chars/s "
                f"(source {source_cps:.1f}, profile {cps_limit:.1f})",
            ))
        if expansion > expansion_limit and materially_worse:
            issues.append(ProfessionalQaIssue(
                unit.id, "translation", "warning", "translation-expansion",
                f"translation expanded {expansion:.1f}x over the source",
            ))
        if target_lines > profile.maximum_lines and target_lines > source_lines:
            issues.append(ProfessionalQaIssue(
                unit.id, "translation", "warning", "too-many-lines",
                f"translation has {target_lines} lines; profile maximum is "
                f"{profile.maximum_lines}",
            ))
        if target_longest > cpl_limit and target_longest > source_longest * 1.20:
            issues.append(ProfessionalQaIssue(
                unit.id, "translation", "warning", "long-target-line",
                f"translation longest line is {target_longest} characters; "
                f"profile limit is {cpl_limit}",
            ))
        if (
            target_lines == 2
            and target_balance < profile.line_balance_ratio
            and source_balance >= profile.line_balance_ratio
        ):
            issues.append(ProfessionalQaIssue(
                unit.id, "translation", "info", "unbalanced-target-lines",
                f"target line balance is {target_balance:.0%}; profile minimum is "
                f"{profile.line_balance_ratio:.0%}",
            ))
        if source and not translated:
            issues.append(ProfessionalQaIssue(unit.id, "pipeline", "error", "empty-translation", "non-empty source cue became empty"))
    for targets in consistency.values():
        if len(targets) <= 1:
            continue
        affected = [cue_id for cue_ids in targets.values() for cue_id in cue_ids]
        for cue_id in affected:
            issues.append(ProfessionalQaIssue(
                cue_id, "translation", "info", "inconsistent-repeated-source",
                "identical source text has conflicting translations",
            ))
    for target, sources in target_collisions.items():
        if len(sources) < 3 or (for_selection and short_reply(target, sources)):
            continue
        affected = [cue_id for cue_ids in sources.values() for cue_id in cue_ids]
        if len(affected) < 3:
            continue
        for cue_id in affected:
            issues.append(ProfessionalQaIssue(
                cue_id, "translation", "info", "suspicious-identical-target",
                "several different source cues share the same target translation",
            ))
    return ProfessionalQaReport(mode, profile.as_dict(), tuple(issues))


def _visible_qa_text(text: str) -> str:
    text = re.sub(r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>|\{[^{}]*\}", " ", text)
    return ASS_LITERAL_CONTROL_RE.sub(" ", text).strip()


def presentation_control_sequence(text: str) -> tuple[str, ...]:
    """Return presentation controls in exact source order for structural QA."""
    return tuple(match.group(0) for match in PRESENTATION_CONTROL_RE.finditer(text))


def is_removable_inline_emphasis(value: str) -> bool:
    """Return whether a control contains only inline emphasis markup.

    ASS toggles and SRT/WebVTT ``i``, ``b``, ``u``, and ``s`` tags are safe to
    remove. Alignment, positioning, drawing, karaoke, color, font, and
    animation tags are intentionally excluded because they can carry semantic
    or structural meaning. The narrow policy is designed for RTL dialogue
    where partial emphasis spans can break joining or reorder a bound suffix.
    """

    normalized = value.strip()
    return bool(
        ASS_INLINE_EMPHASIS_RE.fullmatch(normalized)
        or HTML_INLINE_EMPHASIS_RE.fullmatch(normalized)
    )


_SPACING_CONTROL = re.compile(f"({_PUNCTUATION_TOKEN_RE.pattern})")


def _edge_letters(text: str, *, left: bool) -> str:
    """Nearest letters, ignoring vowel marks within a word and Arabic elongation."""
    letters = []
    for char in reversed(text) if left else iter(text):
        if char == "ـ" or unicodedata.category(char).startswith("M"):
            continue
        if not char.isalpha():
            break
        letters.append(char)
    return "".join(reversed(letters) if left else letters)


def _likely_join(left: str, right: str) -> bool:
    if not right[:1].isalpha() or right.startswith("ـ") or left.endswith("ـ"):
        return False  # A mark on its base letter or a deliberate joining stroke.
    before = _edge_letters(left, left=True)
    after = _edge_letters(right, left=False)
    if min(len(before), len(after)) < 2:
        return False
    # Require a common script with word spaces even when the track language is unknown.
    script = unicodedata.name(before[-1], "").partition(" ")[0]
    if script not in {"ARABIC", "LATIN", "CYRILLIC", "GREEK"}:
        return False
    if not unicodedata.name(after[0], "").startswith(script + " "):
        return False
    if script == "ARABIC":
        # Conjunction + preposition/article, future prefix, and attached pronouns.
        if re.fullmatch(r"[وف]?(?:[بكلس]|[بك]?ال|لل|سأ)", before):
            return False
        if re.fullmatch(r"ني|نا|ها|هما|هم|هن|كما|كم|كن", after):
            return False
    return True


def suspicious_inline_spacing(source: str, translated: str, target_language: str = "auto") -> bool:
    """Advisory only. Compare restored cue text at matching runs of emphasis controls."""
    if ("<" not in source and "{" not in source) or script_language(target_language) in {
        "ja", "zh", "ko", "th", "km", "lo", "my",
    }:
        return False
    src = _SPACING_CONTROL.split(strip_bidi_presentation_controls(source))
    dst = _SPACING_CONTROL.split(strip_bidi_presentation_controls(translated))
    if src[1::2] != dst[1::2]:
        return False
    # A lost span or a switch moved onto/off a cue edge makes alignment uncertain.
    if any(bool(a.strip()) != bool(b.strip()) for a, b in zip(src[::2], dst[::2])):
        return False
    i = 1
    while i < len(src):
        start = i
        i += 2
        if not is_removable_inline_emphasis(src[start]):
            continue
        while i < len(src) and not src[i-1].strip() and is_removable_inline_emphasis(src[i]):
            i += 2
        left, right = src[start-1], src[i-1]
        spaced = left != left.rstrip() or right != right.lstrip() or any(src[start+1:i-1:2])
        if (spaced and _edge_letters(left.rstrip(), left=True) and right.lstrip()[:1].isalpha()
                and not any(dst[start+1:i-1:2]) and _likely_join(dst[start-1], dst[i-1])):
            return True
    return False


def strip_rtl_inline_style_placeholders(
    unit: TranslationUnit,
    translated: str,
    target_language: str,
    mode: str = "off",
) -> str:
    """Remove safe-to-drop emphasis placeholders for an RTL target."""

    normalized_mode = str(mode or "off").strip().casefold()
    if normalized_mode not in RTL_INLINE_STYLE_CLEANUP_MODES:
        raise ValueError(f"unsupported RTL inline style cleanup mode: {mode}")
    language = script_language(target_language)
    if normalized_mode != "emphasis" or language not in RTL_TARGET_LANGUAGES:
        return translated
    result = translated
    removable = {
        placeholder
        for placeholder, value in unit.tags.items()
        if not placeholder.startswith("__") and is_removable_inline_emphasis(value)
    }
    # A model may correctly turn an emphasized English object pronoun into an
    # Arabic bound suffix. Keep those suffixes joined to their host before the
    # generic boundary cleanup below.
    for opening in removable:
        for closing in removable:
            result = re.sub(
                rf"(?<=[\u0600-\u06ff]){re.escape(opening)}"
                rf"(ني|نا|هم|هن|ها|ه|ك){re.escape(closing)}",
                r"\1",
                result,
            )
    for placeholder, value in unit.tags.items():
        if not placeholder.startswith("__") and is_removable_inline_emphasis(value):
            # Removing a misplaced style boundary between two Arabic words
            # must not glue them together (for example ``استفزازأنا``).
            result = re.sub(
                rf"(?<=[\u0600-\u06ff]){re.escape(placeholder)}"
                rf"(?=[\u0600-\u06ff])",
                " ",
                result,
            )
            result = result.replace(placeholder, "")
    result = re.sub(r"[ \t]{2,}", " ", result)
    result = re.sub(r"[ \t]+([،؛؟.!,:;])", r"\1", result)
    return result


def strip_rtl_ass_inline_emphasis(
    output_text: str,
    target_language: str,
    mode: str = "off",
) -> str:
    """Strip removable ASS/SRT/WebVTT emphasis after reconstruction.

    Post-rebuild cleanup is required for emphasis blocks that originally sat
    at the beginning of a cue: ASS parsing keeps those outside provider text
    and automatically restores them during reconstruction.
    """

    normalized_mode = str(mode or "off").strip().casefold()
    if normalized_mode not in RTL_INLINE_STYLE_CLEANUP_MODES:
        raise ValueError(f"unsupported RTL inline style cleanup mode: {mode}")
    language = script_language(target_language)
    if normalized_mode != "emphasis" or language not in RTL_TARGET_LANGUAGES:
        return output_text
    return strip_inline_emphasis(output_text)


def strip_inline_emphasis(output_text: str) -> str:
    output_text = re.sub(
        r"\{(?:\\(?:i|b|u|s)-?\d+)+\}", "", output_text,
        flags=re.IGNORECASE,
    )
    return re.sub(r"</?(?:i|b|u|s)>", "", output_text, flags=re.IGNORECASE)


def style_control_sequence(
    text: str,
    *,
    ignore_inline_emphasis: bool = False,
) -> tuple[str, ...]:
    """Return ordered style controls, excluding movable ASS line breaks."""
    return tuple(
        control for control in presentation_control_sequence(text)
        if ASS_LITERAL_CONTROL_RE.fullmatch(control) is None
        and not (ignore_inline_emphasis and is_removable_inline_emphasis(control))
    )


def _normalized_visible(text: str) -> str:
    return " ".join(_visible_qa_text(text).casefold().split())


# Ignore parts of addresses, identifiers and hyphenated product codes.
_LATIN_WORD = re.compile(r"(?<![\w@/#.-])[A-Za-z]{3,}(?![\w@/-]|\.\w|:\S)")


def _copied_word_in_arabic(source: str, visible: str) -> bool:
    """Advisory only. Look for standalone lowercase copies, including sentence-initial source words."""
    if not any(c.isalpha() and ARABIC_RE.fullmatch(c) for c in visible):
        return False
    candidates = {s for s in _LATIN_WORD.findall(visible) if s.islower()}
    if not candidates:
        return False
    text = _visible_qa_text(source)
    return any(
        m[0].lower() in candidates
        and (m[0].islower() or (m[0].istitle() and not any(c.isalpha() for c in text[:m.start()])))
        for m in _LATIN_WORD.finditer(text)
    )


def _copied_english_phrase(source: str, visible: str) -> bool:
    """Require three adjacent words with at least two distinct lowercase words."""
    def phrases(text: str):
        for run in re.finditer(r"\b[A-Za-z]+(?:\s+[A-Za-z]+){2,}\b", text):
            words = run[0].split()
            for i in range(len(words) - 2):
                phrase = words[i:i + 3]
                if len({w for w in phrase if w.islower()}) >= 2:
                    yield tuple(w.casefold() for w in phrase)

    candidates = set(phrases(visible))
    return bool(candidates) and any(phrase in candidates for phrase in phrases(_visible_qa_text(source)))


def _likely_source_leftover(source: str, translated: str, source_code: str, target_code: str) -> bool:
    source_spec = SCRIPT_SPECS.get(source_code)
    target_spec = SCRIPT_SPECS.get(target_code)
    visible = _visible_qa_text(translated)
    if source_code == "en" and target_code == "ar" and _copied_word_in_arabic(source, visible):
        return True
    if source_spec:
        source_letters = sum(1 for char in source_spec[1].findall(visible)
                             if not target_spec or not target_spec[1].fullmatch(char))
        if source_letters:
            target_letters = len(target_spec[1].findall(visible)) if target_spec else 0
            return source_letters >= 3 and source_letters > target_letters * 0.25

    if source_code == "en" and target_code != "en":
        return _copied_english_phrase(source, visible)
    source_words = WORD_RE.findall(_visible_qa_text(source))
    translated_words = WORD_RE.findall(visible)
    if not source_words or not translated_words:
        return False
    eligible = {
        word.casefold() for word in source_words
        if len(word) >= 3 and not word[0].isupper() and not word.isupper()
    }
    matches = [word for word in translated_words if word.casefold() in eligible]
    return len(matches) >= 3 and len(matches) / max(1, len(translated_words)) >= 0.6


def _has_unexpected_script(text: str, target_code: str, target_pattern: re.Pattern[str]) -> bool:
    """Flag clear script leakage while allowing capitalized names and acronyms."""
    visible = _visible_qa_text(text)
    joined = "".join(char for char in unicodedata.normalize("NFC", visible)
                     if unicodedata.category(char) != "Mn")
    def latin_letter(char: str) -> bool:
        return char.isalpha() and "LATIN" in unicodedata.name(char, "")
    for left, right in zip(joined, joined[1:]):
        if (
            (latin_letter(left) and right.isalpha() and target_pattern.fullmatch(right))
            or (latin_letter(right) and left.isalpha() and target_pattern.fullmatch(left))
        ):
            return True
    # Transliteration fragments may be joined through punctuation, e.g.
    # جين'an. They are still one mixed-script word, unlike a separate Latin
    # name, an uppercase acronym (بـ-GPS), or a one-letter variable.
    for match in re.finditer(r"[^\W\d_]+(?:['’\-‐‑][^\W\d_]+)+", joined):
        pieces = re.split(r"['’\-‐‑]", match.group())
        if any(any(target_pattern.fullmatch(char) for char in piece) for piece in pieces) and any(
            len(piece) >= 2 and piece.islower() and all(latin_letter(char) for char in piece)
            for piece in pieces
        ):
            return True
    for char in visible:
        if not char.isalpha() or target_pattern.fullmatch(char):
            continue
        if any(pattern.fullmatch(char) for _name, pattern in SCRIPT_SPECS.values()):
            return True
    return bool(
        ENGLISH_SHORT_CLAUSE_RE.search(visible)
        or ENGLISH_INTERJECTION_LEFTOVER_RE.search(visible)
    ) or any(
        len(word) >= 4 and word.islower() for word in ENGLISH_WORD_RE.findall(visible)
    )


def review_script_hint(text: str, language: str) -> bool:
    """Reuse the normal QA script detector as advisory evidence, not a verdict."""
    code = script_language(language)
    spec = SCRIPT_SPECS.get(code)
    return bool(spec and _has_unexpected_script(text, code, spec[1]))


def evaluate_multilingual_qa(
    doc: SubtitleDocument,
    output_text: str,
    *,
    source_language: str | None = None,
    target_language: str = "auto",
    mixed_source: bool = False,
    target_profile: str = "universal",
) -> MultilingualQaResult:
    """Evaluate target script/language and conservative source-copy signals."""
    target = script_language(target_language)
    source = script_language(source_language) if source_language else None
    checks = {
        "structure": "evaluated",
        "copy_through": "evaluated",
        "source_leftovers": "not-evaluated" if not source or source == "auto" or mixed_source else "evaluated",
        "unexpected_scripts": "not-evaluated",
        "target_language": "not-evaluated",
        "profile": "evaluated" if target_profile == "arabic-media" and target == "ar" else "not-evaluated",
        "semantic_correctness": "not-evaluated",
    }
    if target == "auto":
        return MultilingualQaResult(
            status="not-evaluated", target_language=target, source_language=source,
            mixed_source=mixed_source, checks=checks,
            warnings=("target-language QA not evaluated because target is Auto",),
        )
    try:
        parsed = parse_subtitle_text(output_text, doc.output_ext)
    except Exception:
        return MultilingualQaResult(
            status="not-evaluated", target_language=target, source_language=source,
            mixed_source=mixed_source, checks=checks,
            warnings=("target-language QA not evaluated because output could not be parsed",),
        )

    def same_timing(src: TranslationUnit, dst: TranslationUnit) -> bool:
        return all(src.tags.get(k) == dst.tags.get(k) for k in ("__start__", "__end__"))

    warnings: list[str] = []
    aligned = aligned_units(doc, parsed)
    pairs = list(zip(doc.units, aligned))
    if len(aligned) != len(parsed.units):
        # A verified opening note shifts parser IDs. Only matching timings
        # authorize source comparisons and exemptions for literal text.
        pairs = [(src, dst) for src, dst in pairs if same_timing(src, dst)]
        if len(pairs) != len(aligned):
            warnings.append("cue timings differ after the translator note; skipped unmatched source comparisons")
    copy_ids = tuple(
        source_unit.id for source_unit, output_unit in pairs
        if _normalized_visible(source_unit.text)
        and _normalized_visible(source_unit.text) == _normalized_visible(output_unit.text)
    )
    leftover_ids = tuple(
        source_unit.id for source_unit, output_unit in pairs
        if source and source != "auto" and source != target and not mixed_source
        and source_unit.id not in copy_ids
        and _likely_source_leftover(source_unit.text, output_unit.text, source, target)
    )
    if copy_ids and not mixed_source:
        warnings.append(f"{len(copy_ids)} cue(s) appear copied through unchanged: {', '.join(copy_ids[:10])}")
    if leftover_ids:
        warnings.append(f"{len(leftover_ids)} cue(s) may contain source-language leftovers: {', '.join(leftover_ids[:10])}")
    spacing_ids = tuple(
        src.id for src, dst in pairs
        if same_timing(src, dst)
        and suspicious_inline_spacing(src.original_text, dst.original_text, target)
    ) if len(doc.units) == len(aligned) else ()
    if spacing_ids:
        warnings.append(f"{len(spacing_ids)} cue(s) may be missing a space across inline emphasis: "
                        f"{', '.join(spacing_ids[:10])}")

    visible = "\n".join(_visible_qa_text(unit.text) for unit in aligned)
    expected_script = None
    script_ratio = None
    detected_language = None
    detection_confidence = None
    script_spec = SCRIPT_SPECS.get(target)
    unexpected_script_ids: tuple[str, ...] = ()
    if script_spec:
        expected_script, pattern = script_spec
        letters = [char for char in visible if char.isalpha()]
        script_ratio = round(sum(1 for char in letters if pattern.fullmatch(char)) / len(letters), 6) if letters else 0.0
        checks["target_language"] = "evaluated"
        checks["unexpected_scripts"] = "evaluated"
        def script_sample(source_unit, output_unit):
            # A literal allowed by this source cue (e.g. a Hebrew label the
            # viewer must type) is not leakage. Mask only that many occurrences.
            sample = output_unit.text
            if source_unit is not None:
                for key, value in source_unit.tags.items():
                    if not key.startswith("<INLINE_TAG_") or not value:
                        continue
                    if value.lower().startswith("<ruby>") and value in output_unit.original_text:
                        # The target parser sees individual base/reading tags,
                        # not the source's single protected dictionary lemma.
                        for fragment in re.split(r"<[^<>]+>", value):
                            if fragment:
                                sample = sample.replace(fragment, " ", 1)
                    elif not value.startswith("<"):
                        sample = sample.replace(value, " ", 1)
            return sample

        source_by_output = {dst.id: src for src, dst in pairs}
        unexpected_script_ids = tuple(
            source_by_output[unit.id].id if unit.id in source_by_output else str(index)
            for index, unit in enumerate(aligned, 1)
            if _has_unexpected_script(script_sample(source_by_output.get(unit.id), unit), target, pattern)
        )
        if script_ratio < 0.55:
            warnings.append(f"expected {expected_script} target script but observed ratio is {script_ratio:.0%}")
        if unexpected_script_ids:
            warnings.append(
                f"{len(unexpected_script_ids)} cue(s) contain unexpected script leakage: "
                f"{', '.join(unexpected_script_ids[:10])}"
            )
    elif not target.startswith("ar-"):  # Language detection cannot assess romanized Arabic.
        qa_units = [
            TranslationUnit(str(index), unit.text, unit.text)
            for index, unit in enumerate(aligned, 1)
        ]
        try:
            candidates, _sampled, _mixed = detect_unit_languages(qa_units)
        except RuntimeError:
            candidates = ()
        if candidates:
            detected_language = candidates[0].code
            detection_confidence = candidates[0].confidence
            checks["target_language"] = "evaluated"
            if detected_language != target and detection_confidence >= 0.70:
                warnings.append(
                    f"target-language detector expected {target} but observed {detected_language} "
                    f"at {detection_confidence:.0%} confidence"
                )

    status = "warning" if warnings else (
        "passed" if checks["target_language"] == "evaluated" else "not-evaluated"
    )
    return MultilingualQaResult(
        status=status,
        target_language=target,
        source_language=source,
        mixed_source=mixed_source,
        expected_script=expected_script,
        script_ratio=script_ratio,
        detected_language=detected_language,
        detection_confidence=detection_confidence,
        copy_through_ids=copy_ids,
        likely_source_leftover_ids=leftover_ids,
        inline_spacing_ids=spacing_ids,
        unexpected_script_ids=unexpected_script_ids,
        checks=checks,
        warnings=tuple(warnings),
    )

# Only lowercase function words are useful in isolation in Arabic dialogue.
# Names, acronyms and genre vocabulary are not evidence of a failed translation.
_ENGLISH_FUNCTION_WORDS = {
    "the", "and", "for", "you", "your", "are", "was", "were", "with", "that", "this", "from", "have", "has",
}


def _english_function_words(visible: str) -> list[str]:
    return [w for w in _LATIN_WORD.findall(visible) if w in _ENGLISH_FUNCTION_WORDS]


def _vtt_credit_class(text: str, header: list[str]) -> str:
    # Only selectors and markup count. Translated prose must not change the
    # class between the validation template and the rendered document.
    base = "nyx-translator-credit"
    if base not in text:
        return base
    markup = "\n".join(header + INLINE_TAG_RE.findall(text))
    used = set(re.findall(rf"\.({base}(?:-[0-9]+)?)", markup))
    name = base
    suffix = 1
    while name in used:
        name = f"{base}-{suffix}"
        suffix += 1
    return name


def add_translator_note_to_output(
    output_text: str, subtitle_format: str, note_text: str = DEFAULT_TRANSLATOR_NOTE, *, visible: bool = True,
) -> str:
    """SRT only supports cues. ASS and WebVTT also support metadata."""
    note_text = note_text.strip()
    fmt = subtitle_format.lower().lstrip(".")
    if fmt == "srt":
        return decorate_srt(output_text, note_text if visible else "")
    if visible and not note_text:
        return output_text
    note_start = 0.0
    note_end = 3.0
    has_metadata = has_authored_marker(output_text, fmt)
    has_visible_note = not visible
    if visible and has_metadata and fmt in {"ass","ssa","vtt","webvtt"}:
        has_visible_note = authored_credit_id(parse_subtitle_text(output_text, "." + fmt)) is not None

    def srt_time(seconds: float, separator: str = ",") -> str:
        milliseconds = max(0, round(seconds * 1000))
        hours, remainder = divmod(milliseconds, 3_600_000)
        minutes, remainder = divmod(remainder, 60_000)
        whole_seconds, millis = divmod(remainder, 1000)
        return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d}{separator}{millis:03d}"

    def ass_time(seconds: float) -> str:
        centiseconds = max(0, round(seconds * 100))
        hours, remainder = divmod(centiseconds, 360_000)
        minutes, remainder = divmod(remainder, 6_000)
        whole_seconds, cents = divmod(remainder, 100)
        return f"{hours}:{minutes:02d}:{whole_seconds:02d}.{cents:02d}"

    if fmt in {"ass", "ssa"}:
        lines = physical_lines(output_text)
        if not has_metadata:
            script_info = next(
                (index for index, line in enumerate(lines) if line.strip().casefold() == "[script info]"),
                -1,
            )
            lines.insert(script_info + 1 if script_info >= 0 else 0, f"; {NYX_TRANSLATION_METADATA}")
        if not has_visible_note:
            events_index = next(
                (index for index, line in enumerate(lines) if line.strip().casefold() == "[events]"),
                -1,
            )
            format_index = next(
                (
                    index for index in range(events_index + 1, len(lines))
                    if lines[index].strip().casefold().startswith("format:")
                ),
                -1,
            )
            fields = (
                [part.strip() for part in lines[format_index].split(":", 1)[1].split(",")]
                if format_index >= 0 else
                ["Layer", "Start", "End", "Style", "Name", "MarginL", "MarginR", "MarginV", "Effect", "Text"]
            )
            values = {
                "layer": "0", "marked": "Marked=0", "start": ass_time(note_start),
                "end": ass_time(note_end), "style": "Default", "name": "Nyx Translator", "actor": "Nyx Translator",
                "marginl": "0", "marginr": "0", "marginv": "0",
                "effect": "nyx-translator-credit", "text": ass_credit_override(lines) + note_text,
            }
            note_line = "Dialogue: " + ",".join(values.get(field.casefold(), "") for field in fields)
            event_indexes = [
                index for index, line in enumerate(lines)
                if index > events_index and line.strip().casefold().startswith(("dialogue:", "comment:"))
            ]
            insert_at = event_indexes[0] if event_indexes else (format_index + 1 if format_index >= 0 else len(lines))
            # A custom label in an abbreviated format can lack the identifying
            # fields for review. Avoid duplicating our exact generated event.
            if not (has_metadata and insert_at < len(lines) and lines[insert_at] == note_line):
                lines.insert(insert_at, note_line)
        return "\n".join(lines) + ("\n" if output_text.endswith("\n") else "")
    if fmt in {"vtt", "webvtt"}:
        lines = physical_lines(output_text)
        # Header text and all header metadata form one block. STYLE and REGION
        # must also precede the first cue, including our optional credit.
        insert_at = next((i for i, line in enumerate(lines) if parse_srt_timestamp(line)), len(lines))
        if 0 < insert_at < len(lines) and lines[insert_at - 1].strip() and not (
                insert_at == 1 and lines[0].startswith("WEBVTT")):
            insert_at -= 1
        blocks: list[str] = []
        if not has_metadata:
            blocks.append(f"NOTE {NYX_TRANSLATION_METADATA}")
        if not has_visible_note:
            credit_class = _vtt_credit_class(output_text, lines[:insert_at])
            blocks.append(f"STYLE\n::cue(.{credit_class}) {{ font-size: 70%; }}")
            blocks.append(
                "nyx-translator-note\n"
                f"{srt_time(note_start, '.')} --> {srt_time(note_end, '.')} line:5% position:50% align:center\n"
                f"<c.{credit_class}>{escape_visible(note_text)}</c>"
            )
        if blocks:
            if insert_at and lines[insert_at - 1].strip():
                blocks.insert(0, "")
            lines[insert_at:insert_at] = ["\n\n".join(blocks), ""]
        return "\n".join(lines) + "\n"
    return output_text

def target_texts(doc, translations, target_language):
    """Renderer-only direction controls never enter provider or checkpoint state."""
    return {u.id: stabilize_rtl_bidi_presentation(
                translations[u.id], target_language, tags=u.tags, ass=doc.format == "ass")
            for u in doc.units if u.id in translations}


def finalize_output(doc, output, intended, target_language, general, trace, result: ValidationResult, *, validated):
    """Check serialized player text after local layout, credit and RTL transformations."""
    from nyx_ai_translator.subtitles.ass import set_ass_auto_base_direction

    visible = bool(general.get("add_translator_note"))
    note = general.get("translator_note_text", DEFAULT_TRANSLATOR_NOTE) if visible else ""
    auto = (general.get("rtl_ass_auto_direction") and doc.format == "ass"
            and script_language(target_language) in RTL_TARGET_LANGUAGES)

    def decorate(text):
        text = add_translator_note_to_output(text, doc.output_ext, note, visible=visible)
        return set_ass_auto_base_direction(text) if auto else (text, 0)

    original = output
    output, changed = decorate(original)
    if auto and trace is not None:
        trace["rtl_ass_auto_direction"] = {"styles_changed": changed}
    serialized = doc.serialize(output)
    if not result.ok:
        return serialized
    if validated:
        canonical = serialized.replace(doc.newline, "\n")
        if not doc.final_newline:
            canonical += "\n"
        if canonical == original:
            return serialized

    # Credits and ASS direction may change the shell. Bilingual and name
    # formatting may have rebuilt the payloads since the last validation.
    template, _ = decorate("\n".join(doc.original_lines) + "\n")
    try:
        reference = parse_subtitle_text(doc.serialize(template), doc.output_ext)
        actual = parse_subtitle_text(serialized, doc.output_ext)
    except ValueError:
        result.errors.append("could not parse the final subtitle")
    else:
        offset = len(reference.units) - len(doc.units)
        if offset not in ({0, 1} if visible else {0}):
            result.errors.append("translator credit changed the subtitle cue count")
        else:
            expected = {ref.id: intended[u.id] for u, ref in zip(doc.units, reference.units[offset:]) if u.id in intended}
            result.errors.extend(structure_errors(reference, actual, expected))
    result.ok = not result.errors
    return serialized


def normalize_rtl_terminal_punctuation(
    source: str,
    translated: str,
    target_language: str,
) -> str:
    """Move provider-reversed terminal punctuation back to the logical end.

    This is deliberately source-aware.  A leading ellipsis or exclamation is
    preserved when the source also starts that way; Nyx only repairs a target
    line that begins with terminal punctuation while the corresponding source
    clearly ends with terminal punctuation.  No bidi control characters are
    injected into the subtitle file.
    """
    language = script_language(target_language)
    if language not in RTL_TARGET_LANGUAGES or not translated:
        return translated

    marker_re = re.compile(r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>|\{[^{}]*\}")
    break_re = re.compile(r"(<ASS_BREAK_\d+>|\\[Nn]|\n)")
    source_parts = break_re.split(source)
    translated_parts = break_re.split(translated)
    source_lines = source_parts[::2] or [source]
    translated_lines = translated_parts[::2] or [translated]
    translated_breaks = translated_parts[1::2]
    if len(source_lines) != len(translated_lines):
        # A translator-introduced line break has no source segment boundary to
        # align against; preserve the cue-level terminal punctuation behavior.
        source_lines = [source]
        translated_lines = [translated]
        translated_breaks = []
    repaired: list[str] = []
    for index, line in enumerate(translated_lines):
        source_line = source_lines[index] if len(source_lines) == len(translated_lines) else source
        source_visible = marker_re.sub("", source_line).strip()
        source_terminal = TERMINAL_PUNCTUATION_RE.search(source_visible)
        source_leading = re.match(r"^[!?؟؛،,.:…]+", source_visible)
        match = LEADING_TERMINAL_PUNCTUATION_RE.match(line)
        repaired_line = line
        if (
            match is None
            or source_terminal is None
            or source_leading is not None
            or not RTL_SCRIPT_RE.search(match.group("body"))
        ):
            pass
        else:
            body_match = TRAILING_PLACEHOLDER_RE.match(match.group("body").rstrip())
            if body_match is not None and not TERMINAL_PUNCTUATION_RE.search(
                marker_re.sub("", body_match.group("body")).rstrip()
            ):
                repaired_line = (
                    f"{match.group('space')}{body_match.group('body').rstrip()}"
                    f"{body_match.group('suffix')}{match.group('punct')}"
                )
        body_match = TRAILING_PLACEHOLDER_RE.match(repaired_line.rstrip())
        if body_match is not None and RTL_SCRIPT_RE.search(body_match.group("body")):
            repaired_line = (
                SPACE_BEFORE_TERMINAL_PUNCTUATION_RE.sub("", body_match.group("body"))
                + body_match.group("suffix")
            )
        repaired.append(repaired_line)
    result: list[str] = []
    for index, line in enumerate(repaired):
        result.append(line)
        if index < len(translated_breaks):
            result.append(translated_breaks[index])
    return "".join(result)


def _line_break(token: str, tags: dict[str, str] | None, ass: bool) -> bool:
    if not _PUNCTUATION_BREAK_RE.fullmatch(token):
        return False
    if token.startswith("\\"):
        return ass
    return not tags or tags.get(token) != r"\h"


def arabic_script_punctuation(text: str, target_language: str, *,
                              tags: dict[str, str] | None = None, ass: bool = True) -> str:
    """Owner rule (2026-12-05): a simple list replaces English punctuation with Arabic in Arabic-script lines.

    ``?`` -> ``\u061f``, ``,`` -> ``\u060c``, ``;`` -> ``\u061b``. Only on lines that contain Arabic letters, and
    only when the mark belongs to the Arabic sentence: the nearest letter before it is Arabic, or it closes the
    line or is followed by Arabic (``... Conan?`` at the end of an Arabic line). A comma between digits
    (``1,000``), marks inside a Latin phrase, ASS override blocks, tags and placeholders are never touched.
    Local, idempotent, no provider tokens.
    """
    language = script_language(target_language)
    if language not in ARABIC_PUNCTUATION_LANGUAGES or not _ARABIC_LETTER_RE.search(text or ""):
        return text
    kind: list[str | None] = [None] * len(text)
    for token in _PUNCTUATION_TOKEN_RE.finditer(text):
        # Literal \N separates punctuation contexts even outside ASS. Only
        # the renderer decides whether it creates a visual line.
        label = "break" if _line_break(token[0], tags, True) else "token"
        for position in range(token.start(), token.end()):
            kind[position] = label
    # Line spans (between breaks) that contain an Arabic letter outside tokens.
    arabic_line: list[bool] = [False] * len(text)
    start = 0
    for end in [i for i, k in enumerate(kind) if k == "break"] + [len(text)]:
        has_arabic = any(kind[i] is None and _ARABIC_LETTER_RE.match(text[i]) for i in range(start, end))
        for i in range(start, end):
            arabic_line[i] = has_arabic
        start = end + 1

    def letter(i: int, step: int) -> str:
        while 0 <= i < len(text) and kind[i] != "break":
            if kind[i] is None and (_ARABIC_LETTER_RE.match(text[i]) or _LATIN_OR_DIGIT_RE.match(text[i])):
                return "arabic" if _ARABIC_LETTER_RE.match(text[i]) else "latin"
            i += step
        return "edge"

    out = list(text)
    for i, char in enumerate(text):
        if char not in ARABIC_PUNCTUATION or kind[i] is not None or not arabic_line[i]:
            continue
        if char == "," and 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit():
            continue
        before, after = letter(i - 1, -1), letter(i + 1, 1)
        if before == "arabic" or (before in {"latin", "edge"} and after in {"arabic", "edge"}):
            out[i] = ARABIC_PUNCTUATION[char]
    return "".join(out)


def stabilize_rtl_bidi_presentation(
    translated: str,
    target_language: str,
    *, tags: dict[str, str] | None = None, ass: bool = True,
) -> str:
    """Give each rendered RTL subtitle line an explicit RTL direction.

    ASS/libass and many SRT players otherwise keep an LTR line base, so Latin names, numbers and end
    punctuation in an Arabic line land on the wrong side. Playback verification:
    an RLE..PDF pair around each visual line showed mixed Arabic/Latin lines in the right order in PotPlayer
    (own renderer) and VLC (libass 0.17.1, the engine of Plex/Jellyfin/Kodi) for both SRT and ASS; the
    former boundary RLM marks did not, and RLI..PDI showed as boxes in PotPlayer.
    Arabic-script targets also get Arabic punctuation (``arabic_script_punctuation``).

    This runs after translation, costs no provider tokens, and is idempotent.
    """
    language = script_language(target_language)
    if language not in RTL_TARGET_LANGUAGES or not RTL_SCRIPT_RE.search(translated):
        return translated
    text = arabic_script_punctuation(translated, language, tags=tags, ass=ass)
    return anchor_rtl_lines(text, tags=tags, ass=ass)


def anchor_rtl_lines(translated: str, marks: str = "embedding", *,
                     tags: dict[str, str] | None = None, ass: bool = True) -> str:
    """Wrap each RTL visual line in RLE..PDF (``marks="rlm"`` keeps a reopened file's old RLM style)."""
    def anchor(piece: str) -> str:
        if not RTL_SCRIPT_RE.search(piece):
            # Older bilingual output could put one embedding across both lines.
            if piece.count(RIGHT_TO_LEFT_EMBEDDING) != piece.count(POP_DIRECTIONAL_FORMATTING):
                return piece.replace(RIGHT_TO_LEFT_EMBEDDING, "").replace(POP_DIRECTIONAL_FORMATTING, "")
            return piece
        # Normalize Nyx's former RLE/PDF output when an existing subtitle is
        # reopened, then keep ASS override tags before the direction marker.
        cleaned = piece.replace(RIGHT_TO_LEFT_EMBEDDING, "").replace(
            POP_DIRECTIONAL_FORMATTING, ""
        )
        cleaned = cleaned.strip(RIGHT_TO_LEFT_MARK)
        leading = re.match(r"^(?:\{[^{}]*\})*", cleaned)
        prefix = leading.group(0) if leading else ""
        body = cleaned[len(prefix):].strip(RIGHT_TO_LEFT_MARK)
        if not body:
            return cleaned
        if marks == "rlm":
            return f"{prefix}{RIGHT_TO_LEFT_MARK}{body}{RIGHT_TO_LEFT_MARK}"
        return f"{prefix}{RIGHT_TO_LEFT_EMBEDDING}{body}{POP_DIRECTIONAL_FORMATTING}"

    # Scan whole tokens so e.g. a backslash in an override cannot split the tag.
    stabilized: list[str] = []
    start = 0
    for token in _PUNCTUATION_TOKEN_RE.finditer(translated):
        if _line_break(token[0], tags, ass):
            stabilized.extend((anchor(translated[start:token.start()]), token[0]))
            start = token.end()
    stabilized.append(anchor(translated[start:]))
    return "".join(stabilized)


def suspicious_english_leftovers(doc: SubtitleDocument, output_text: str) -> list[tuple[str, str, list[str]]]:
    """Return Arabic output lines that still contain likely untranslated English words.

    Proper nouns/acronyms can be legitimate in subtitles, so this intentionally
    focuses on common lowercase English words that should normally be translated.
    """
    try:
        parsed = parse_subtitle_text(output_text, doc.output_ext)
    except Exception:
        return []
    leftovers: list[tuple[str, str, list[str]]] = []
    for unit in parsed.units:
        words = _english_function_words(_visible_qa_text(unit.text))
        if words:
            leftovers.append((unit.id, unit.text, sorted(set(words), key=str.lower)))
    return leftovers

def arabic_letter_ratio(text: str) -> float:
    letters = re.findall(r"[A-Za-z\u0600-\u06FF]", text)
    if not letters:
        return 0.0
    arabic_count = sum(1 for ch in letters if ARABIC_RE.match(ch))
    return arabic_count / len(letters)

def ass_required_tag_values(doc: SubtitleDocument) -> list[str]:
    required: list[str] = []
    if doc.format not in {"ass", "ssa"}:
        return required
    for unit in doc.units:
        for key, value in unit.tags.items():
            if key.startswith("__"):
                continue
            if value and value not in required:
                required.append(value)
    return required


def required_presentation_values(
    unit: TranslationUnit,
    rtl_inline_style_cleanup: str = "off",
) -> list[str]:
    """Return every protected styling/control marker required by one cue."""
    cleanup = str(rtl_inline_style_cleanup or "off").strip().casefold()
    return [
        value
        for key, value in unit.tags.items()
        if not key.startswith("__")
        and value
        and not (cleanup == "emphasis" and is_removable_inline_emphasis(value))
    ]

def unit_time_bounds(doc: SubtitleDocument, unit: TranslationUnit) -> tuple[str, str]:
    if unit.cue_index is not None and 0 <= unit.cue_index < len(doc.cues):
        cue = doc.cues[unit.cue_index]
        return str(cue.get("start", "")), str(cue.get("end", ""))
    return unit.tags.get("__start__", ""), unit.tags.get("__end__", "")

def added_forbidden_controls(before: str, after: str) -> bool:
    return bool(Counter(FORBIDDEN_CONTROL_RE.findall(after)) - Counter(FORBIDDEN_CONTROL_RE.findall(before)))


def unit_review_severity(
    unit: TranslationUnit,
    translated: str,
    validation: ValidationResult,
    target_language: str = "ar",
    source_language: str | None = None,
    mixed_source: bool = False,
    rtl_inline_style_cleanup: str = "off",
    domain_pack: str = "none",
    marker_reference: TranslationUnit | None = None,
    *,
    check_copy: bool = True,
) -> tuple[str, str]:
    hard_errors: list[str] = []
    unit_warnings: list[str] = []
    # Judge words only: the cue's own restored markup (e.g. <font face="Trebuchet MS">)
    # is not untranslated text or script leakage.
    words = translated
    for key, value in unit.tags.items():
        if not key.startswith("__") and value:
            words = words.replace(value, " ")
    if unit.text.strip() and not translated.strip():
        hard_errors.append("empty translation")
    if translated.count("\ufffd") > unit.original_text.count("\ufffd"):
        hard_errors.append("replacement character in translation")
    if added_forbidden_controls(unit.original_text, translated):
        hard_errors.append("forbidden control character in translation")
    source = script_language(source_language) if source_language else None
    target = script_language(target_language)
    if (
        check_copy and source and source not in {"auto", target} and not mixed_source
        and _normalized_visible(unit.text)
        and _normalized_visible(unit.text) == _normalized_visible(translated)
    ):
        unit_warnings.append("translation copied through unchanged")
    if target == "ar":
        visible = _visible_qa_text(words)
        latin_line = (
            visible.isascii() and ENGLISH_WORD_RE.search(visible)
            and not re.fullmatch(r"\W*[A-Z]{3,}\W*", visible)
        )
        if (_english_function_words(visible) or latin_line
                or (source == "en" and not mixed_source and _copied_english_phrase(unit.text, visible))):
            unit_warnings.append("likely untranslated English leftover")
        unit_warnings.extend(semantic_media_quality_issues(
            unit.text, words, domain_pack=domain_pack,
        ))
    elif source and source not in {"auto", target} and not mixed_source:
        if _likely_source_leftover(unit.text, translated, source, target):
            unit_warnings.append("likely source-language leftover")
    script_spec = SCRIPT_SPECS.get(target)
    if script_spec and _has_unexpected_script(words, target, script_spec[1]):
        unit_warnings.append("unexpected script leakage")
    from nyx_ai_translator.pipeline.output_guards import cue_issues as output_cue_issues
    unit_warnings.extend(f"output check: {issue}" for issue in output_cue_issues(unit.text, words, target))
    for key, value in (marker_reference or unit).tags.items():
        if key.startswith("__"):
            continue
        if (
            str(rtl_inline_style_cleanup or "off").strip().casefold() == "emphasis"
            and is_removable_inline_emphasis(value)
        ):
            continue
        if value and value not in translated:
            hard_errors.append(f"missing subtitle styling/control marker: {value}")
    severity = "error" if hard_errors else ("warning" if unit_warnings else "ok")
    return severity, "; ".join(hard_errors + unit_warnings)


def arabic_ambiguous_gender_issue(
    source: str,
    translated: str,
    *,
    source_language: str | None = "en",
) -> str | None:
    """Flag overt feminine carryover only where English gender remains unclear.

    This deliberately checks a small set of productive Arabic agreement shapes
    rather than attempting speaker identification or maintaining a lexicon of
    feminine words.  It is a selective-review trigger, not a deterministic
    rewrite.
    """

    if script_language(source_language) != "en":
        return None
    first_person = bool(ENGLISH_FIRST_PERSON_RE.search(source))
    second_person = bool(ENGLISH_SECOND_PERSON_RE.search(source))
    implicit_second_person = bool(ENGLISH_IMPERATIVE_RE.search(source))
    if not (first_person or second_person or implicit_second_person):
        return None
    if ENGLISH_CLEAR_FEMALE_RE.search(source) or ENGLISH_FEMALE_ADDRESSEE_RE.search(source):
        return None

    if ARABIC_EXPLICIT_FEMININE_RE.search(translated):
        return "possible feminine carryover on a source-ambiguous human referent"
    if second_person and ARABIC_SECOND_PERSON_FEMININE_VERB_RE.search(translated):
        return "possible feminine carryover on a source-ambiguous human referent"
    if implicit_second_person and _has_arabic_feminine_imperative(translated):
        return "possible feminine carryover on a source-ambiguous human referent"
    predicate_source = (
        first_person and ENGLISH_FIRST_PERSON_PREDICATE_RE.search(source)
    ) or (
        second_person and ENGLISH_SECOND_PERSON_PREDICATE_RE.search(source)
    )
    if predicate_source and _has_direct_arabic_feminine_predicate(translated):
        return "possible feminine carryover on a source-ambiguous human referent"
    return None


def _has_arabic_feminine_imperative(translated: str) -> bool:
    """Detect an overt feminine imperative only for source-side commands."""

    tokens = []
    for raw_token in re.findall(r"[\u0621-\u064A\u064B-\u065F]+", translated):
        token = re.sub(r"[\u064B-\u065F\u0670]", "", raw_token)
        if token:
            tokens.append(token)
    ignored = {
        "رجاء",
        "الرجاء",
        "يرجى",
        "من",
        "فضلك",
        "لا",
    }
    for token in tokens:
        if token in ignored:
            continue
        # An attached first-person object suffix ends in ـني for both genders:
        # أعطني ("give me", masculine addressee) versus أعطيني (feminine).
        # Remove that suffix before deciding whether the imperative stem itself
        # carries the feminine ـي ending.
        if token.endswith("ني"):
            stem = token[:-2]
            return len(stem) >= 4 and stem.endswith("ي")
        return len(token) >= 4 and token.endswith("ي")
    return False


def _has_direct_arabic_feminine_predicate(translated: str) -> bool:
    """Check only the first predicate token, not later feminine Arabic nouns."""

    for marker in ARABIC_PREDICATE_MARKER_RE.finditer(translated):
        clause = re.split(r"[.!؟\n]", translated[marker.end():], maxsplit=1)[0][:60]
        for raw_token in re.findall(r"[\u0621-\u064A\u064B-\u065F]+", clause):
            token = re.sub(r"[\u064B-\u065F\u0670]", "", raw_token)
            if not token:
                continue
            if token in ARABIC_PREDICATE_FILLERS:
                continue
            if token in ARABIC_NON_PREDICATE_LINKS:
                break
            return token.endswith("ة")
    return False

def summary_issues(trace: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep cue details in reports, but summarize each advisory finding once."""
    multilingual = trace.get("multilingual_qa") or {}
    covered = {
        "source-fragment": set(multilingual.get("likely_source_leftover_ids") or ()),
        "inline-spacing": set(multilingual.get("inline_spacing_ids") or ()),
    } if multilingual.get("warnings") else {}
    issues = (trace.get("professional_qa") or {}).get("issues") or ()
    return [issue for issue in issues
            if issue.get("cue_id") not in covered.get(issue.get("code"), ())]


def inline_spacing_issue(uid: str) -> ProfessionalQaIssue:
    return ProfessionalQaIssue(uid, "translation", "warning", "inline-spacing",
                               "Possible missing space across inline emphasis.")


def _fragment_issue(uid: str) -> ProfessionalQaIssue:
    return ProfessionalQaIssue(uid, "translation", "warning", "source-fragment",
                               "likely source-language leftover")


def write_review_csv(
    path: Path,
    doc: SubtitleDocument,
    translations: dict[str, str],
    validation: ValidationResult,
    provider: str,
    target_language: str = "ar",
    source_language: str | None = None,
    mixed_source: bool = False,
    professional_qa: ProfessionalQaReport | None = None,
    rtl_inline_style_cleanup: str = "off",
    *, generated: bool = False, protected: tuple[Path, ...] = (),
    style_reference: SubtitleDocument | None = None,
) -> Path:
    import io
    from nyx_ai_translator.storage import publication
    fields = ["id", "start", "end", "original", "translated", "severity", "warnings", "provider"]
    f = io.StringIO(newline="")
    writer = csv.DictWriter(f, fieldnames=fields)
    writer.writeheader()
    professional_by_id: dict[str, list[ProfessionalQaIssue]] = {}
    for issue in (professional_qa or ProfessionalQaReport("normal")).issues:
        professional_by_id.setdefault(issue.cue_id, []).append(issue)
    check_fragments = (professional_qa is None and not mixed_source
                       and script_language(source_language) == "en" and target_is_arabic(target_language))
    for index, unit in enumerate(doc.units):
        value = translations.get(unit.id, unit.original_text)
        translated = restore_tags(value, unit.tags)
        start, end = unit_time_bounds(doc, unit)
        severity, warnings = unit_review_severity(
            unit, translated, validation, target_language,
            source_language=source_language, mixed_source=mixed_source,
            rtl_inline_style_cleanup=rtl_inline_style_cleanup,
            marker_reference=style_reference.units[index] if style_reference else None,
        )
        readability = professional_by_id.get(unit.id, [])
        if professional_qa is None and suspicious_inline_spacing(unit.original_text, translated, target_language):
            readability.append(inline_spacing_issue(unit.id))
        if (check_fragments and _normalized_visible(unit.text) != _normalized_visible(value)
                and _likely_source_leftover(unit.text, value, "en", "ar")):
            readability.append(_fragment_issue(unit.id))
        if "likely untranslated English leftover" in warnings:
            readability = [i for i in readability if i.code != "source-fragment"]
        actionable = [
            issue for issue in readability
            if issue.origin != "source" and issue.severity in {"warning", "error"}
        ]
        if actionable:
            severity = (
                "error"
                if severity == "error"
                or any(issue.severity == "error" for issue in actionable)
                else "warning"
            )
        readability_notes = [
            f"{issue.origin} {issue.code}: {issue.message}"
            for issue in readability
        ]
        if readability_notes:
            warnings = "; ".join(
                item for item in (warnings, *readability_notes) if item
            )
        writer.writerow({
            "id": unit.id,
            "start": start,
            "end": end,
            "original": unit.original_text,
            "translated": translated,
            "severity": severity,
            "warnings": warnings,
            "provider": provider,
        })
    return publication.artifact("review", path, f.getvalue().encode("utf-8"),
                                generated=generated, protected=protected)

_TRANSPORT_TOKEN = re.compile(r"</?(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>|<NYX_LITERAL_[0-9a-f]+_\d+>")

def rewrite_damage(reference: str, candidate: str, *, draft: str | None = None) -> str:
    """Measurable losses common to review (source) and shortening (draft)."""
    if candidate.count("\ufffd") > reference.count("\ufffd") or added_forbidden_controls(reference, candidate):
        return "invalid character"
    if (presentation_control_sequence(reference) != presentation_control_sequence(candidate)
            or _TRANSPORT_TOKEN.findall(reference) != _TRANSPORT_TOKEN.findall(candidate)):
        return "markers changed"

    def numbers(text):
        return Counter(numeric_tokens(visible_text(_TRANSPORT_TOKEN.sub(" ", text))))

    original, revised = numbers(reference), numbers(candidate)
    if original != revised:
        # Review can keep existing differences (e.g. digits written as words)
        # or correct them. Check each value so one old warning cannot hide a new loss.
        previous = original if draft is None else numbers(draft)
        if (original - revised) - (original - previous) or (revised - original) - (previous - original):
            return "number dropped or changed"
    turns, new_turns = dialogue_turns(reference), dialogue_turns(candidate)
    if max(turns, new_turns) >= 2 and turns != new_turns:
        old_turns = turns if draft is None else dialogue_turns(draft)
        if not min(turns, old_turns) <= new_turns <= max(turns, old_turns):
            return "speaker turns changed"
    return ""


def cue_structure_changed(source, output, cleanup="off"):
    required = Counter(required_presentation_values(source, cleanup))
    return (any(output.original_text.count(marker) < count for marker, count in required.items())
            or Counter(_TRANSPORT_TOKEN.findall(source.original_text)) != Counter(_TRANSPORT_TOKEN.findall(output.original_text))
            or style_control_sequence(source.original_text, ignore_inline_emphasis=cleanup == "emphasis")
            != style_control_sequence(output.original_text, ignore_inline_emphasis=cleanup == "emphasis"))

def validate_output(
    doc: SubtitleDocument,
    output_text: str,
    target_language: str = "auto",
    *,
    source_language: str | None = None,
    mixed_source: bool = False,
    target_profile: str = "universal",
    multilingual_qa: MultilingualQaResult | None = None,
    strict_script_qa: bool = False,
    rtl_inline_style_cleanup: str = "off",
    style_reference: SubtitleDocument | None = None,
    expected_payloads: dict[str, str] | None = None,
) -> ValidationResult:
    errors: list[str] = []
    warnings: list[str] = []
    if not output_text.strip():
        errors.append("output is empty")
    try:
        parsed = parse_subtitle_text(output_text, doc.output_ext)
    except Exception as exc:
        errors.append(f"output is not parseable as {doc.output_ext}: {exc}")
        parsed = None
    if parsed is not None:
        errors.extend(structure_errors(doc, parsed, expected_payloads))
        empty_ids = [source_unit.id for source_unit, output_unit in zip(doc.units, parsed.units) if source_unit.text.strip() and not output_unit.text.strip()]
        if empty_ids:
            sample = ", ".join(empty_ids[:10])
            more = "..." if len(empty_ids) > 10 else ""
            errors.append(f"empty translated cue/event(s): {sample}{more}")
        modified_code = [s.id for s,t in zip(doc.units,parsed.units)
                         if "__verbatim__" in s.tags and s.original_text != t.original_text]
        if modified_code:
            errors.append("protected on-screen code changed: " + ", ".join(modified_code[:10]))
        missing_markers: list[str] = []
        style_units = style_reference.units if style_reference is not None else doc.units
        for source_unit, output_unit in zip(style_units, parsed.units):
            required = required_presentation_values(
                source_unit, rtl_inline_style_cleanup,
            )
            for value in set(required):
                if output_unit.original_text.count(value) < required.count(value):
                    missing_markers.append(f"#{source_unit.id}: {value}")
        if missing_markers:
            sample = ", ".join(missing_markers[:5])
            more = "..." if len(missing_markers) > 5 else ""
            errors.append(f"missing subtitle styling/control marker(s): {sample}{more}")
        reordered_controls = [
            source_unit.id
            for source_unit, output_unit in zip(style_units, parsed.units)
            if style_control_sequence(
                source_unit.original_text,
                ignore_inline_emphasis=rtl_inline_style_cleanup == "emphasis",
            )
            != style_control_sequence(
                output_unit.original_text,
                ignore_inline_emphasis=rtl_inline_style_cleanup == "emphasis",
            )
        ]
        if reordered_controls:
            sample = ", ".join(f"#{unit_id}" for unit_id in reordered_controls[:10])
            more = "..." if len(reordered_controls) > 10 else ""
            errors.append(f"subtitle styling/control sequence changed: {sample}{more}")
    if any(token in output_text for token in ["```", '"id"', "TRANSLATION_ERROR"]):
        warnings.append("output may contain provider/debug garbage")
    if "\ufffd" in output_text and (
        output_text.count("\ufffd") > sum(line.count("\ufffd") for line in doc.original_lines)
        or (parsed and any(payload(parsed, t).count("\ufffd") > payload(doc, s).count("\ufffd")
                           for s, t in zip(doc.units, parsed.units)))
    ):
        errors.append("output contains Unicode replacement character(s)")
    if FORBIDDEN_CONTROL_RE.search(output_text):
        added_controls = added_forbidden_controls("\n".join(doc.original_lines), output_text)
        affected = [s.id for s, t in zip(doc.units, parsed.units)
                    if added_forbidden_controls(payload(doc, s), payload(parsed, t))] if parsed else []
        if added_controls or affected:
            errors.append("output contains forbidden control character(s)" +
                          (" in cue(s): " + ", ".join(affected[:10]) if affected else ""))
    leaked = Counter(_TRANSPORT_TOKEN.findall(output_text)) - Counter(_TRANSPORT_TOKEN.findall("\n".join(doc.original_lines)))
    if parsed is not None:
        for source, rendered in zip(doc.units, parsed.units):
            leaked.update(Counter(_TRANSPORT_TOKEN.findall(rendered.original_text)) - Counter(_TRANSPORT_TOKEN.findall(source.original_text)))
    leaked_placeholders = sorted(leaked)
    if leaked_placeholders:
        errors.append(
            "output contains unresolved internal subtitle placeholder(s): "
            + ", ".join(leaked_placeholders[:5])
        )
    if parsed is not None:
        marked = [s.id for s, r in zip(doc.units, parsed.units) if leftover_marker(s.original_text, r.original_text)]
        if marked:
            errors.append("output contains leftover internal marker(s) such as ⟦…⟧ in cue(s): "
                          + ", ".join(marked[:10]) + ("..." if len(marked) > 10 else ""))
    elif leftover_marker("\n".join(doc.original_lines), output_text):
        errors.append("output contains leftover internal marker(s) such as ⟦…⟧")
    if target_is_arabic(target_language):
        if not ARABIC_RE.search(output_text) and any(u.text.strip() for u in doc.units):
            errors.append(_NO_ARABIC)
        quality_text = "\n".join(_visible_qa_text(unit.text) for unit in parsed.units) if parsed is not None else output_text
        ratio = arabic_letter_ratio(quality_text)
        if ratio and ratio < 0.55:
            warnings.append(f"Arabic quality warning: low Arabic ratio ({ratio:.0%})")
        leftovers = suspicious_english_leftovers(doc, output_text)
        if leftovers:
            sample = "; ".join(f"#{unit_id}: {', '.join(words[:3])}" for unit_id, _text, words in leftovers[:5])
            warnings.append(f"Arabic quality warning: {len(leftovers)} subtitle line(s) still contain likely untranslated English words ({sample})")
        morphology_ids = arabic_bound_morphology_issue_ids(doc, output_text)
        if morphology_ids:
            sample = ", ".join(f"#{unit_id}" for unit_id in morphology_ids[:10])
            more = "..." if len(morphology_ids) > 10 else ""
            errors.append(
                "Arabic bound morphology remains after repair: " + sample + more
            )
    qa = multilingual_qa or evaluate_multilingual_qa(
        doc, output_text,
        source_language=source_language,
        target_language=target_language,
        mixed_source=mixed_source,
        target_profile=target_profile,
    )
    for warning in qa.warnings:
        if warning not in warnings:
            warnings.append(warning)
    if strict_script_qa and qa.unexpected_script_ids:
        sample = ", ".join(f"#{unit_id}" for unit_id in qa.unexpected_script_ids[:10])
        more = "..." if len(qa.unexpected_script_ids) > 10 else ""
        errors.append(
            "target-language script leakage remains after repair: " + sample + more
        )
    return ValidationResult(ok=not errors, errors=errors, warnings=warnings)

_NO_ARABIC = "target is Arabic but output has no Arabic characters"
STYLE_ERRORS = ("missing subtitle styling/control marker", "subtitle styling/control sequence changed")


def final_repair_ids(doc, translations, output, result, multilingual, wraps, check):
    """Use complete cue evidence, never IDs parsed from truncated diagnostic messages."""
    script = "target-language script leakage remains after repair:"
    morphology = "Arabic bound morphology remains after repair:"
    local = ("empty translated cue/event(s):", "output contains Unicode replacement character",
             "output contains forbidden control character", "output contains unresolved internal subtitle placeholder",
             "output contains leftover internal marker", "empty protected display line")
    allowed = (script, morphology, _NO_ARABIC, *local)
    if wraps:
        # A blank SRT line can strand text and controls outside their cue.
        allowed += (*STYLE_ERRORS, "subtitle metadata changed or text stranded outside a cue")
    if not result.errors or any(not e.startswith(allowed) for e in result.errors):
        return set(), set(), set()
    leaks = set(multilingual.unexpected_script_ids) if any(e.startswith(script) for e in result.errors) else set()
    bound = set(arabic_bound_morphology_issue_ids(doc, output)) if any(
        e.startswith(morphology) for e in result.errors) else set()
    ids = set(wraps)
    if wraps or any(e.startswith(local) for e in result.errors):
        # Inspect what survived local cleanup, not discarded transport tokens.
        parsed = parse_subtitle_text(output, doc.output_ext)
        for unit, target in zip(doc.units, parsed.units):
            text = payload(parsed, target)
            if ((unit.text.strip() and not target.text.strip()) or text.count("\ufffd") > payload(doc, unit).count("\ufffd")
                    or added_forbidden_controls(payload(doc, unit), text)
                    or leftover_marker(unit.original_text, target.original_text)
                    or Counter(_TRANSPORT_TOKEN.findall(text)) - Counter(_TRANSPORT_TOKEN.findall(unit.original_text))):
                ids.add(unit.id)
        if not ids:
            return set(), set(), set()
        # Diagnose only. If removing the suspect renderings leaves unrelated
        # damage (including metadata), a paid retry cannot fix the document.
        trial = {**translations, **{u.id: u.text for u in doc.units if u.id in ids}}
        _, _, remaining, _ = check(trial, False)
        if any(not e.startswith((_NO_ARABIC, morphology)) for e in remaining.errors):
            return set(), set(), set()
    return ids | leaks | bound, leaks, bound


def free_translation_leftover_score(source: str, translated: str, target_language: str) -> int:
    """Score likely untranslated source words left by a basic free provider."""
    if not target_is_arabic(target_language):
        return 0
    visible = _visible_qa_text(translated)
    source_words = {w.lower() for w in _LATIN_WORD.findall(_visible_qa_text(source)) if not w.isupper()}
    count = sum(w in source_words for w in _english_function_words(visible))
    return count or int(_copied_english_phrase(source, visible))


def align_protected_style_translation(
    translated: str,
    opening: str,
    closing: str,
    translated_span: str,
) -> str:
    """Move one ASS placeholder pair around its independently translated phrase."""
    pair = re.compile(re.escape(opening) + r"(.*?)" + re.escape(closing), re.DOTALL)
    before_sequence = _TRANSPORT_TOKEN.findall(translated)
    if not pair.search(translated):
        return translated
    unwrapped = pair.sub(lambda match: match.group(1), translated, count=1)

    needle = re.sub(r"<[^>]+>", "", translated_span).strip(" \t\r\n.,!?؟؛:…")
    if not needle:
        return translated

    # Keep the existing Arabic article and diacritic tolerance, moving only
    # complete, unambiguous spans. Never replace the actual dialogue.
    def arabic_base(word: str) -> str:
        return re.sub(r"[\u064b-\u065f\u0670]", "", word).removeprefix("ال")

    arabic = r"[\u0600-\u06ff]+"
    base = arabic_base(needle) if re.fullmatch(arabic, needle) else None
    matches = re.finditer(arabic if base is not None else re.escape(needle), unwrapped)
    eligible = [m for m in matches if (base is None or arabic_base(m[0]) == base)
                and whole_span(unwrapped, m.start(), m.end())
                and len(re.findall(r"<(?:TAG|INLINE_TAG)_\d+>", unwrapped[:m.start()])) % 2 == 0]
    if len(eligible) != 1:
        return translated
    start, end = eligible[0].span()
    aligned = unwrapped[:start] + opening + unwrapped[start:end] + closing + unwrapped[end:]
    if (_TRANSPORT_TOKEN.findall(aligned) == before_sequence
            and aligned.replace(opening, "", 1).replace(closing, "", 1) == unwrapped):
        return aligned
    return translated


def repair_arabic_line_break_prefixes(translated: str) -> str:
    """Attach a stranded prefix to the following Arabic word, not the prior line.

    Keep every break token and its order. Do not cross style markers, quoted
    letters, Latin text, numbers, or move a suffix whose host is uncertain.
    """
    boundary = r"(?:<ASS_BREAK_\d+>|\\[Nn]|\n)"
    word = r"[\u0621-\u064a][\u064b-\u065f]*[\u0621-\u064a]"
    # سأ is a future/conjugation prefix, not an independent Arabic word.
    # Do not extend this to ست/سن/سي: they can be numbers, nouns, or letters.
    prefix = r"(?:سأ|وسأ|[وفبكلس]|ال)"
    # A comma or sentence terminator before the stranded conjunction does not
    # change its attachment to the next word. Require an Arabic word before
    # that punctuation so quoted isolated letters remain untouched.
    translated = re.sub(
        rf"([\u0621-\u064a\u064b-\u065f][،,؛;:.!?؟…\-–—]+) *({prefix})ـ? *({boundary}) *(?={word})",
        lambda m: m[1] + m[3] + m[2],
        translated,
    )
    translated = re.sub(
        rf"(?<=[\u0621-\u064a\u064b-\u065f]) +({prefix})ـ? *({boundary}) *(?={word})",
        lambda m: m[2] + m[1],
        translated,
    )
    return re.sub(
        rf"({boundary}) *({prefix})ـ? +(?={word})",
        lambda m: m[1] + m[2],
        translated,
    )


def refine_arabic_media_translation(
    source: str, translated: str, target_language: str,
    domain_pack: str | None = "none",
) -> str:
    """Repair Arabic line breaks. Source and domain arguments remain for compatibility."""
    if not target_is_arabic(target_language):
        return translated
    return repair_arabic_line_break_prefixes(translated)


def semantic_media_quality_issues(
    source: str,
    translated: str,
    *,
    domain_pack: str = "none",
) -> list[str]:
    """Report stranded Arabic clitics and suffixes independently of source wording."""
    issues: list[str] = []
    if re.search(
        r"(?:^|[\s،,؛;:.!?؟…\-–—])(?:سأ|وسأ|[وفبكلس]|ال)ـ?\s*(?:<ASS_BREAK_\d+>|\\[Nn]|\n)"
        # An Arabic preposition followed by a number/acronym (e.g. لـ 200)
        # is valid typography, not an Arabic word split across the break.
        r"|(?:<ASS_BREAK_\d+>|\\[Nn]|\n)\s*(?:سأ|وسأ|[وفبكلس]|ال)ـ?"
        r"(?:[ \t]+(?=[\u0621-\u064a])|$)",
        translated,
    ):
        issues.append("Arabic bound clitic stranded across subtitle line break")
    if re.search(
        r"[\u0621-\u064a]{2,}\s*(?:<ASS_BREAK_\d+>|\\[Nn])\s*"
        r"(?:ني|نا|ها|ه|ك)(?=\s|[،؛؟.!,:]|$)",
        translated,
    ):
        issues.append("Arabic bound suffix stranded across subtitle line break")
    return issues


def arabic_bound_morphology_issue_ids(
    doc: SubtitleDocument,
    output_text: str,
) -> tuple[str, ...]:
    """Return cues with an Arabic clitic/suffix stranded across a line break."""

    try:
        parsed = parse_subtitle_text(output_text, doc.output_ext)
    except Exception:
        return ()
    issue_prefixes = (
        "Arabic bound clitic stranded across subtitle line break",
        "Arabic bound suffix stranded across subtitle line break",
    )
    return tuple(
        source.id
        for source, target in zip(doc.units, parsed.units)
        if any(
            issue.startswith(issue_prefixes)
            for issue in semantic_media_quality_issues(source.text, target.text)
        )
    )
