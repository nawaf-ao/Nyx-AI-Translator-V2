"""Policy and shell checks for local, per-target inline emphasis preparation."""

from copy import deepcopy

import pytest

from nyx_ai_translator.subtitles import parse_subtitle_text, rebuild_subtitle
from nyx_ai_translator.subtitles.emphasis import prepare_document

_TIME = "00:00:01,000 --> 00:00:02,000"
_ASS = "[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,Evening,Ada,0,0,0,,"


def _source(text):
    if text.startswith("{"):
        return parse_subtitle_text(_ASS + text, ".ass")
    return parse_subtitle_text(f"41\n{_TIME}\n{text}", ".srt")


@pytest.mark.parametrize("target,styled,plain,safe", [
    ("ar", r"{\pos(20,40)}سل{\i1}ام{\i0}", r"{\pos(20,40)}سلام", False),
    ("fa", "با <b>شما</b>", "با شما", False),
    ("vi", "a<i>\u0301</i>", "a\u0301", False),
    ("hi", "क्<u>ष</u>", "क्ष", False),
    ("fr", "un<i>believ</i>able", "unbelievable", False),
    ("fr", "le <b>mot</b>", "le mot", True),
    ("ar-Latn", "ya <i>salam</i>", "ya salam", True),
])
def test_target_policy_pairs(target, styled, plain, safe):
    source = _source(styled)
    original = deepcopy(source)
    control = _source(plain)
    assert prepare_document(source, target, "remove") == control
    assert prepare_document(source, target, "automatic") == (original if safe else control)
    for mode in ("keep", "off", "emphasis"):
        assert prepare_document(source, target, mode) == original
    assert source == original


@pytest.mark.parametrize("target", ["he", "ur", "fa-IR", "az-Arab", "en-Hebr", "en-Deva", "hi"])
def test_automatic_uses_target_script_even_for_safe_source_word(target):
    result = prepare_document(_source("A <i>blue</i> kite."), target, "automatic")
    assert result.units[0].text == "A blue kite."


@pytest.mark.parametrize("target", ["ar_latn", "fa-Latn", "hi-Latn", "fr"])
@pytest.mark.parametrize("styled,expected", [
    ("a<b>&#x301;</b> <i>map</i>", "a&#x301; <i>map</i>"),
    ("به<i>‌</i>تر <u>map</u>", "به‌تر <u>map</u>"),
    ("👩<b>\u200d</b>🚀 <b>map</b>", "👩\u200d🚀 <b>map</b>"),
    ("क्<font color='red'><u>ष</u></font> <i>map</i>", "क्<font color='red'>ष</font> <i>map</i>"),
    (r"{\an2}re{\i1}turn{\i0}\N{\i1}soon{\i0}", r"{\an2}return\N{\i1}soon{\i0}"),
])
def test_only_risky_spans_removed(target, styled, expected):
    assert prepare_document(_source(styled), target, "automatic").units[0].original_text == expected


@pytest.mark.parametrize("ext", [".ass", ".ssa"])
def test_ass_mixed_overrides_leading_tags_suffix_metadata_and_drawing(ext):
    shell = (
        "[Events]\r\nFormat: Style, Start, End, Text, Actor, Effect\r\n"
        "Comment: hidden\r\nDialogue: Evening,0:00:01.00,0:00:03.00,"
    )
    tail = ",Ada,\r\nDialogue: Default,0:00:03.00,0:00:04.00,{\\p1\\b1}m 0 0 l 10 10{\\p0},,"
    styled = r"{\b700\pos(2,3)\fnMy Font\i1}Move{\b0\i0\c&H00FF00&} now\N{\u1\s1}please{\s0\u0\r}"
    plain = r"{\pos(2,3)\fnMy Font}Move{\c&H00FF00&} now\Nplease{\r}"
    doc = parse_subtitle_text(shell + styled + tail, ext)
    doc.source_sha256 = "original-digest"
    doc.interpretation = ":input-variant"
    original = deepcopy(doc)
    result = prepare_document(doc, "fr", "remove")
    expected = parse_subtitle_text(shell + plain + tail, ext)
    assert result.units == expected.units
    assert result.original_lines == expected.original_lines
    assert result.serialize(rebuild_subtitle(result, {})) == shell + plain + tail
    assert result.source_sha256 == doc.source_sha256 and result.interpretation == doc.interpretation
    assert doc == original


@pytest.mark.parametrize("ext,prefix,opening,closing", [
    (".srt", f"57\n{_TIME}", '<font color="red">', "</font>"),
    (".vtt", "WEBVTT\n\nNOTE stay\n\nriver\n00:01.000 --> 00:03.000 align:start",
     "<v Ada><c.gold><lang en><ruby>sun<rt>day</rt></ruby>", "</lang></c></v>"),
])
def test_nested_emphasis_preserves_markup_and_multiline_layout(ext, prefix, opening, closing):
    def sample(body):
        return f"{prefix}\n  {opening}{body}{closing}  \n\n"

    source = parse_subtitle_text(sample("<I>Take <b>this</b>\n<u><s>old</s> <strike>key</strike></u></I>"), ext)
    expected = parse_subtitle_text(sample("Take this\nold key"), ext)
    assert prepare_document(source, "fr", "remove") == expected


@pytest.mark.parametrize("styled", [
    "<i>no ending", "<u><i>crossed</u></i>", "<i.blue>class</i>",
    "<b>OPEN NOW</b>", "<i>♪ melody ♪</i>", "<b>[bell rings]</b>",
    "<b>\nword\n</b>", "<i>00:00:01,000 --> 00:00:02,000</i>",
    "<v Singer><00:01.000><i>timed</i></v>", "<c.sign><i>direction</i></c>",
    r"{\i1\t(0,200,\b1)}word{\i0}", r"{\i1\k40}word{\i0}",
    r"{\i1\fad(20,30)}word{\i0}", r"{\i1\unknown3}word{\i0}",
    r"{\pos(10,\i1}word{\i0}", r"{\i1}word{\i0", r"{\i1}♪ word",
])
def test_ambiguous_markup_effects_and_signs_untouched(styled):
    doc = _source(styled)
    assert prepare_document(doc, "ar", "remove") == doc
    assert prepare_document(doc, "fa", "automatic") == doc


@pytest.mark.parametrize("fields", ["Sign,Ada,0,0,0,,", "CustomSong,,0,0,0,,", "Main,,0,0,0,Banner;5,"])
def test_skip_non_dialogue_ass_fields(fields):
    doc = parse_subtitle_text(_ASS.replace("Evening,Ada,0,0,0,,", fields) + r"{\i1}word{\i0}", ".ass")
    assert prepare_document(doc, "fr", "remove") == doc


def test_changed_cue_cannot_reorder_or_renumber_following_cues():
    source = f"58\n{_TIME}\n<i>59</i>\n{_TIME}\n<b>Next</b>\n\n61\n{_TIME}\n"
    doc = parse_subtitle_text(source, ".srt")
    result = prepare_document(doc, "fr", "remove")
    assert result == parse_subtitle_text(source.replace("<b>Next</b>", "Next"), ".srt")
    assert len(result.units) == 3
    result.units[0].tags["__speaker__"] = "New speaker"
    assert "__speaker__" not in doc.units[0].tags
