"""Local language QA and review decisions. All replies and ledgers are synthetic."""
import csv
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import qa, readability, sentence_style, source_language
from nyx_ai_translator.pipeline.best_review import run_full_review
from nyx_ai_translator.pipeline.cue_evidence import retry_unit
from nyx_ai_translator.pipeline.quality import selective_review_candidates as select
from nyx_ai_translator.providers.protocol import translation_prompt
from nyx_ai_translator.reports.bilingual import BilingualReview
from nyx_ai_translator.reports.review_server import ReviewSession
from nyx_ai_translator.subtitles import parse_subtitle_text


def srt(*texts):
    return "\n".join(f"{i}\n00:00:{i:02},000 --> 00:00:{i+1:02},000\n{text}\n"
                     for i, text in enumerate(texts, 1))


def doc(*texts):
    return parse_subtitle_text(srt(*texts), ".srt")


@pytest.mark.parametrize("src,dst,text", [
    ("ru", "uk", "абвгд"), ("hi", "mr", "कखगघ"), ("zh", "ja", "天地人"),
    ("ja", "zh", "天地人あい"),
])
def test_shared_script_is_not_leftover(src, dst, text):
    assert not qa._likely_source_leftover("xyz", text, src, dst)
    assert qa._likely_source_leftover("xyz", "天地人あいう", "ja", "zh")
    assert qa._likely_source_leftover("xyz", "абв", "ru", "ja")
    assert qa._likely_source_leftover("абв где жзи", "абв где жзи", "ru", "uk")


@pytest.mark.parametrize("tag", ["ar-Latn", "AR_latn_EG"])
def test_latin_arabic_keeps_structure_without_script_repair(tag, monkeypatch):
    source = doc("First line")
    monkeypatch.setattr(qa, "detect_unit_languages", lambda *_: pytest.fail("unsupported detector"))
    result = qa.evaluate_multilingual_qa(source, srt("Latin sample"), source_language="en", target_language=tag)
    assert result.checks["target_language"] == "not-evaluated" and not result.unexpected_script_ids
    assert qa.validate_output(source, srt("Latin sample"), tag, strict_script_qa=True).ok
    assert not qa.validate_output(doc("<i>abc</i>"), srt("Latin"), tag).ok
    assert qa.evaluate_multilingual_qa(source, srt("First line"), target_language=tag).copy_through_ids
    assert not qa.review_script_hint("Latin sample", tag)
    repair = retry_unit(source.units[0], "draft", strict=True, script_leakage=True)
    assert "using Arabic letters" not in translation_prompt([repair], "en", tag)[0]["content"]
    assert readability.resolve_readability_profile(tag).name == "general"
    mixed = "abc عرب?"
    assert qa.stabilize_rtl_bidi_presentation(mixed, tag) == mixed
    assert not select(source, {"1": "latin sample"}, source_language="en", target_language=tag)


@pytest.mark.parametrize("tag", ["ar", "ar-Arab", "ar-EG", "ar-SA", "Arabic"])
def test_arabic_controls(tag):
    assert not qa.validate_output(doc("abc"), srt("xyz"), tag).ok
    assert readability.resolve_readability_profile(tag).name == "arabic"
    assert qa.stabilize_rtl_bidi_presentation("عرب?", tag) == "\u202bعرب؟\u202c"


@pytest.mark.parametrize("n,mixed", [(9, True), (7, False), (5, False)])
def test_third_language(n, mixed):
    detector = SimpleNamespace(detect_language_of=lambda s: SimpleNamespace(
        iso_code_639_1=SimpleNamespace(name=s[:2])))
    units = doc("en"*30, "it"*11, "fr"*5, "fr"*(n-5) or "xx").units
    candidates, _, observed = source_language.detect_unit_languages(units, detector=detector)
    assert [c.code for c in candidates[:3]] == ["en", "it", "fr"]
    assert observed is mixed
    assert source_language.resolve_source_language("en", units, detector=detector).resolved == "en"


