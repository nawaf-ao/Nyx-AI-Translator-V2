import re

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.subtitles.ass import protect_ass_tags, restore_tags


@pytest.mark.parametrize("control", [r"{\i1}", r"{\b1}", r"{\u1}", r"{\c&HFFFFFF&}"])
def test_repeated_inline_override_does_not_replace_leading_control(control):
    source = control + "First" + r"{\r} second " + control + "third" + r"{\r}"
    protected, tags = protect_ass_tags(source)
    translated = protected.replace("First", "الأول").replace("second", "الثاني").replace("third", "الثالث")
    restored = restore_tags(translated, tags)
    assert restored.startswith(control)
    assert re.findall(r"\{[^{}]*\}", restored) == re.findall(r"\{[^{}]*\}", source)


@pytest.mark.parametrize("prefix", [r"{\i1}", r"{\i1}{\i1}", r"{\an8}{\i1}"])
def test_original_and_already_restored_controls_are_not_duplicated(prefix):
    source = prefix + "Hello " + r"{\i1}again{\i0}"
    protected, tags = protect_ass_tags(source)
    assert restore_tags(source, tags) == source
    restored = restore_tags(protected, tags)
    assert restored == source
    assert restore_tags(restored, tags) == source


def test_target_rebuild_retains_first_and_second_italic_spans():
    source = (
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        r"Dialogue: 0,0:00:01.00,0:00:05.00,Default,,0,0,0,,{\i1}You{\i0} are {\i1}really{\i0} wrong!"
        "\n"
    )
    doc = core.parse_subtitle_text(source, ".ass")
    translated = r"أنتم<TAG_2> بالفعل <TAG_3>مخطئون<TAG_4>!"
    output = core.rebuild_subtitle_for_target(doc, {"1": translated}, "ar")
    assert re.findall(r"\{[^{}]*\}", output) == re.findall(r"\{[^{}]*\}", source)
    assert core.validate_output(doc, output, "ar", rtl_inline_style_cleanup="off").ok


def test_leading_token_already_supplied_with_bidi_marker_is_not_duplicated():
    protected, tags = protect_ass_tags(r"{\i1}Hello{\i0}")
    translated = "\u200f<TAG_1>مرحبا<TAG_2>\u200f"
    restored = restore_tags(translated, tags)
    assert restored.count(r"{\i1}") == 1
