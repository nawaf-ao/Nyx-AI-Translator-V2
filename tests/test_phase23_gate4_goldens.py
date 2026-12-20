"""Phase 23 Gate 4 golden tests: per-cue evidence seen by every consumer, frozen byte for byte.

Frozen before the cue-evidence refactor (R4). The refactor must reproduce these
outputs exactly; any intended change is listed in CHANGES and approved by the
owner. Regenerate only deliberately:  NYX_UPDATE_GOLDENS=1 pytest this file.

Consumers: API prompt messages, agent batch guidance, privacy receipt, memory
context fingerprint, memory dedup key (and the translation contract fingerprint).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.memory import context_fingerprint, deduplicate_units
from nyx_ai_translator.pipeline.privacy import build_privacy_receipt
from nyx_ai_translator.pipeline.profiles import resolve_target_profile, with_arabic_gender_mode
from nyx_ai_translator.providers.protocol import agent_guidance_from_prompt, translation_prompt

GOLDEN = Path(__file__).parent / "goldens" / "phase23_gate4.json"
UPDATE = os.environ.get("NYX_UPDATE_GOLDENS") == "1"

# Intended differences from the frozen goldens, each approved by the owner.
CHANGES: dict[str, str] = {
    **{f"/privacy_receipts/{route}/remains_local": "31c Gate 3: keys authenticate requests, never claim they stay local"
       for route in ("openrouter", "agent_assisted", "deepl", "free")},
    "/privacy_receipts/free/destination": "Phase 31c Gate 0: Google and conditional MyMemory only",
    # Phase 24 Gate 4 (approved plan: "Privacy receipt lists the cast facts sent"): counts by gender, never names.
    "/privacy_receipts/agent_assisted/cast_facts_sent": "Phase 24 Gate 4 cast facts in the receipt",
    "/privacy_receipts/openrouter/cast_facts_sent": "Phase 24 Gate 4 cast facts in the receipt",
    "/privacy_receipts/deepl/cast_facts_sent": "Phase 24 Gate 4 cast facts in the receipt (empty: no prompt)",
    "/privacy_receipts/free/cast_facts_sent": "Phase 24 Gate 4 cast facts in the receipt (empty: no prompt)",
    # Phase 24 Gate 9 (approved plan: "stable prompt parts first"): the same instructions, reordered so the
    # run-stable target profile follows the fixed text; per-batch lines come after it.
    "/agent_guidance/context_en_ar/instructions": "Phase 24 Gate 9 stable-first prompt order",
    "/agent_guidance/retry_en_ar_strict/instructions": "Phase 24 Gate 9 stable-first prompt order",
    # Phase 24 Gate 9 (approved plan: per-language rule profiles, German first): German gets german-media.
    "/agent_guidance/context_en_de/": "Phase 24 Gate 9 German language profile",
    # Verified line by line: Arabic prompts keep every line and an identical user part; only the order moves.
    "/prompts/context_auto_ar": "Phase 24 Gate 9 stable-first prompt order (same lines)",
    "/prompts/context_en_ar": "Phase 24 Gate 9 stable-first prompt order (same lines)",
    "/prompts/context_fr_ar": "Phase 24 Gate 9 stable-first prompt order (same lines)",
    "/prompts/retry_en_ar": "Phase 24 Gate 9 stable-first prompt order (same lines; covers _strict/_targeted)",
    "/prompts/context_en_de": "Phase 24 Gate 9 German language profile added",
    "/contract_fingerprint": "Phase 24 Gate 9 prompt order and language profiles change the contract",
    "/privacy_receipts/agent_assisted/media_metadata_fields": "Phase 24 Gate 9 .nfo fields in the receipt",
    "/privacy_receipts/openrouter/media_metadata_fields": "Phase 24 Gate 9 .nfo fields in the receipt",
    "/privacy_receipts/deepl/media_metadata_fields": "Phase 24 Gate 9 .nfo fields in the receipt (empty)",
    "/privacy_receipts/free/media_metadata_fields": "Phase 24 Gate 9 .nfo fields in the receipt (empty)",
}

CAST = json.dumps({"named_people": [{"name": "Ran", "gender": "female"}]}, ensure_ascii=False)
TERMS = json.dumps([{"source": "Kid", "target": "كيد"}], ensure_ascii=False)
REPLY = json.dumps({"answers": "TOSHIKO", "title": "Mrs."}, ensure_ascii=False)
TIMING = [("00:00:01,000", "00:00:02,000"), ("00:00:02,500", "00:00:03,500"), ("00:00:04,000", "00:00:05,000"),
          ("00:00:09,000", "00:00:10,000"), ("00:00:10,500", "00:00:11,500"), ("00:00:12,000", "00:00:13,000")]


def unit(uid, text, **tags):
    start, end = TIMING[(int(uid) - 1) % len(TIMING)]
    return TranslationUnit(uid, text, text, tags={"__start__": start, "__end__": end, **tags})


def context_units():
    """Every first-pass evidence hint, alone and combined."""
    return [
        unit("1", "Hello there.", __speaker__="RAN"),
        unit("2", "Ran, did you see Kid?", __speaker__="SONOKO", __project_cast__=CAST, __scene_terms__=TERMS),
        unit("3", "Yes, ma'am.", __speaker__="CONAN", __reply_evidence__=REPLY),
        unit("4", "- Wait!<ASS_BREAK_1>- No!", __style__="Default"),
        unit("5", "Hello there.", __speaker__="RAN"),
        unit("6", "Hello there.", __speaker__="RAN", __deepl_context__="Earlier line"),
    ]


def retry_units():
    """Every retry/repair hint."""
    return [
        unit("1", "Sit down, Shuu!", __review_translation__="اجلس، شuu!", __review_script_leakage__="1"),
        unit("2", "The victim was here.", __review_translation__="الضحية كان هنا.", __review_strict__="1",
             __review_glossary__=TERMS),
        unit("3", "She left.", __review_translation__="غادرت.", __review_arabic_gender__="feminine carryover",
             __review_arabic_gender_context__=json.dumps(["Ran said she would go."])),
        unit("4", "Long line<ASS_BREAK_1>here", __review_translation__="سطر طويل<ASS_BREAK_1>هنا",
             __review_arabic_morphology__="1"),
        unit("5", "One<ASS_BREAK_1>two", __required_wrap_lines__="[1, 2]", __rejected_wrap__="واحد اثنان<ASS_BREAK_1>"),
    ]


def ctx():
    state = ContextState(context_token_budget=800, translation_style="natural", mode="smart")
    state.user_context = "Detective Conan episode 1221."
    state.show_name = "Detective Conan"
    return state


def prompts():
    ar = resolve_target_profile("auto", "ar")
    out = {
        "context_en_ar": translation_prompt(context_units(), "en", "ar", None, ar),
        "context_en_ar_with_state": translation_prompt(context_units(), "en", "ar", ctx(), ar),
        "context_fr_ar": translation_prompt(context_units(), "fr", "ar", None, ar),
        "context_auto_ar": translation_prompt(context_units(), "auto", "ar", None, ar),
        "context_en_de": translation_prompt(context_units(), "en", "de", None, resolve_target_profile("auto", "de")),
        "retry_en_ar": translation_prompt(retry_units(), "en", "ar", None, ar),
        "retry_en_ar_strict_gender": translation_prompt(retry_units(), "en", "ar", None, with_arabic_gender_mode(ar, "strict")),
        "retry_en_ar_targeted_gender": translation_prompt(retry_units(), "en", "ar", None, with_arabic_gender_mode(ar, "targeted")),
    }
    return {name: messages for name, messages in out.items()}


def agent_guidance(monkeypatch, tmp_path, units, source, target, mode="off"):
    captured = {}

    class Stop(Exception):
        pass

    class FakeExchange:
        def __init__(self, *_a, **_k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def create_batch(self, **kwargs):
            captured.update(kwargs["guidance"])
            raise Stop

    monkeypatch.setattr(core, "AgentTranslationExchange", FakeExchange)
    cfg = core.default_config()
    cfg["general"].update(target_profile="auto", arabic_gender_mode=mode, show_name="Detective Conan")
    cfg["_runtime"] = {"agent_exchange": {"job_id": "job-golden", "db_path": str(tmp_path / "x.sqlite3")}}
    with pytest.raises(Stop):
        core.translate_agent_assisted(units, source, target, cfg, context_state=ctx())
    return captured


def receipts():
    out = {}
    for provider in ("openrouter", "agent_assisted", "deepl", "free"):
        cfg = core.default_config()
        out[provider] = build_privacy_receipt(provider, context_units(), cfg, ctx()).as_dict()
    return out


def memory():
    units = context_units()
    representatives, aliases = deduplicate_units(units)
    variants = {}
    for tag in ("__speaker__", "__style__", "__scene_terms__", "__project_cast__", "__deepl_context__", "__reply_evidence__"):
        # A X B A X B in one scene: cue 5 merges into cue 2 unless the hint differs.
        rows = [unit(str(i + 1), t) for i, t in enumerate(["A.", "Same text.", "B.", "A.", "Same text.", "B."])]
        for i, row in enumerate(rows):
            row.tags["__start__"], row.tags["__end__"] = f"00:00:0{i},000", f"00:00:0{i},500"
        plain = deduplicate_units(rows)[1]
        rows[4].tags[tag] = "X" if tag in ("__speaker__", "__style__", "__deepl_context__") else "[1]"
        variants[tag] = {"plain_aliases": plain, "tagged_aliases": deduplicate_units(rows)[1]}
    return {
        "fingerprints": [context_fingerprint(units, i) for i in range(len(units))],
        "dedup_representatives": [u.id for u in representatives],
        "dedup_aliases": aliases,
        "dedup_split_by_tag": variants,
    }


def contract():
    cfg = core.default_config()
    return core.translation_contract_fingerprint(cfg, "openrouter", "en", "ar", context_fingerprint="ctx")


def snapshot(monkeypatch, tmp_path):
    return {
        "prompts": prompts(),
        "agent_cue_notes": {
            name: agent_guidance_from_prompt(messages).get("cue_notes")
            for name, messages in prompts().items()
        },
        "agent_guidance": {
            "context_en_ar": agent_guidance(monkeypatch, tmp_path, context_units(), "en", "ar"),
            "retry_en_ar_strict": agent_guidance(monkeypatch, tmp_path, retry_units(), "en", "ar", "strict"),
            "context_en_de": agent_guidance(monkeypatch, tmp_path, context_units(), "en", "de"),
        },
        "privacy_receipts": receipts(),
        "memory": memory(),
        "contract_fingerprint": contract(),
    }


def flatten(value, prefix=""):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            out.update(flatten(item, f"{prefix}/{key}"))
        return out
    return {prefix: json.dumps(value, ensure_ascii=False, sort_keys=False)}


def test_cue_evidence_goldens_are_unchanged(monkeypatch, tmp_path):
    current = json.loads(json.dumps(snapshot(monkeypatch, tmp_path), ensure_ascii=False))
    if UPDATE:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(current, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        pytest.skip("goldens regenerated")
    frozen = json.loads(GOLDEN.read_text(encoding="utf-8"))
    now, before = flatten(current), flatten(frozen)
    changed = sorted(k for k in set(now) | set(before) if now.get(k) != before.get(k))
    unexplained = [k for k in changed if not any(k.startswith(prefix) for prefix in CHANGES)]
    assert not unexplained, "golden differences without an approved CHANGES entry:\n" + "\n".join(
        f"{k}\n  before: {before.get(k, '<missing>')[:400]}\n  now:    {now.get(k, '<missing>')[:400]}" for k in unexplained)
    stale = [prefix for prefix in CHANGES if not any(k.startswith(prefix) for k in changed)]
    assert not stale, f"CHANGES entries that no longer change anything: {stale}"