def test_verbatim_and_authorized_omission():
    source = doc('{"x":42}', "Look <i>up</i> here")
    drafts = {"1": "", "2": "Regardez ici"}
    assert "__verbatim__" in source.units[0].tags
    assert [u.id for u in select(source, drafts)] == ["2"]
    ref = sentence_style.validation_reference(source, drafts, {"2"})
    assert not select(source, drafts, style_reference=ref)
    retry, = select(source, dict(drafts, **{"2": "Regardez 23"}), style_reference=ref)
    assert retry.text == source.units[1].text


def test_short_replies_retain_independent_findings():
    source = doc("Alpha", "Bravo", "Charlie 2")
    drafts = dict.fromkeys("123", "abcdefgh")
    assert len([i for i in qa.professional_subtitle_qa(source, drafts).issues
                if i.code == "suspicious-identical-target"]) == 3
    assert [u.id for u in select(source, drafts)] == ["3"]
    assert len(select(doc("Alpha", "Bravo", "Charlie plus a much longer source"), drafts)) == 3


@pytest.mark.parametrize("target,text", [("ar", "ج"*21), ("ja", "星"*14)])
def test_selection_profile(target, text):
    source = doc("abcdefghij")
    assert select(source, {"1": text}, target_language=target)
    profile = readability.resolve_readability_profile(target, "custom", {"characters_per_second": 25})
    assert not select(source, {"1": text}, target_language=target, profile=profile)


def test_advisory_in_csv_and_review_only(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    src = tmp_path / "sample.en.srt"
    src.write_text(srt("Cat here."), encoding="utf8")
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="fixture")
    cfg["general"].update(default_quality="refined", add_translator_note=False, fallback_providers=[],
                          translation_memory="", request_interval=0)
    calls, trace = [], {}

    def send(url, payload, **kwargs):
        calls.append(payload)
        return {"choices": [{"message": {"content": json.dumps({"1": "هنا cat."})}}]}

    monkeypatch.setattr(core, "json_http", send)
    path = tmp_path / "report.csv"
    draft = core.translate_subtitle_file(src, "en", "ar", "openrouter", cfg, trace=trace, review_csv=path)
    assert len(calls) == 1
    assert [issue["cue_id"] for issue in trace["professional_qa"]["issues"]
            if issue["code"] == "source-fragment"] == ["1"]
    assert list(trace["multilingual_qa"]["likely_source_leftover_ids"]) == ["1"]
    with path.open(encoding="utf8", newline="") as f:
        row, = csv.DictReader(f)
    assert row["severity"] == "warning" and row["warnings"].count("source-language leftover") == 1
    assert ReviewSession(src, draft, review_csv=path).rows[0]["warnings"] == row["warnings"]
    assert not ReviewSession(src, draft).rows[0]["warnings"]
    for value in ("هنا cat-42.", "هنا cat@example.org"):
        assert not qa._copied_word_in_arabic("Cat here.", value)
    for source, mixed in [("en", True), ("auto", False), (None, False)]:
        path = tmp_path / f"{source}.csv"
        qa.write_review_csv(path, doc("Cat here."), {"1": "هنا cat."}, qa.ValidationResult(True),
                            "fixture", source_language=source, mixed_source=mixed)
        assert "source-language leftover" not in path.read_text("utf8")


