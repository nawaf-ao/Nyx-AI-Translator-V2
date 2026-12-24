import pytest

from nyx_ai_translator.pipeline import qa
from nyx_ai_translator import core


@pytest.mark.parametrize("prefix", ["لـ", "بـ", "ل", "ب"])
@pytest.mark.parametrize("number", ["200", "٢٠٠", "۲۰۰"])
def test_numeric_preposition_after_break_is_not_broken_arabic(prefix, number):
    text = f"المؤن<ASS_BREAK_1>{prefix} {number} ألف جندي"
    assert not qa.semantic_media_quality_issues("Rations for 200,000 troops", text, domain_pack="none")


@pytest.mark.parametrize("text", [
    "المؤن<ASS_BREAK_1>لـ الجنود", "المؤن<ASS_BREAK_1>ل الجنود",
    "المؤن لـ<ASS_BREAK_1>الجنود", "المؤن ل<ASS_BREAK_1>الجنود",
    "المؤن لـ<ASS_BREAK_1>اَلجنود",
])
def test_preposition_before_article_neither_rewritten_nor_flagged(text):
    assert qa.repair_arabic_line_break_prefixes(text) == text
    assert not qa.semantic_media_quality_issues("For the troops", text, domain_pack="none")


@pytest.mark.parametrize("text", ["ضع<ASS_BREAK_1>نا هنا", "ساعد<ASS_BREAK_1>ني الآن"])
def test_real_split_arabic_word_still_flagged(text):
    assert qa.semantic_media_quality_issues("For the troops", text, domain_pack="none")


def test_whole_output_numeric_prefix_passes_morphology_validation():
    source = core.parse_subtitle_text("1\n00:00:01,000 --> 00:00:03,000\nRations\nfor 200,000 troops\n", ".srt")
    output = "1\n00:00:01,000 --> 00:00:03,000\nالمؤن\nلـ 200 ألف جندي\n"
    assert qa.arabic_bound_morphology_issue_ids(source, output) == ()
