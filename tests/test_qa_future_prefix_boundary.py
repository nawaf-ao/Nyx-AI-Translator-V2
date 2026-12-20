import re
import pytest
from nyx_ai_translator.pipeline import qa


@pytest.mark.parametrize("text,expected", [
    ("أنا أوهون، سأ <ASS_BREAK_1>خترق جبهتك", "أنا أوهون،<ASS_BREAK_1>سأخترق جبهتك"),
    ("أنا هنا سأ\\Nفجر هذا", "أنا هنا\\Nسأفجر هذا"),
    ("أنا هنا وسأ\\Nعود", "أنا هنا\\Nوسأعود"),
    ("أنا هنا\\Nسأ فعلها", "أنا هنا\\Nسأفعلها"),
])
def test_first_person_future_prefix_keeps_letters_and_marker_order(text, expected):
    fixed = qa.repair_arabic_line_break_prefixes(text)
    assert fixed == expected
    assert re.findall(r"<ASS_BREAK_\d+>|\\[Nn]", fixed) == re.findall(r"<ASS_BREAK_\d+>|\\[Nn]", text)
    assert re.findall(r"[\u0621-\u064a]", fixed) == re.findall(r"[\u0621-\u064a]", text)
    assert not qa.semantic_media_quality_issues("I will do it", fixed, domain_pack="none")


@pytest.mark.parametrize("text", [
    "نملك ست\\Nمدن", "لديه سن\\Nذهبية", "حرف سي\\Nمكتوب", "قل «سأ»\\Nفقط",
    "سأ\\Nفعلها", "أنا هنا سأ<TAG_1>\\Nفعلها", "أنا هنا سأ\\N200",
])
def test_no_ambiguous_or_empty_line_or_style_crossing_repair(text):
    assert qa.repair_arabic_line_break_prefixes(text) == text


def test_unrepairable_first_line_stub_is_flagged():
    assert qa.semantic_media_quality_issues("I will do it", "سأ<ASS_BREAK_1>فعلها", domain_pack="none")


@pytest.mark.parametrize("punct", ["--", "—", "،", "!"])
def test_conjunction_touching_punctuation_before_break_is_repaired(punct):
    text = f"الجيش المركزي{punct}و<ASS_BREAK_1>المواجهة النهائية"
    assert qa.semantic_media_quality_issues("the army--and the showdown", text, domain_pack="none")
    fixed = qa.repair_arabic_line_break_prefixes(text)
    assert fixed == f"الجيش المركزي{punct}<ASS_BREAK_1>والمواجهة النهائية"
    assert not qa.semantic_media_quality_issues("the army--and the showdown", fixed, domain_pack="none")
