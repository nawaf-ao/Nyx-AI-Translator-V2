from dataclasses import replace

import pytest

from nyx_ai_translator.pipeline.edge_breaks import repair_plain_srt_wraps
from nyx_ai_translator.pipeline.readability import BUILTIN_PROFILES, reflow_text
from nyx_ai_translator.pipeline.sentence_style import Plan, restore
from nyx_ai_translator.subtitles import parse_subtitle_text


@pytest.mark.parametrize("name", ["(Alice Jones)", "(ألف حيلة)", "(A B C D)"])
def test_one_break_outside_paired_group_without_rewriting(name):
    original = f"First came {name} from afar."
    out, omitted = restore(Plan("", [], ["<ASS_BREAK_1>"]), original)
    assert name in out and out.count("<ASS_BREAK_1>") == 1
    assert not omitted and out.replace("<ASS_BREAK_1>", " ") == original


def test_several_groups_and_lines():
    text = "Meet (First Person) and (Second Person) right here"
    markers = ["<ASS_BREAK_1>", "<ASS_BREAK_2>"]
    out, _ = restore(Plan("", [], markers), text, line_width=22)
    assert "(First Person)" in out and "(Second Person)" in out
    assert out.index(markers[0]) < out.index(markers[1])
    assert out.replace(markers[0], " ").replace(markers[1], " ") == text


def test_only_name_on_short_cue_does_not_need_a_soft_break():
    assert restore(Plan("", [], ["<ASS_BREAK_1>"]), "(Only Words)") == ("(Only Words)", 0)


@pytest.mark.parametrize("text", ["(Only Words", "Before After"])
def test_no_safe_alternative_or_unmatched_pair(text):
    out, _ = restore(Plan("", [], ["<ASS_BREAK_1>"]), text)
    assert out == text.replace(" ", "<ASS_BREAK_1>")


def test_dont_overflow_to_protect_a_group():
    original = "123456789 (Alpha Bravo) 123456789"
    out, _ = restore(Plan("", [], ["<ASS_BREAK_1>"]), original, line_width=20)
    assert out == original.replace("Alpha Bravo", "Alpha<ASS_BREAK_1>Bravo")
    wider, _ = restore(Plan("", [], ["<ASS_BREAK_1>"]), original, line_width=24)
    assert "(Alpha Bravo)" in wider


@pytest.mark.parametrize("ass", [False, True])
def test_optional_reflow_obeys_width_and_preexisting_breaks(ass):
    original = "Go meet (Alice Jones) here soon"
    profile = replace(BUILTIN_PROFILES["general"], characters_per_line=23)
    br = r"\N" if ass else "\n"
    out = reflow_text(original, profile, ass=ass)
    assert "(Alice Jones)" in out and out.replace(br, " ") == original
    assert all(len(line) <= 23 for line in out.split(br))
    assert reflow_text(out, profile, ass=ass) == out


def test_edge_repair_relocates_break_not_name_or_punctuation():
    doc = parse_subtitle_text("1\n00:00:01,000 --> 00:00:03,000\nHello all\nour friends!\n", ".srt")
    mark = "<ASS_BREAK_1>"
    plain = "Go meet (Alice Jones) here soon!"
    mapping = {"1": mark + plain}
    assert repair_plain_srt_wraps(doc, mapping) == ["1"]
    assert "(Alice Jones)" in mapping["1"] and mapping["1"].replace(mark, " ") == plain
