"""One builder for per-cue evidence and the rules for who sees it.

Every hint Nyx attaches to a cue (speaker, approved cast, scene terms, reply
evidence, retry/repair flags, wrap requirements) is declared here once. The
consumers read it only through this module:

* API prompt messages and agent cue notes: :func:`cue_item` (the agent notes
  are derived from the same prompt payload);
* agent batch context: :func:`reply_evidence_by_id`;
* privacy receipt: :func:`hint_counts`;
* translation memory context fingerprint: :func:`fingerprint_key`;
* in-run deduplication key: :func:`dedup_evidence`.

A hint sent to a model must also be disclosed, fingerprinted and part of the
dedup key, unless ``covered_by`` explains why that consumer is already correct.
``tests/test_phase23_gate4_cue_evidence.py`` enforces this for every hint.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.agreement import arabic_agreement_hint


@dataclass(frozen=True)
class CueHint:
    """First-pass evidence carried in one unit tag."""

    name: str
    tag: str
    prompt_key: str | None  # key in the API prompt item / agent cue notes; None = never sent to an LLM
    privacy_field: str | None  # PrivacyReceipt counter
    fingerprint_label: str | None  # translation-memory context fingerprint label
    in_dedup_key: bool
    normalize_in_dedup: bool = False
    covered_by: dict[str, str] = field(default_factory=dict)  # consumer -> why omitting it is correct


SPEAKER = CueHint("speaker", "__speaker__", "speaker", "speaker_context_cues", "speakers", True,
                  normalize_in_dedup=True)
CAST = CueHint("cast", "__project_cast__", "cast_for_this_cue", "cast_cues", "cast", True)
REPLY = CueHint("reply_evidence", "__reply_evidence__", "reply_evidence", "reply_evidence_cues", "reply", True)
SCENE_TERMS = CueHint("scene_terms", "__scene_terms__", "terms_for_this_cue", "scene_term_cues", "terms", True)
STYLE = CueHint("style", "__style__", None, None, None, True, normalize_in_dedup=True, covered_by={
    "prompt": "ASS style names stay local; listed in the receipt's remains_local",
    "privacy": "never transmitted",
    "fingerprint": "never transmitted, so it cannot change a stored translation",
})
DEEPL_CONTEXT = CueHint("deepl_context", "__deepl_context__", None, None, None, True, covered_by={
    "prompt": "sent only to DeepL as its native context field, never in an LLM prompt",
    "privacy": "disclosed as context_characters for DeepL",
    "fingerprint": "built from the previous/next cue text, which the fingerprint already includes",
})

FIRST_PASS_HINTS: tuple[CueHint, ...] = (SPEAKER, CAST, REPLY, SCENE_TERMS, STYLE, DEEPL_CONTEXT)
PrivacyCounters: tuple[str, ...] = tuple(h.privacy_field for h in FIRST_PASS_HINTS if h.privacy_field)
# Persisted in translation-memory rows: this order must never change.
_FINGERPRINT_ORDER: tuple[CueHint, ...] = (SCENE_TERMS, CAST, REPLY)

# Retry/repair evidence: set only on a rejected draft, never stored in memory.
SHORTEN_DRAFT = "__shorten_draft__"  # Phase 24 Gate 7: {"draft": text, "limit": visible characters}
REVIEW_TRANSLATION = "__review_translation__"
REVIEW_STRICT = "__review_strict__"
REVIEW_SCRIPT_LEAKAGE = "__review_script_leakage__"
REVIEW_GLOSSARY = "__review_glossary__"
REVIEW_ARABIC_GENDER = "__review_arabic_gender__"
REVIEW_ARABIC_GENDER_CONTEXT = "__review_arabic_gender_context__"
REVIEW_ARABIC_MORPHOLOGY = "__review_arabic_morphology__"
REVIEW_ADDRESS = "__review_address__"
REQUIRED_WRAP_LINES = "__required_wrap_lines__"
REJECTED_WRAP = "__rejected_wrap__"
# Phase 24 Gate 3: the validator's exact reason for rejecting the previous answer, and up to two source
# lines on each side of a re-asked cue (reference only, never translated or returned).
REJECTED_ANSWER = "__rejected_answer__"
REFERENCE_NEIGHBOURS = "__reference_neighbours__"


@dataclass
class ReviewFlags:
    """Which prompt sections the cue items require."""

    review_mode: bool = False
    strict_review: bool = False
    script_leakage_review: bool = False
    arabic_gender_review: bool = False
    arabic_morphology_review: bool = False
    address_review: bool = False


_NON_SPEAKER = re.compile(
    r"^(?:signs?|songs?|karaoke|lyrics?|titles?|typeset(?:ting)?|credits?|captions?|"
    r"screen|banner|logo|opening|ending|effect|drawing|sfx|fx|txt)(?:[\W_]*\d+)?$"
    r"|^(?:(?-i:OP|ED|TS)|(?:op|ed|ts)[\W_]*\d+)$"
    r"|(?:^|[\W_])(?:private|confidential|editorial|editor|notes?|todo|fixme|translator|"
    r"proofread|retime|internal|comment|ملاحظة|خاص)(?=$|[\W_])",
    re.IGNORECASE,
)


def speaker_label(value: str) -> str:
    """Outbound evidence only. Preserve the original label for local processing."""
    if not value:
        return ""
    # Keep spelling joiners in the hint but screen the joined spelling for hidden notes.
    value = value.replace("\u200e", "").replace("\u200f", "").replace("\u061c", "")
    screened = value.replace("\u200c", "").replace("\u200d", "")
    if any(unicodedata.category(c).startswith("C") for c in screened):
        return ""
    name = " ".join(value.split())
    if (len(name) > 64 or not any(c.isalpha() for c in name)
            or re.search(r"[<>{}\\/@:=\[\]]|(?:^|\s)www\.", screened, re.I)
            or _NON_SPEAKER.search(" ".join(screened.split()))):
        return ""
    return name


def _speaker(unit: TranslationUnit) -> str:
    return speaker_label(unit.tags.get(SPEAKER.tag, ""))


def reply_allowed(source_language: str, target_language: str) -> bool:
    """Reply evidence is English-source, Arabic-target evidence only."""
    source_code = normalize_language(source_language).casefold().split("-", 1)[0]
    return source_code == "en" and normalize_language(target_language).lower().split("-")[0] == "ar"


def cue_item(
    unit: TranslationUnit,
    flags: ReviewFlags,
    *,
    source_language: str,
    target_language: str,
    strict_arabic_gender: bool,
) -> dict[str, Any]:
    """The prompt item for one cue: its text plus every hint the model may use."""
    item: dict[str, Any] = {"id": unit.id, "text": unit.text}
    tags = unit.tags
    if tags.get("__sentence_first_spans__"):
        item["source_emphasis"] = tags["__sentence_first_spans__"]
    if tags.get(CAST.tag):
        item[CAST.prompt_key or ""] = json.loads(tags[CAST.tag])
    if tags.get(REQUIRED_WRAP_LINES):
        item["required_nonempty_lines"] = json.loads(tags[REQUIRED_WRAP_LINES])
        item["rejected_wrap"] = tags[REJECTED_WRAP]
    if reply_allowed(source_language, target_language) and tags.get(REPLY.tag):
        item[REPLY.prompt_key or ""] = json.loads(tags[REPLY.tag])
    if tags.get(SCENE_TERMS.tag):
        item[SCENE_TERMS.prompt_key or ""] = json.loads(tags[SCENE_TERMS.tag])
    speaker = _speaker(unit)
    if speaker:
        item[SPEAKER.prompt_key or ""] = speaker
    from .qa import dialogue_turns
    from .readability import with_hard_spaces
    turns = dialogue_turns(with_hard_spaces(unit.text, tags))
    if turns >= 2:
        item["dialogue_turns"] = turns
    if tags.get(REVIEW_SCRIPT_LEAKAGE):
        item["target_script_leakage"] = True
        flags.script_leakage_review = True
        flags.strict_review = True
    if strict_arabic_gender:
        agreement_hint = arabic_agreement_hint(unit.text, source_language)
        if agreement_hint:
            item["arabic_agreement"] = agreement_hint
    if tags.get(REVIEW_TRANSLATION) is not None:
        if tags.get(REVIEW_SCRIPT_LEAKAGE):
            # A hard script failure is a rejected answer, not a potentially
            # good draft that the semantic-review instructions may preserve.
            item["rejected_translation"] = tags[REVIEW_TRANSLATION]
        else:
            item["draft_translation"] = tags[REVIEW_TRANSLATION]
            flags.review_mode = True
        flags.strict_review = flags.strict_review or bool(tags.get(REVIEW_STRICT))
    if tags.get(REVIEW_GLOSSARY):
        item["approved_terminology_to_check"] = json.loads(tags[REVIEW_GLOSSARY])
    if tags.get(REVIEW_ARABIC_GENDER):
        item["arabic_gender_issue"] = tags[REVIEW_ARABIC_GENDER]
        raw_context = tags.get(REVIEW_ARABIC_GENDER_CONTEXT)
        if raw_context:
            try:
                item["nearby_source_context"] = json.loads(raw_context)
            except (TypeError, json.JSONDecodeError):
                item["nearby_source_context"] = raw_context
        flags.arabic_gender_review = True
    if tags.get(REVIEW_ADDRESS):
        item["address_check"] = json.loads(tags[REVIEW_ADDRESS])
        flags.address_review = True
    if tags.get(REVIEW_ARABIC_MORPHOLOGY):
        item["arabic_line_break_morphology"] = True
        flags.arabic_morphology_review = True
        flags.review_mode = True
        flags.strict_review = True
    if tags.get(REJECTED_ANSWER):
        item["previous_answer_rejected"] = tags[REJECTED_ANSWER]
    if tags.get(SHORTEN_DRAFT):
        shorten = json.loads(tags[SHORTEN_DRAFT])
        item["shorten_draft"] = shorten["draft"]
        item["shorten_limit_characters"] = shorten["limit"]
    if tags.get(REFERENCE_NEIGHBOURS):
        item["reference_only_neighbours"] = json.loads(tags[REFERENCE_NEIGHBOURS])
    return item


def reply_evidence_by_id(units: Iterable[TranslationUnit]) -> dict[str, Any]:
    return {u.id: json.loads(u.tags[REPLY.tag]) for u in units if u.tags.get(REPLY.tag)}


def hint_counts(units: Iterable[TranslationUnit]) -> dict[str, int]:
    """Receipt counters: how many cues carry each hint sent to a prompt-capable model."""
    unit_list = list(units)
    return {
        hint.privacy_field: sum(bool(_speaker(u) if hint == SPEAKER else u.tags.get(hint.tag)) for u in unit_list)
        for hint in FIRST_PASS_HINTS
        if hint.privacy_field
    }


def fingerprint_key(units: list[TranslationUnit], index: int, normalize: Callable[[str], str]) -> str:
    """Translation-memory context key (hashed by the caller). Persisted: keep stable."""
    window = range(max(0, index - 1), min(len(units), index + 2))
    text_key = "\n".join(normalize(units[i].text) for i in window if i != index)
    speakers = [(i - index, units[i].tags[SPEAKER.tag]) for i in window if units[i].tags.get(SPEAKER.tag)]
    if speakers:
        text_key += f"\0{SPEAKER.fingerprint_label}:" + repr(speakers)
    tags = units[index].tags
    for hint in _FINGERPRINT_ORDER:
        if tags.get(hint.tag):
            text_key += f"\0{hint.fingerprint_label}:" + tags[hint.tag]
    return text_key


def dedup_evidence(unit: TranslationUnit, normalize: Callable[[str], str], *, stacked: bool = False) -> tuple[str, ...]:
    """Hint values that must match before two identical cues share one translation."""
    return tuple(
        normalize(unit.tags.get(hint.tag, "")) if hint.normalize_in_dedup and not stacked else unit.tags.get(hint.tag, "")
        for hint in FIRST_PASS_HINTS
        if hint.in_dedup_key and not (stacked and hint is STYLE)
    )


def retry_unit(
    unit: TranslationUnit,
    draft: str,
    *,
    strict: bool = False,
    glossary: dict[str, Any] | None = None,
    script_leakage: bool = False,
    arabic_morphology: bool = False,
    arabic_gender_issue: str | None = None,
    arabic_gender_context: Any = None,
    address_issues: list[str] | None = None,
) -> TranslationUnit:
    """A copy of ``unit`` carrying the rejected draft and why QA rejected it."""
    tags = dict(unit.tags)
    tags[REVIEW_TRANSLATION] = draft
    if strict:
        tags[REVIEW_STRICT] = "1"
    if glossary:
        tags[REVIEW_GLOSSARY] = json.dumps(glossary, ensure_ascii=False)
    if script_leakage:
        tags[REVIEW_SCRIPT_LEAKAGE] = "1"
    if arabic_morphology:
        tags[REVIEW_ARABIC_MORPHOLOGY] = "1"
    if arabic_gender_issue is not None:
        tags[REVIEW_ARABIC_GENDER] = arabic_gender_issue
        tags[REVIEW_ARABIC_GENDER_CONTEXT] = json.dumps(arabic_gender_context, ensure_ascii=False, separators=(",", ":"))
    if address_issues:
        tags[REVIEW_ADDRESS] = json.dumps(address_issues, ensure_ascii=False)
    return TranslationUnit(unit.id, unit.text, unit.original_text, unit.line_index, unit.cue_index, tags)


def with_required_wrap(unit: TranslationUnit, required_lines: list[int], rejected: str) -> TranslationUnit:
    """A copy of ``unit`` asking for every displayed line to keep content."""
    return TranslationUnit(unit.id, unit.text, unit.original_text, unit.line_index, unit.cue_index,
                           {**unit.tags, REQUIRED_WRAP_LINES: json.dumps(required_lines), REJECTED_WRAP: rejected})