@pytest.mark.parametrize("category,count", [("style", 2), ("meaning", 0)])
def test_best_requires_whole_undecided_style_group(tmp_path, monkeypatch, category, count):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    src, draft = tmp_path / "e.en.srt", tmp_path / "e.fr.srt"
    src.write_text(srt("First", "Second", "Third"), encoding="utf8")
    draft.write_text(srt("Un", "Deux", "Trois"), encoding="utf8")
    original = draft.read_bytes()
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "fixture"
    cfg["general"]["best_review_scope"] = "all"

    def sender(payload):
        packet = json.loads(payload["messages"][-1]["content"])
        issues = [dict(id=row["id"], source_quote=row["source"], reason="fixture",
                       replacement="Test", linked_ids=["1", "2"],
                       category="style" if row["id"] == "1" else category)
                  for row in packet["current"][:2]]
        answer = dict(snapshot=packet["snapshot"], checked_ids=packet["ids"], issues=issues, uncertain_ids=["3"])
        return {"choices": [{"message": {"content": json.dumps(answer)}}], "usage": {"total_tokens": 10}}

    summary = run_full_review(src, draft, cfg, source_language="en", target_language="fr",
                              sender_factory=lambda: sender, mode="best")
    assert summary["requests"] == 1 and summary["style_rejected"] == count
    assert summary["suggestions"] == 2 - count and summary["uncertain"] == 1
    ledger = BilingualReview(Path(summary["ledger"]), src, draft)
    ledger.decide("1", "accept")
    resumed = run_full_review(src, draft, cfg, source_language="en", target_language="fr",
                              sender_factory=lambda: sender, mode="best")
    assert resumed["style_rejected"] == resumed["requests"] == 0
    assert all(r["decision"] == "accept" for r in ledger.status()["proposals"])
    assert draft.read_bytes() == original


