"""Offline layout, cue evidence and protected text regressions."""

import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import qa, readability
from nyx_ai_translator.pipeline.output_modes import bilingual_translations
from nyx_ai_translator.providers.protocol import agent_guidance_from_prompt, translation_prompt
from nyx_ai_translator.reports.review_layout import stabilize_edit
from nyx_ai_translator.subtitles import parse_subtitle_text

RLE, PDF, RLM = "\u202b", "\u202c", "\u200f"
OPEN, CLOSE = "<TAG_1>", "<TAG_2>"


def document(text, ext=".ass"):
    if ext in {".ass", ".ssa"}:
        header = "[Events]\nDialogue: 2,0:00:01.00,0:00:02.00,Default,Alex,10,20,30,,"
    elif ext == ".vtt":
        header = "WEBVTT\n\nNOTE local\n\nscene\n00:01.000 --> 00:02.000 align:start\n"
    else:
        header = "7\n00:00:01,000 --> 00:00:02,000\n"
    return parse_subtitle_text((header + text + "\n").replace("\n", "\r\n"), ext)


@pytest.mark.parametrize("text", [
    "المحفل", "حفلَان", r"{\fnحفل}X", '<font face="حفل">X</font>', "Xحفل<TAG_1>",
])
def test_pack_preserves_unrelated_and_protected_text(text):
    assert qa.refine_arabic_media_translation("party", text, "ar", "fantasy-rpg") == text


@pytest.mark.parametrize(("text", "expected"), [
    (r"- A\Ncontinued\N- B", 2), (r"- A\h- B", None),
    (r"- A\N{\i1}— B{\i0}", 2), (r"- A\n- B\N- C", 3), (r"A\NB", None),
])
def test_turns_in_prompt_and_agent_notes(text, expected):
    unit = document(text).units[0]
    messages = translation_prompt([unit], "en", "ar")
    item = json.loads(messages[1]["content"].split("Translate all subtitle text:\n")[-1])[0]
    notes = json.loads(agent_guidance_from_prompt(messages).get("cue_notes", "{}"))
    assert item.get("dialogue_turns") == expected
    assert notes.get(unit.id, {}).get("dialogue_turns") == expected
    assert item["text"] == unit.text


@pytest.mark.parametrize("ext", [".ass", ".ssa", ".srt", ".vtt"])
def test_numeric_break_and_cps(ext):
    sep = r"\N" if ext in {".ass", ".ssa"} else "\n"
    doc = document("12" + sep + "34", ext)
    unit = doc.units[0]
    report = qa.professional_subtitle_qa(doc, {unit.id: "1234"}, mode="pro")
    assert "numeric-content-changed" in {i.code for i in report.issues}
    assert readability.visible_text(unit.text) == "12 34"
    assert readability.visible_text("12<TAG_1>34<TAG_2>") == "1234"
    value = "a" * 10 + "<ASS_BREAK_1>" + "b" * 10
    report = qa.professional_subtitle_qa(doc, {unit.id: value}, mode="pro", target_language="ar")
    assert any(i.code == "reading-speed-regression" and "21.0" in i.message for i in report.issues)


def test_hard_space_is_one_line():
    doc = document(r"- A\h- B")
    unit = doc.units[0]
    report = qa.professional_subtitle_qa(doc, {unit.id: "one"}, mode="pro")
    assert "dual-speaker-dialogue-lost" not in {i.code for i in report.issues}
    value = "س<ASS_BREAK_1>ص"
    assert qa.target_texts(doc, {unit.id: value}, "ar")[unit.id] == RLE + value + PDF


@pytest.mark.parametrize("value", [
    "بَ" * 25, "1" * 50, "ID_" * 20, "a\u200db" * 19, "👩‍💻" * 16,
    "a" * 23 + "\u00a0" + "b" * 23, "<TAG_1>" + "a" * 52 + "<TAG_2>",
    "<NYX_LITERAL_" + "a" * 32 + "_1>",
])
def test_no_arbitrary_reflow(value):
    assert readability.reflow_text(value, readability.resolve_readability_profile("ar")) == value


def test_cjk_reflow_uses_safe_boundary():
    text = "漢" * 12 + "1234567890" + "字" * 12
    result = readability.reflow_text(text, readability.resolve_readability_profile("ja"))
    assert result.count("\n") == 1 and result.replace("\n", "") == text
    assert "1234567890" in result


@pytest.mark.parametrize(("value", "needle"), [
    ("maintenant <TAG_1>main<TAG_2>", "main"),
    ("main et <TAG_1>main<TAG_2>", "main"),
    ("سَهم <TAG_1>السهم<TAG_2>", "سهم"),
    ("a\u0301 <TAG_1>b<TAG_2>", "a"),
])
def test_alignment_avoids_substrings_and_ambiguity(value, needle):
    assert qa.align_protected_style_translation(value, OPEN, CLOSE, needle) == value


