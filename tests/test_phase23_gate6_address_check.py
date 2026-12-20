"""Phase 23 Gate 6: deterministic speaker/addressee check (R6).

Each rule fires on explicit evidence and stays silent without it; flags reach
the model only through the selective review path, never as a local rewrite.
"""

from __future__ import annotations

import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.address_check import (
    address_issues,
    arabic_skeleton,
    cue_issues,
    latin_skeleton,
    name_rendered,
)
from nyx_ai_translator.pipeline.cue_evidence import REVIEW_ADDRESS
from nyx_ai_translator.pipeline.profiles import resolve_target_profile
from nyx_ai_translator.providers.protocol import translation_prompt


def rules(issues):
    return sorted({i.split(":", 1)[0] for i in issues})


@pytest.mark.parametrize("source, draft, expected", [
    # title-gender
    ("Thank you, Ms. Prater.", "شكرًا لك يا سيد براتر.", ["title-gender"]),
    ("Thank you, Ms. Prater.", "شكرًا لكِ يا سيدة براتر.", []),
    ("Yes, ma'am.", "نعم يا سيدي.", ["title-gender"]),
    ("Yes, sir.", "نعم يا سيدتي.", ["title-gender"]),
    ("Yes, sir.", "نعم يا سيدي.", []),
    # vocative-gender
    ("Mr. Mouri, did you see it?", "سيد موري، هل رأيتِه؟", ["vocative-gender"]),
    ("Ms. Frieren, are you all right?", "آنسة فريرن، هل أنتَ بخير؟", ["vocative-gender"]),
    ("Ms. Frieren, are you all right?", "آنسة فريرن، هل أنتِ بخير؟", []),
    ("Did you see it?", "هل رأيتِه؟", []),  # no evidence of the listener: silent
    # dual-without-two (F11)
    ("Good job defeating Lügner.", "أحسنتما في هزيمة ليغنر.", []),
    ("You two did well.", "أحسنتما صنعًا.", []),
    ("Both of you, come here.", "تعاليا إلى هنا كلاكما.", []),
    ("You three, go as I said.", "اذهبوا كما قلت.", []),  # كما is "as", not a dual suffix
    ("You three, go.", "أنتما، اذهبا.", ["dual-without-two"]),
    ("The four of you, stay.", "عليكما البقاء.", ["dual-without-two"]),
    ("Good work, all five of you!", "أحسنتما!", ["dual-without-two"]),
    ("ALL THE 10 OF YOU?", "أنتما؟", ["dual-without-two"]),
    ("<i>You 3</i>, wait!", "أَنْتُمَا، انتظرا!", ["dual-without-two"]),
    ("You ten", "أنتما", ["dual-without-two"]),
    ("You 12, line up.", "أنتما، اصطفا.", ["dual-without-two"]),
    ("You three, wait!", "أنتم الثلاثة، انتظروا!", []),
])
def test_rules_fire_only_on_explicit_evidence(source, draft, expected):
    assert rules(cue_issues(source, draft)) == expected


def test_neighbours_neither_trigger_nor_veto_a_dual_check():
    assert cue_issues("Good job.", "أحسنتما.", neighbors=["You two saved us."]) == []
    assert cue_issues("Good job.", "أحسنتما.", neighbors=["You three, come here."]) == []
    assert rules(cue_issues("Good job, you three.", "أحسنتما.", neighbors=["You two, stay."])) == ["dual-without-two"]


@pytest.mark.parametrize("source", [
    "Are you ready?", "You all, wait.", "One of you, wait.", "You three days later.",
    "I told you three times.", "I'll give you three.", "I owe you 4, not 5.",
    "You 3.5 miles away?", "You 3,000 dollars richer?", "You 3:00, me 4:00.", "You three, 4 or 5?",
    "The three of you on the poster look happy.", "One of the three of you, stand up.",
    '"You three, go!"', "She said, ‘You three, go!’", "You three, say “go”.",
    "You three, help each other in pairs of two.", "You three, take both.",
    "You three, I need you there.", "You three, wait. Come here!",
    "You three, stop, and the others stay.", "You three, stay; leave now!",
])
def test_ambiguous_count_or_referent_does_not_trigger_dual_review(source):
    assert cue_issues(source, "أنتما، انتظرا.") == []


def test_names_are_checked_only_when_known():
    assert rules(cue_issues("Heiter would have said so.", "كان سيقول ذلك.", known_names={"heiter"})) == ["name-dropped"]
    assert cue_issues("Heiter would have said so.", "كان هايتر سيقول ذلك.", known_names={"heiter"}) == []
    assert cue_issues("Heiter would have said so.", "كان سيقول ذلك.") == []  # unknown capitalized word: silent
    assert cue_issues("Delicious! Poison!", "لذيذ! سم!", known_names={"heiter"}) == []
    # An approved glossary form counts as the name.
    assert cue_issues("Kid is here.", "اللص كيد هنا.", approved_terms={"Kid": "كيد"}) == []
    assert rules(cue_issues("Kid is here.", "اللص هنا.", approved_terms={"Kid": "كيد"})) == ["name-dropped"]


