from dataclasses import replace

import pytest

from nyx_ai_translator.pipeline.edge_breaks import repair_plain_srt_wraps
from nyx_ai_translator.pipeline.readability import BUILTIN_PROFILES, reflow_text
from nyx_ai_translator.pipeline.sentence_style import Plan, restore
from nyx_ai_translator.pipeline.wrap_groups import preferred_wrap
from nyx_ai_translator.subtitles import parse_subtitle_text


MARK = "<ASS_BREAK_1>"


@pytest.mark.parametrize("left,right", [
    ("Go quickly,", "then tell everyone the news."),
    ("إنها تلميذة (علي أمين)", "وزميلتي في المدرسة."),
    ("وصل القطار،", "فأغلقوا الأبواب الآن."),
    ("We need cover.", "Then we can move."),
])
def test_plain_dialogue_prefers_a_balanced_phrase(left, right):
    source = left + " " + right
    assert restore(Plan("", [], [MARK]), source) == (left + MARK + right, 0)


def test_does_not_strand_tiny_tail_or_ignore_width():
    for text, width in [("Can you give us a little warning, please?", 42),
                        ("Relax and breathe, then walk home.", 19)]:
        idx = text.index(",") + 1
        gaps = [i for i, c in enumerate(text) if c == " "]
        fallback = next(i for i in gaps if i != idx)
        # Narrower profile below intentionally disqualifies the pause.
        if width == 19:
            width = 15
        assert preferred_wrap(text, gaps, [fallback], width) == [fallback]


def test_does_not_break_inside_short_group_after_comma():
    text = "Call (Alpha, Beta Gamma) right now"
    out, _ = restore(Plan("", [], [MARK]), text)
    assert "(Alpha, Beta Gamma)" in out and out.replace(MARK, " ") == text


@pytest.mark.parametrize("ass", [True, False])
def test_optional_reflow_preserves_literal_spacing(ass):
    text = "Come  inside, then bring the blue\u00a0book."
    profile = replace(BUILTIN_PROFILES["general"], characters_per_line=30)
    br = r"\N" if ass else "\n"
    assert reflow_text(text, profile, ass=ass) == text.replace(", ", "," + br)


def test_srt_edge_repair_uses_same_pause():
    doc = parse_subtitle_text("1\n00:00:01,000 --> 00:00:03,000\nWait right here\nthen go back.\n", ".srt")
    text = "Come inside, then bring the blue book."
    mapping = {"1": MARK + text}
    assert repair_plain_srt_wraps(doc, mapping) == ["1"]
    assert mapping["1"] == text.replace(", ", "," + MARK)