def test_best_respects_job_layout_profile_and_verbatim(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    src = tmp_path / "sample.en.srt"
    src.write_text(srt('{"x":42}', "The <i>last</i> stop", "abcdefghij"), encoding="utf8")
    cfg = core.default_config()
    cfg["general"]["rtl_inline_style_cleanup"] = "keep"
    cfg["providers"]["openrouter"]["api_key"] = "fixture"
    cfg["general"].update(default_quality="best", request_interval=0, add_translator_note=False,
                          readability_profile="custom", readability_config={"characters_per_second": 24})
    sent, trace = [], {}

    def send(url, payload, **kwargs):
        rows = json.loads(payload["messages"][-1]["content"].split("Translate all subtitle text:\n")[-1])
        assert isinstance(rows, list)
        sent.append([row["id"] for row in rows])
        return {"choices": [{"message": {"content": json.dumps({"2": "ج"*10, "3": "س"*22})}}]}

    monkeypatch.setattr(core, "json_http", send)
    draft = core.translate_subtitle_file(src, "en", "ar", "openrouter", cfg, trace=trace, review_csv=True)
    assert sent == [["2", "3"]] and '{"x":42}' in draft.read_text("utf-8-sig")
    assert trace["sentence_first"]["omitted_style_ids"] == ["2"]
    assert trace["selective_review"]["cue_ids"] == []
    assert trace["best_review"]["selected"] == 0 and trace["best_review"]["requests"] == 0
    assert "missing subtitle styling" not in draft.with_suffix(".review.csv").read_text("utf8")


def test_latin_arabic_job_keeps_profile_and_controls(tmp_path, monkeypatch):
    src = tmp_path / "sample.en.ass"
    src.write_text("[Events]\nDialogue: 2,0:00:01.00,0:00:03.00,Default,Alex,10,20,30,,"
                   r"{\i1}First stop.{\i0}" + "\n", encoding="utf8")
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "fixture"
    cfg["general"].update(request_interval=0, add_translator_note=False,
                          rtl_inline_style_cleanup="emphasis", style_profile="netflix-arabic",
                          shorten_long_dialogue=True)
    calls, trace = [], {}

    def send(url, payload, **kwargs):
        messages = payload["messages"]
        calls.append(messages)
        rows = json.loads(messages[-1]["content"].split("Translate all subtitle text:\n")[-1])
        replies = {u["id"]: u["text"].replace("First stop.", "latin sample.") for u in rows}
        return {"choices": [{"message": {"content": json.dumps(replies)}}]}

    monkeypatch.setattr(core, "json_http", send)
    out = core.translate_subtitle_file(src, "en", "ar-Latn", "openrouter", cfg, trace=trace)
    assert len(calls) == 1 and "Latin script" in calls[0][0]["content"]
    result = out.read_text("utf-8-sig")
    assert r"{\i1}" in result and r"{\i0}" in result and "\u202b" not in result
    assert trace["multilingual_qa"]["checks"]["target_language"] == "not-evaluated"
    assert not trace.get("dialogue_shortening") and not trace.get("rtl_ass_auto_direction")


def test_explicit_script_review_packet_and_phase37_replay(tmp_path):
    src, draft = tmp_path / "e.en.srt", tmp_path / "e.ar-Latn.srt"
    src.write_text(srt("First stop."), encoding="utf8")
    draft.write_text(srt("latin sample."), encoding="utf8")
    review = BilingualReview(tmp_path / "local.sqlite", src, draft)
    assert not review.setup_selection("risky", source_language="en", target_language="ar-Latn")
    packet = review.packet()
    assert "check_script" not in packet["current"][0]
    # Exact local replay of the old hint must not invalidate a paid receipt.
    packet["current"][0]["check_script"] = True
    packet["instructions"] += (" For check_script, inspect possible untranslated words or partly transliterated names."
                               " Legitimate foreign names, codes and acronyms may be correct.")
    response = dict(snapshot=packet["snapshot"], checked_ids=packet["ids"], issues=[])
    assert review.record(packet, response)["checked"] == 1
    packet["current"][0]["draft"] = "different"
    with pytest.raises(ValueError):
        review.record(packet, response)


def test_punctuation_boundary_without_literal_break_rendering():
    assert qa.arabic_script_punctuation(r"ABC?\Nعرب", "ar", ass=False) == r"ABC?\Nعرب"
    assert qa.anchor_rtl_lines(r"عرب\Nعرب", ass=False).count("\u202b") == 1


def test_match_inside_another_style_pair_is_ineligible():
    first = "<TAG_1>mot<TAG_2> "
    value = first + "<TAG_3>ici<TAG_4> mot"
    assert qa.align_protected_style_translation(value, "<TAG_3>", "<TAG_4>", "mot") == (
        first + "ici <TAG_3>mot<TAG_4>")


@pytest.mark.parametrize("partial", [False, True])
def test_authorized_markers_follow_cue_ids_across_parses(partial):
    lines = ("The <i>first</i> stop", "The <b>last</b> stop")
    drafts = {"1": "Première étape", "2": "Dernière étape"}
    ref = sentence_style.validation_reference(doc(*lines), drafts, {"2"})
    ref.units.reverse()
    if partial:
        ref.units.pop()
    assert [u.id for u in select(doc(*lines), drafts, style_reference=ref)] == ["1"]


@pytest.mark.parametrize("summary", ["batch", "agent"])
def test_summary_preserves_independent_warning_slots(summary, tmp_path, monkeypatch):
    from nyx_ai_translator.agent.service import _qa_warnings

    multilingual = qa.evaluate_multilingual_qa(
        doc("Cat here."), srt("هناك cat."), source_language="en", target_language="ar")
    issues = qa.professional_subtitle_qa(doc("Cat here."), {"1": "هناك cat."},
                                        multilingual_qa=multilingual).as_dict()["issues"]
    issues.extend([{"severity": "warning", "message": "first"}, {"severity": "error", "message": "second"}])
    trace = {"multilingual_qa": multilingual.as_dict(), "professional_qa": {"issues": issues}}
    if summary == "agent":
        assert _qa_warnings(trace) == ["Multilingual QA reported a warning", "first", "second"]
        assert len(_qa_warnings({"professional_qa": trace["professional_qa"]})) == 3
    else:
        src = tmp_path / "sample.en.srt"
        src.write_text(srt("Cat here."), encoding="utf8")

        def translate(*args, **kwargs):
            kwargs["trace"].update(trace)
            output = tmp_path / "sample.ar.srt"
            output.write_text(srt("هناك cat."), encoding="utf8")
            return output

        monkeypatch.setattr(core, "translate_input_file", translate)
        result, = core.translate_folder(tmp_path, "en", "ar", "free", core.default_config())
        assert result.detail.split(" | ") == [*multilingual.warnings, "first", "second"]
    assert issues[0]["code"] == "source-fragment"