@pytest.mark.parametrize("name, arabic", [("Heiter", "هايتر"), ("Kakarot", "كاكاروت"), ("Frieren", "فريرن"),
                                          ("Ran", "ران"), ("Prater", "بريتر"), ("Goku", "غوكو"), ("Vegeta", "فيجيتا")])
def test_transliterated_names_are_recognised(name, arabic):
    assert name_rendered(name, f"قال {arabic} ذلك", ())
    assert name_rendered(name, f"وب{arabic}" if len(arabic) > 3 else arabic, ())
    assert latin_skeleton(name) and arabic_skeleton(arabic)


def test_reply_evidence_is_part_of_the_check():
    evidence = {"source_title": "Mrs.", "answers": "TOSHIKO"}
    assert rules(cue_issues("You're right.", "أنت محق.", reply_evidence=evidence)) == ["reply-address"]


def _units(texts, **tags):
    units = [TranslationUnit(str(i + 1), t, t) for i, t in enumerate(texts)]
    for u in units:
        u.tags.update(tags)
    return units


def test_document_check_uses_speaker_names_and_other_pairs_are_silent():
    units = _units(["Heiter would have said so.", "Right."])
    units[1].tags["__speaker__"] = "HEITER"
    translations = {"1": "كان سيقول ذلك.", "2": "صحيح."}
    assert list(address_issues(units, translations, source_language="en", target_language="ar")) == ["1"]
    assert address_issues(units, translations, source_language="fr", target_language="ar") == {}
    assert address_issues(units, translations, source_language="en", target_language="de") == {}


def test_flags_feed_selective_review_with_reasons_and_prompt_instruction():
    from nyx_ai_translator.pipeline.quality import selective_review_candidates

    doc = core.parse_subtitle_text(SRT, ".srt")
    translations = {doc.units[0].id: "أنتما، ابقيا هنا.", doc.units[1].id: "أحسنتما صنعًا."}
    review = selective_review_candidates(doc, translations, mode="normal", source_language="en", target_language="ar")
    flagged = [u for u in review if u.tags.get(REVIEW_ADDRESS)]
    assert [u.id for u in flagged] == [doc.units[0].id]
    reason, = json.loads(flagged[0].tags[REVIEW_ADDRESS])
    assert reason.startswith("dual-without-two:") and "three or more" in reason
    messages = translation_prompt(flagged, "en", "ar", None, resolve_target_profile("auto", "ar"))
    assert "Speaker/addressee check" in messages[0]["content"]
    assert "Preserve the draft’s number unless the source contradicts it" in messages[0]["content"]
    assert "address_check" in messages[1]["content"]


SRT = ("1\n00:00:01,000 --> 00:00:03,000\nYou three, stay here.\n\n"
       "2\n00:00:04,000 --> 00:00:06,000\nYou did well.\n")


def _run(tmp_path, monkeypatch, first_pass):
    calls = []

    def fake(url, payload, **_kw):
        items = json.loads(payload["messages"][-1]["content"].rsplit("Translate all subtitle text:\n", 1)[1])
        calls.append(items)
        out = [{"id": i["id"], "text": "ابقوا هنا أنتم الثلاثة." if "address_check" in i else first_pass[i["text"]]}
               for i in items]
        return {"choices": [{"message": {"content": json.dumps(out, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}

    monkeypatch.setattr(core, "json_http", fake)
    cfg = core.default_config()
    cfg["general"].update(add_translator_note=False, fallback_providers=[], translation_memory="", review_provider="",
                          rolling_summary=False, term_proposals=False)
    cfg["providers"]["openrouter"]["api_key"] = "test-key"
    source = tmp_path / f"E{len(list(tmp_path.iterdir()))}.en.srt"
    source.write_text(SRT, encoding="utf-8")
    out = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, resume=False)
    return calls, out.read_text(encoding="utf-8-sig")


def test_balanced_sends_only_flagged_cues_for_review(tmp_path, monkeypatch):
    calls, text = _run(tmp_path, monkeypatch, {"You three, stay here.": "أنتما، ابقيا هنا.",
                                               "You did well.": "أحسنتما صنعًا."})
    assert len(calls) == 2
    assert [i["text"] for i in calls[0]] == ["You three, stay here.", "You did well."]
    assert all("address_check" not in i for i in calls[0])
    item, = calls[1]
    assert item["text"] == "You three, stay here." and item["id"] == calls[0][0]["id"]
    assert item["draft_translation"] == "أنتما، ابقيا هنا."
    assert item["address_check"][0].startswith("dual-without-two:")
    assert text.index("ابقوا هنا أنتم الثلاثة.") < text.index("أحسنتما صنعًا.")


@pytest.mark.parametrize("draft", ["أحسنت صنعًا.", "أحسنتما صنعًا."])
def test_no_flag_means_no_extra_call(tmp_path, monkeypatch, draft):
    calls, text = _run(tmp_path, monkeypatch, {"You three, stay here.": "ابقوا هنا أنتم الثلاثة.",
                                               "You did well.": draft})
    assert len(calls) == 1
    assert text.index("ابقوا هنا أنتم الثلاثة.") < text.index(draft)
