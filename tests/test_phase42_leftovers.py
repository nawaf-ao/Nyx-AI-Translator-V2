"""Shared spellings and identifiers should not request a second translation."""
import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline import qa, quality
from nyx_ai_translator.providers import free
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER


@pytest.mark.parametrize("token", ["NASA", "OK", "1984"])
def test_refined_keeps_unchanged_token_without_a_second_request(tmp_path, monkeypatch, token):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    source = tmp_path / "sample.en.srt"
    source.write_text(
        "1\n00:00:01,000 --> 00:00:05,000\nThe door opened.\n\n"
        f"2\n00:00:06,000 --> 00:00:10,000\n{token}\n\n"
        "3\n00:00:11,000 --> 00:00:15,000\nThe bell rang.\n", encoding="utf8",
    )
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="fixture")
    cfg["general"].update(default_quality="refined", request_interval=0, add_translator_note=False,
                          fallback_providers=[], translation_memory="", full_review=False)
    calls, trace = [], {}
    replies = {"1": "انفتح الباب.", "2": token, "3": "رن الجرس."}

    def send(url, payload, **kwargs):
        rows = json.loads(payload["messages"][-1]["content"].rsplit(PAYLOAD_HEADER, 1)[1])
        ids = [str(row["id"]) for row in rows]
        calls.append(ids)
        answer = {key: replies[key] for key in ids}
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}

    monkeypatch.setattr(core, "json_http", send)
    output = core.translate_subtitle_file(source, "en", "ar", "openrouter", cfg, trace=trace, resume=False)
    assert calls == [["1", "2", "3"]]
    assert not trace["selective_review"]["cue_ids"]
    assert list(trace["multilingual_qa"]["copy_through_ids"]) == ["2"]
    assert token in output.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("text,review", [
    ("NASA", False), ("OK", False), ("1984", False), ("A320", False), ("LEAVE", False),
    ("Wait", True), ("wait", True), ("LEAVE NOW", True), ("I can speak", True),
])
def test_unchanged_identifier_is_advisory_only(text, review):
    stamp = "1\n00:00:01,000 --> 00:00:05,000\n"
    source = stamp + text + "\n"
    doc = core.parse_subtitle_text(source, ".srt")
    languages = dict(source_language="en", target_language="ar")
    assert qa.evaluate_multilingual_qa(doc, source, **languages).copy_through_ids == ("1",)
    severity, detail = qa.unit_review_severity(doc.units[0], text, qa.ValidationResult(True), **languages)
    assert severity == "warning" and "translation copied through unchanged" in detail
    selected = quality.selective_review_candidates(doc, {"1": text}, **languages)
    assert [u.id for u in selected] == (["1"] if review else [])


def test_unchanged_token_with_independent_glossary_or_marker_issue_still_enters_review():
    stamp = "1\n00:00:01,000 --> 00:00:05,000\n"
    doc = core.parse_subtitle_text(stamp + "NASA\n", ".srt")
    styled = core.parse_subtitle_text(stamp + "<i>NASA</i>\n", ".srt")
    for kwargs in ({"glossary": {"NASA": "ناسا"}}, {"style_reference": styled}):
        selected = quality.selective_review_candidates(
            doc, {"1": "NASA"}, source_language="en", target_language="ar", **kwargs,
        )
        assert [u.id for u in selected] == ["1"]


@pytest.mark.parametrize("source,target,reply,review", [
    ("The plants die.", "de", "Die Pflanzen sterben.", False),
    ("Thanks for the help.", "da", "Tak for hjælpen.", False),
    ("Close the grimoire.", "fr", "Ferme le grimoire.", False),
    ("The air is fresh.", "fr", "L’air est frais.", False),
    ("Enter GRIMOIRE in the box.", "ar", "أدخل GRIMOIRE في الخانة.", False),
    ("Enter NASA in the box.", "ar", "أدخل NASA في الخانة.", False),
    ("Meet Rose outside.", "ar", "قابل Rose في الخارج.", False),
    ("Connect USB-C now.", "ar", "وصّل USB-C الآن.", False),
    ("Call me at 7.", "ar", "اتصل بي في 7.", False),
    ("OK, come in.", "ar", "OK، ادخل.", False),
    ("The evil is gone.", "ar", "اختفى evil.", True),
    ("Please close the door.", "de", "Bitte close the door.", True),
    ("Please close the door.", "ar", "من فضلك close the door.", True),
    ("Please send fresh flowers.", "ar", "من فضلك send fresh flowers.", True),
])
def test_shared_words_and_copied_phrases(source, target, reply, review):
    stamp = "1\n00:00:01,000 --> 00:00:05,000\n"
    doc = core.parse_subtitle_text(stamp + source + "\n", ".srt")
    languages = dict(source_language="en", target_language=target)
    result = qa.evaluate_multilingual_qa(doc, stamp + reply + "\n", **languages)
    assert result.likely_source_leftover_ids == (("1",) if review else ())
    selected = quality.selective_review_candidates(doc, {"1": reply}, **languages)
    assert [u.id for u in selected] == (["1"] if review else [])


def test_standalone_acronym_and_whole_english_clause_among_arabic_cues():
    source = (
        "1\n00:00:01,000 --> 00:00:04,000\nWho called?\n\n"
        "2\n00:00:05,000 --> 00:00:08,000\nN.A.S.A.\n\n"
        "3\n00:00:09,000 --> 00:00:12,000\nPlease close the door.\n"
    )
    doc = core.parse_subtitle_text(source, ".srt")
    drafts = {"1": "من اتصل؟", "2": "NASA", "3": "CLOSE THE DOOR."}
    review = quality.selective_review_candidates(doc, drafts, source_language="en", target_language="ar")
    assert [u.id for u in review] == ["3"]


@pytest.mark.parametrize("source,primary,alternative", [
    ("Enter NASA in the box.", "أدخل NASA في الخانة.", None),
    ("Enter GRIMOIRE in the box.", "أدخل GRIMOIRE في الخانة.", None),
    ("N.A.S.A.", "NASA", None),
    ("Use THE-45 here.", "استخدم THE-45 هنا.", None),
    ("Press A and B.", "اضغط A and B.", "اضغط A وB."),
    ("Please close the door.", "من فضلك close the door.", "من فضلك أغلق الباب."),
    ("Please send fresh flowers.", "من فضلك send fresh flowers.", "من فضلك أرسل زهورًا طازجة."),
])
def test_combined_free_requests_only_justified_fallback(monkeypatch, source, primary, alternative):
    calls = []

    def get(url, **kwargs):
        calls.append(url.split("?", 1)[0])
        if calls[-1] == free.GOOGLE_FREE_ENDPOINT:
            return [[[primary]]]
        assert calls[-1] == free.MYMEMORY_ENDPOINT and alternative is not None
        return {"responseData": {"translatedText": alternative}}

    monkeypatch.setattr(free, "json_get", get)
    unit = TranslationUnit("1", source, source)
    assert core.translate_free([unit], "en", "ar") == {"1": alternative or primary}
    expected = [free.GOOGLE_FREE_ENDPOINT]
    if alternative:
        expected.append(free.MYMEMORY_ENDPOINT)
    assert calls == expected
