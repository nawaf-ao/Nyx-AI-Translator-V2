"""Only supported address evidence may request or influence a model review."""

import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline.address_check import address_issues, cue_issues
from nyx_ai_translator.pipeline.cue_evidence import REVIEW_ADDRESS, REVIEW_GLOSSARY, SPEAKER
from nyx_ai_translator.pipeline.quality import selective_review_candidates


PAIR = {"source_language": "en", "target_language": "ar"}


def _dialogue(source, draft, speaker):
    doc = core.parse_subtitle_text(
        f"1\n00:00:01,000 --> 00:00:04,000\n{source}\n\n2\n00:00:05,000 --> 00:00:07,000\nI know.\n", ".srt")
    first, second = doc.units
    second.tags[SPEAKER.tag] = speaker.upper()
    return doc, {first.id: draft, second.id: "أعرف."}


@pytest.mark.parametrize("source,draft,speaker", [
    ("Snow is falling.", "يهطل الثلج.", "Snow"),
    ("Jorge came home.", "عاد خورخي إلى المنزل.", "Jorge"),
])
def test_speaker_match_alone_is_a_private_local_note(source, draft, speaker):
    doc, drafts = _dialogue(source, draft, speaker)
    assert selective_review_candidates(doc, drafts, **PAIR) == []
    notes = address_issues(doc.units, drafts, scope="local", **PAIR)
    assert list(notes) == [doc.units[0].id]
    note, = notes[doc.units[0].id]
    assert "speaker label" in note and speaker.casefold() not in note.casefold()


def test_independent_review_gets_only_its_own_evidence():
    doc, drafts = _dialogue("Snow is falling, sir.", "يهطل الثلج يا سيدتي.", "Snow")
    unit, = selective_review_candidates(doc, drafts, **PAIR)
    reason, = json.loads(unit.tags[REVIEW_ADDRESS])
    assert reason.startswith("title-gender:")
    assert unit.id in address_issues(doc.units, drafts, scope="local", **PAIR)
    assert selective_review_candidates(doc, drafts, mixed_source=True, **PAIR) == []

    doc, drafts = _dialogue("Snow covers 12 hills.", "يغطي الثلج التلال.", "Snow")
    unit, = selective_review_candidates(doc, drafts, **PAIR)
    assert REVIEW_ADDRESS not in unit.tags


@pytest.mark.parametrize("mode", ["normal", "pro"])
def test_ambiguous_dual_adds_no_reason_to_an_independent_review(mode):
    doc, drafts = _dialogue("Did you see the man?", "هل رأيتما الرجل؟", "River")
    assert selective_review_candidates(doc, drafts, mode=mode, **PAIR) == []

    doc, drafts = _dialogue("Did you see Ms. Vale?", "هل رأيتما السيد فيل؟", "River")
    unit, = selective_review_candidates(doc, drafts, mode=mode, **PAIR)
    reason, = json.loads(unit.tags[REVIEW_ADDRESS])
    assert reason.startswith("title-gender:")

    doc, drafts = _dialogue("Did you see 15 ships?", "هل رأيتما السفن؟", "River")
    unit, = selective_review_candidates(doc, drafts, mode=mode, **PAIR)
    assert REVIEW_ADDRESS not in unit.tags


def test_approved_term_takes_precedence_over_speaker_guess():
    doc, drafts = _dialogue("Cedar arrived.", "وصل الضيف.", "Cedar")
    glossary = {"Cedar": "سيدار"}
    unit, = selective_review_candidates(doc, drafts, glossary=glossary, **PAIR)
    assert json.loads(unit.tags[REVIEW_GLOSSARY]) == glossary
    assert json.loads(unit.tags[REVIEW_ADDRESS])[0].startswith("name-dropped:")
    assert not address_issues(doc.units, drafts, glossary=glossary, scope="local", **PAIR)
    drafts[unit.id] = "وصل سيدار."
    assert selective_review_candidates(doc, drafts, glossary=glossary, **PAIR) == []


@pytest.mark.parametrize("word", ["مُحْكَمًا", "محكماً", "معتمًا", "معتماً"])
def test_accusative_tanwin_excludes_only_its_own_word(word):
    source = "You three, look at it."
    assert not cue_issues(source, f"كان {word}.")
    issues = cue_issues(source, f"كان {word}، هل لاحظتُما؟")
    assert [issue.split(":")[0] for issue in issues] == ["dual-without-two"]
