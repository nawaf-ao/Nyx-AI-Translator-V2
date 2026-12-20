"""Quality-mode presets and selective semantic review targeting."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import asdict, dataclass

from nyx_ai_translator.languages import target_is_arabic
from nyx_ai_translator.models import SubtitleDocument, TranslationUnit, ValidationResult
from nyx_ai_translator.pipeline.cue_evidence import retry_unit, with_required_wrap
from nyx_ai_translator.pipeline.output_guards import short_reply
from nyx_ai_translator.pipeline.qa import (
    arabic_ambiguous_gender_issue,
    professional_subtitle_qa,
    review_script_hint,
    rewrite_damage,
    strip_rtl_inline_style_placeholders,
    unit_review_severity,
)
from nyx_ai_translator.pipeline.readability import ReadabilityProfile
from nyx_ai_translator.subtitles.ass import restore_tags


@dataclass(frozen=True)
class QualitySettings:
    name: str
    batch_token_budget: int
    context_memory: str
    qa_mode: str
    selective_semantic_review: bool

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


QUALITY_MODES = {
    "fast": QualitySettings("fast", 1500, "none", "relaxed", False),
    # Balanced sends nearby cues and recent pairs to prompt-capable models (core.py
    # keeps "none" for Free/DeepL/other non-prompt providers). Without them the
    # model cannot see who is being addressed (Phase 23, F10).
    "balanced": QualitySettings("balanced", 900, "smart", "normal", False),
    "refined": QualitySettings("refined", 600, "smart", "pro", True),
    # Phase 23 R8: Refined translation, then a full bilingual review of every cue
    # by the chosen reviewer. Suggestions wait for the user's accept/reject in the
    # review table; nothing is applied or overwritten automatically.
    "best": QualitySettings("best", 600, "smart", "pro", True),
}
# Modes that run the Refined translation path (strict script QA, style alignment).
REFINED_PATH_MODES = frozenset({"refined", "best"})


def _normalize_glossary_term(text: str) -> str:
    return " ".join("".join(
        char for char in unicodedata.normalize("NFD", text)
        if unicodedata.category(char) not in {"Mn", "Cf"}
    ).casefold().split())


def matching_terms(unit, glossary):
    from nyx_ai_translator.pipeline.glossary import term_matches, visible_term_text
    text = visible_term_text(unit.text)
    matched = {key: value for key, value in (glossary or {}).items() if term_matches(key, text)}
    matched.update(json.loads(unit.tags.get("__scene_terms__", "{}")))
    return matched


def protected_names(unit, glossary):
    # Only named people, never a speaker inferred to be the addressee.
    named = json.loads(unit.tags.get("__project_cast__", "{}")).get("named_people", [])
    terms = matching_terms(unit, glossary)
    return (*terms.values(), *(name for name, _ in named if name not in terms))


def lost_term(before, after, terms):
    # A missing glossary hint is not a requirement to insert a particular word.
    # Protect evidence already present, allowing affixes and diacritic changes.
    if not terms:
        return False
    old, new = map(_normalize_glossary_term, (before, after))
    return any(term and term not in new and re.search(r"(?<!\w)[وف]?" + re.escape(term) + r"(?!\w)", old)
               for term in map(_normalize_glossary_term, terms))


def review_regression(unit, draft, candidate, terms, target, cleanup):
    source = strip_rtl_inline_style_placeholders(unit, unit.text, target, cleanup)
    answer = strip_rtl_inline_style_placeholders(unit, candidate, target, cleanup)
    from nyx_ai_translator.pipeline.edge_breaks import displaced_edge_break
    from nyx_ai_translator.pipeline.listener import contradictory_address
    from nyx_ai_translator.pipeline.output_guards import cue_issues
    if rewrite_damage(source, answer, draft=draft) or displaced_edge_break(unit, answer):
        return True
    if review_script_hint(answer, target) and not review_script_hint(draft, target):
        return True
    if set(cue_issues(source, answer, target)) - set(cue_issues(source, draft, target)):
        return True
    if (target_is_arabic(target) and unit.tags.get("__reply_evidence__")
            and contradictory_address(json.loads(unit.tags["__reply_evidence__"]), answer)):
        return True
    return lost_term(draft, candidate, protected_names(unit, terms))


def final_repair_units(doc, translations, ids, leaks, bound, wraps, glossary):
    from nyx_ai_translator.pipeline.edge_breaks import occupied_lines
    for unit in doc.units:
        if unit.id not in ids or "__verbatim__" in unit.tags:
            continue
        draft = translations[unit.id]
        if unit.id in leaks or unit.id in bound:
            unit = retry_unit(unit, draft, strict=True, glossary=matching_terms(unit, glossary),
                              script_leakage=unit.id in leaks, arabic_morphology=unit.id in bound)
        if unit.id in wraps:
            unit = with_required_wrap(unit, occupied_lines(unit.text), draft)
        yield unit


def quality_settings(name: str) -> QualitySettings:
    try:
        return QUALITY_MODES[name.lower()]
    except KeyError as exc:
        raise ValueError(f"unknown quality mode: {name}") from exc


def quality_controls(name: str) -> dict[str, int | str]:
    """Preset values keyed by the public job fields."""
    preset = quality_settings(name)
    return {"batch_tokens": preset.batch_token_budget, "context_memory": preset.context_memory, "qa_mode": preset.qa_mode}


def selective_review_candidates(
    doc: SubtitleDocument,
    translations: dict[str, str],
    mode: str = "pro",
    *,
    source_language: str | None = None,
    target_language: str = "auto",
    mixed_source: bool = False,
    arabic_gender_mode: str = "off",
    domain_pack: str = "none",
    glossary: dict[str, str] | None = None,
    rtl_inline_style_cleanup: str = "off",
    profile: ReadabilityProfile | None = None,
    style_reference: SubtitleDocument | None = None,
) -> list[TranslationUnit]:
    report = professional_subtitle_qa(doc, translations, mode=mode, target_language=target_language,
                                      profile=profile, for_selection=True)
    suspicious = {i.cue_id for i in report.issues if i.origin in {"translation", "pipeline"}}
    arabic = target_is_arabic(target_language)
    # Best reparses the source, so only matching IDs can authorize omissions.
    markers = {u.id: u for u in style_reference.units} if style_reference else {}
    gender_issues: dict[str, str] = {}
    gender_context: dict[str, list[dict[str, object]]] = {}
    glossary_issues: dict[str, dict[str, str]] = {}
    target_to_sources: dict[str, set[str]] = {}
    for index, unit in enumerate(doc.units):
        if "__verbatim__" in unit.tags:
            continue
        draft = translations.get(unit.id, "")
        translated = " ".join(draft.casefold().split())
        source = " ".join(unit.text.casefold().split())
        # A lone unchanged code, acronym or number is ambiguous. Keep the
        # local copy warning, but require independent evidence for review.
        copied_token = unit.text.strip() == draft.strip() and bool(re.fullmatch(r"[A-Z0-9]+", draft.strip()))
        if not translated or (source == translated and not copied_token):
            suspicious.add(unit.id)
        if translated:
            target_to_sources.setdefault(translated, set()).add(source)
        visible_translation = restore_tags(draft, unit.tags)
        if arabic and unit.tags.get("__reply_evidence__") and not mixed_source:
            from nyx_ai_translator.pipeline.listener import contradictory_address
            if contradictory_address(json.loads(unit.tags["__reply_evidence__"]), translations.get(unit.id, "")):
                suspicious.add(unit.id)
        # Approved terms are review hints, not blind search-and-replace rules:
        # a target language may legitimately inflect the glossary form.
        missing_terms = {
            term: target for term, target in matching_terms(unit, glossary).items()
            if _normalize_glossary_term(target) not in _normalize_glossary_term(visible_translation)
        }
        if missing_terms:
            suspicious.add(unit.id)
            glossary_issues[unit.id] = missing_terms
        severity, _warnings = unit_review_severity(
            unit, visible_translation, ValidationResult(True), target_language,
            source_language=source_language, mixed_source=mixed_source,
            rtl_inline_style_cleanup=rtl_inline_style_cleanup,
            marker_reference=markers.get(unit.id),
            check_copy=not copied_token,
        )
        if severity != "ok":
            suspicious.add(unit.id)
        gender_issue = (
            arabic_ambiguous_gender_issue(
                unit.text, visible_translation, source_language=source_language,
            )
            if arabic_gender_mode in {"targeted", "strict"}
            and arabic
            else None
        )
        if gender_issue:
            suspicious.add(unit.id)
            gender_issues[unit.id] = gender_issue
            start = max(0, index - 2)
            end = min(len(doc.units), index + 3)
            gender_context[unit.id] = [
                {
                    "id": nearby.id,
                    "text": nearby.text,
                    "current": nearby.id == unit.id,
                }
                for nearby in doc.units[start:end]
                if nearby.text.strip()
            ]
    address: dict[str, list[str]] = {}
    if not mixed_source:
        from nyx_ai_translator.pipeline.address_check import address_issues
        address = address_issues(doc.units, translations, source_language=source_language,
                                 target_language=target_language, glossary=glossary, scope="review")
        suspicious.update(address)
    repeated_targets = {target for target, sources in target_to_sources.items()
                        if len(sources) >= 3 and not short_reply(target, sources)}
    for unit in doc.units:
        if " ".join(translations.get(unit.id, "").casefold().split()) in repeated_targets:
            suspicious.add(unit.id)
    result = []
    for unit in doc.units:
        if unit.id in suspicious and "__verbatim__" not in unit.tags:
            result.append(retry_unit(
                unit, translations.get(unit.id, ""),
                glossary=glossary_issues.get(unit.id),
                arabic_gender_issue=gender_issues.get(unit.id),
                arabic_gender_context=gender_context.get(unit.id),
                address_issues=address.get(unit.id),
            ))
    return result
