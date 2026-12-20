"""Phase 23 Gate 4: every consumer agrees on every per-cue hint.

For each hint in the registry, the API prompt, agent cue notes, privacy
receipt, memory fingerprint and dedup key are exercised for real. The test
fails when a consumer omits a hint another consumer sends (unless the
registry's ``covered_by`` explains why), or when the registry's declaration
does not match what the consumer actually does.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline import cue_evidence
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.cue_evidence import FIRST_PASS_HINTS, PrivacyCounters
from nyx_ai_translator.pipeline.memory import context_fingerprint, deduplicate_units
from nyx_ai_translator.pipeline.privacy import PrivacyReceipt, build_privacy_receipt
from nyx_ai_translator.pipeline.profiles import resolve_target_profile
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER, agent_guidance_from_prompt, translation_prompt

VALUES = {
    "__speaker__": "RAN",
    "__project_cast__": json.dumps({"named_people": [{"name": "Ran", "gender": "female"}]}),
    "__reply_evidence__": json.dumps({"answers": "TOSHIKO", "title": "Mrs."}),
    "__scene_terms__": json.dumps({"Kid": "كيد"}, ensure_ascii=False),
    "__style__": "Default",
    "__deepl_context__": "Earlier line",
}


def units(tag=None, value=None, *, text="Same line."):
    rows = [TranslationUnit("1", "Before.", "Before."), TranslationUnit("2", text, text), TranslationUnit("3", "After.", "After.")]
    for i, u in enumerate(rows):
        u.tags.update(__start__=f"00:00:0{i * 2},000", __end__=f"00:00:0{i * 2 + 1},000")
    if tag:
        rows[1].tags[tag] = value or VALUES[tag]
    return rows


def twins(tag=None):
    """A X B A X B in one scene: cue 5 repeats cue 2 with the same neighbours, so it merges unless a hint differs."""
    rows = [TranslationUnit(str(i + 1), t, t) for i, t in enumerate(["A.", "Twin.", "B.", "A.", "Twin.", "B."])]
    for i, u in enumerate(rows):
        u.tags.update(__start__=f"00:00:0{i},000", __end__=f"00:00:0{i},500")
    if tag:
        rows[4].tags[tag] = VALUES[tag]
    return rows


def test_identical_cues_merge_without_hints():
    representatives, aliases = deduplicate_units(twins())
    assert aliases == {"5": "2"} and len(representatives) == 5


def observed(hint):
    """What each consumer actually does with this hint."""
    ar = resolve_target_profile("auto", "ar")
    tagged, plain = units(hint.tag), units()
    messages = translation_prompt(tagged, "en", "ar", None, ar)
    item = json.loads(messages[1]["content"].rsplit(PAYLOAD_HEADER, 1)[1])[1]
    notes = json.loads(agent_guidance_from_prompt(messages).get("cue_notes") or "{}").get("2", {})
    receipt = build_privacy_receipt("openrouter", tagged, core.default_config(), ContextState()).as_dict()
    reps_plain = len(deduplicate_units(twins())[0])
    reps_tagged = len(deduplicate_units(twins(hint.tag))[0])
    return {
        "prompt": sorted(set(item) - {"id", "text"}),
        "agent_notes": sorted(notes),
        "privacy": sorted(k for k, v in receipt.items() if k.endswith("_cues") and v),
        "fingerprint": context_fingerprint(tagged, 1) != context_fingerprint(plain, 1),
        "dedup": reps_tagged > reps_plain,
    }


@pytest.mark.parametrize("hint", FIRST_PASS_HINTS, ids=lambda h: h.name)
def test_every_consumer_matches_the_registry(hint):
    seen = observed(hint)
    assert seen["prompt"] == ([hint.prompt_key] if hint.prompt_key else [])
    assert seen["agent_notes"] == seen["prompt"], "agent cue notes must carry exactly what the API prompt carries"
    assert seen["privacy"] == ([hint.privacy_field] if hint.privacy_field else [])
    assert seen["fingerprint"] == bool(hint.fingerprint_label)
    assert seen["dedup"] == hint.in_dedup_key


# Reaches a provider outside the LLM prompt (DeepL's native context field).
SENT_OUTSIDE_PROMPT = {"deepl_context"}


@pytest.mark.parametrize("hint", FIRST_PASS_HINTS, ids=lambda h: h.name)
def test_no_consumer_omits_a_hint_another_consumer_sends(hint):
    seen = observed(hint)
    if not seen["prompt"]:
        assert hint.covered_by.get("prompt"), f"{hint.name} is never in an LLM prompt: say why in covered_by"
    if not (seen["prompt"] or hint.name in SENT_OUTSIDE_PROMPT):
        return
    for consumer in ("privacy", "fingerprint", "dedup"):
        assert seen[consumer] or hint.covered_by.get(consumer), (
            f"{hint.name} reaches a provider but {consumer} ignores it, with no covered_by reason")


def test_deepl_context_is_disclosed_and_never_reaches_an_llm():
    tagged = units("__deepl_context__")
    receipt = build_privacy_receipt("deepl", tagged, core.default_config(), ContextState())
    assert receipt.context_characters == len(VALUES["__deepl_context__"])


def test_registry_privacy_fields_are_receipt_fields():
    fields = set(PrivacyReceipt.__dataclass_fields__)
    assert set(PrivacyCounters) <= fields
    assert {h.privacy_field for h in FIRST_PASS_HINTS if h.privacy_field} == set(PrivacyCounters)


def test_reply_evidence_is_only_sent_for_english_to_arabic():
    for source, target, expected in (("en", "ar", True), ("fr", "ar", False), ("en", "de", False)):
        messages = translation_prompt(units("__reply_evidence__"), source, target, None, resolve_target_profile("auto", target))
        item = json.loads(messages[1]["content"].rsplit(PAYLOAD_HEADER, 1)[1])[1]
        assert ("reply_evidence" in item) is expected


def test_consumers_read_hints_only_through_the_registry():
    """A consumer that reads a hint tag itself bypasses this test; keep them in cue_evidence."""
    root = Path(cue_evidence.__file__).parents[1]
    tags = [h.tag for h in FIRST_PASS_HINTS] + [
        cue_evidence.REVIEW_TRANSLATION, cue_evidence.REVIEW_STRICT, cue_evidence.REVIEW_SCRIPT_LEAKAGE,
        cue_evidence.REVIEW_GLOSSARY, cue_evidence.REVIEW_ARABIC_GENDER, cue_evidence.REVIEW_ARABIC_GENDER_CONTEXT,
        cue_evidence.REVIEW_ARABIC_MORPHOLOGY, cue_evidence.REVIEW_ADDRESS, cue_evidence.REQUIRED_WRAP_LINES,
        cue_evidence.REJECTED_WRAP,
    ]
    sources = {
        "providers/protocol.py": (root / "providers/protocol.py").read_text(encoding="utf-8"),
        "pipeline/privacy.py": (root / "pipeline/privacy.py").read_text(encoding="utf-8"),
        "pipeline/memory.py": (root / "pipeline/memory.py").read_text(encoding="utf-8"),
        "core.translate_agent_assisted": inspect.getsource(core.translate_agent_assisted),
    }
    leaks = [(name, tag) for name, text in sources.items() for tag in tags if f'"{tag}"' in text]
    assert not leaks, leaks


def test_retry_units_carry_the_rejected_draft_and_reasons():
    unit = TranslationUnit("7", "She left.", "She left.", tags={"__speaker__": "RAN"})
    retry = cue_evidence.retry_unit(unit, "غادرت.", strict=True, glossary={"Kid": "كيد"},
                                    arabic_gender_issue="feminine", arabic_gender_context=[{"id": "7"}])
    assert unit.tags == {"__speaker__": "RAN"}  # the original is untouched
    assert retry.tags == {
        "__speaker__": "RAN", "__review_translation__": "غادرت.", "__review_strict__": "1",
        "__review_glossary__": '{"Kid": "كيد"}', "__review_arabic_gender__": "feminine",
        "__review_arabic_gender_context__": '[{"id":"7"}]',
    }
    wrapped = cue_evidence.with_required_wrap(unit, [1, 2], "واحد")
    assert wrapped.tags["__required_wrap_lines__"] == "[1, 2]" and wrapped.tags["__rejected_wrap__"] == "واحد"