def test_alignment_can_still_move_to_unique_word():
    value = "maintenant main <TAG_1>ici<TAG_2>"
    result = qa.align_protected_style_translation(value, OPEN, CLOSE, "main")
    assert result == "maintenant <TAG_1>main<TAG_2> ici"


@pytest.mark.parametrize("ext", [".ass", ".ssa", ".srt", ".vtt"])
def test_reflow_and_bilingual_roundtrip(ext):
    ass = ext in {".ass", ".ssa"}
    doc = document((r"{\an8}" if ass else "") + "Source?", ext)
    unit = doc.units[0]
    sep = r"\N" if ass else "\n"
    value = " ".join(["مثال"] * 10)
    draft, changed = readability.reflow_translations(doc, {unit.id: value},
                                                     readability.resolve_readability_profile("ar"))
    assert changed == (unit.id,)
    both = bilingual_translations(doc, draft)
    rendered = core.rebuild_subtitle_for_target(doc, both, "ar")
    serialized = doc.serialize(rendered).encode("utf-8").decode("utf-8")
    assert "\r\n" in serialized and "\n" not in serialized.replace("\r\n", "")
    after = parse_subtitle_text(serialized, ext)
    target, = after.units
    assert (target.id, qa.unit_time_bounds(after, target)) == (unit.id, qa.unit_time_bounds(doc, unit))
    expected = unit.original_text + sep + sep.join(RLE + line + PDF for line in draft[unit.id].split(sep))
    assert target.original_text == expected
    assert serialized.replace(expected.replace("\n", "\r\n"), unit.original_text) == doc.serialize(
        "\n".join(doc.original_lines) + "\n")


def test_review_direction_conventions():
    value = r"{\an8}ABC\Nس\hص\nع"
    assert stabilize_edit("unmarked", value) == value
    for start, end in ((RLM, RLM), (RLE, PDF)):
        result = stabilize_edit(start + "س" + end, value, "und")
        assert result == r"{\an8}ABC\N" + start + r"س\hص" + end + r"\n" + start + "ع" + end
        assert stabilize_edit(result, result, "und") == result


def test_protected_hard_space_and_real_break():
    doc = document(r"{\an8}A\hB\NC")
    unit = doc.units[0]
    value = "س<ASS_BREAK_2>ص<ASS_BREAK_3>ع"
    anchored = qa.target_texts(doc, {unit.id: value}, "ar")
    expected = RLE + "س<ASS_BREAK_2>ص" + PDF + "<ASS_BREAK_3>" + RLE + "ع" + PDF
    assert anchored[unit.id] == expected
    assert qa.target_texts(doc, anchored, "ar") == anchored
    output = core.rebuild_subtitle_for_target(doc, {unit.id: value}, "ar")
    assert r"{\an8}" + RLE + r"س\hص" + PDF + r"\N" + RLE + "ع" + PDF in output


def test_keep_existing_srt_breaks_and_literal_controls():
    doc = document("A\nB", ".srt")
    unit = doc.units[0]
    value = "س " * 30 + r"C:\new<ASS_BREAK_1>ص"
    draft = {unit.id: value}
    assert readability.reflow_translations(doc, draft, readability.resolve_readability_profile("ar")) == (draft, ())
    expected = RLE + "س " * 30 + r"C:\new" + PDF + "<ASS_BREAK_1>" + RLE + "ص" + PDF
    assert qa.target_texts(doc, draft, "ar")[unit.id] == expected


def test_legacy_embedding_across_ass_lines_is_rebalanced():
    for value in (r"ABC\Nس", r"س\NABC"):
        old = RLE + value + PDF
        assert qa.anchor_rtl_lines(old) == value.replace("س", RLE + "س" + PDF)
    once = qa.anchor_rtl_lines(r"{\an8}س\Nع", marks="rlm")
    assert qa.anchor_rtl_lines(once, marks="rlm") == once


def test_inline_controls_do_not_create_word_boundaries():
    value = "الم<TAG_1>حفل<TAG_2>"
    assert qa.refine_arabic_media_translation("party", value, "ar", "fantasy-rpg") == value
    value = "<TAG_1>ici<TAG_2> main<TAG_3>tenant<TAG_4>"
    assert qa.align_protected_style_translation(value, OPEN, CLOSE, "main") == value


def test_breaks_inside_existing_emphasis_remain_local():
    doc = document(r"{\i1}A\NB{\i0}")
    unit = doc.units[0]
    draft = {unit.id: unit.text.replace("A<", "مثال<").replace(">B", ">نص")}
    assert readability.reflow_translations(doc, draft, readability.resolve_readability_profile("ar")) == (draft, ())
    output = core.rebuild_subtitle_for_target(doc, draft, "ar")
    assert qa.validate_output(doc, output, "ar").ok
    assert output.count(RLE) == output.count(PDF) == 2
