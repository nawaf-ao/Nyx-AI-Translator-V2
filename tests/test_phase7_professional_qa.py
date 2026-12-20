from nyx_ai_translator.pipeline.qa import professional_subtitle_qa
from nyx_ai_translator.subtitles import parse_subtitle_text


def test_inherited_five_minute_hi_is_source_observation_not_translation_failure():
    source = "1\n00:00:00,000 --> 00:05:00,000\nHi\n"
    doc = parse_subtitle_text(source, ".srt")
    report = professional_subtitle_qa(doc, {"1": "مرحبا"})
    assert any(issue.origin == "source" for issue in report.issues)
    assert not any(issue.origin == "translation" for issue in report.issues)
    assert not any(issue.severity == "error" for issue in report.issues)


def test_dense_source_crawl_is_not_blown_up_into_translation_error():
    crawl = "A long time ago " * 100
    source = f"1\n00:00:01,000 --> 00:00:30,000\n{crawl}\n"
    doc = parse_subtitle_text(source, ".srt")
    report = professional_subtitle_qa(doc, {"1": "قصة طويلة " * 80}, mode="pro")
    assert any(issue.origin == "source" for issue in report.issues)
    assert not any(issue.origin == "pipeline" for issue in report.issues)


def test_translation_only_expansion_is_suspicious_and_invalid_duration_is_pipeline_error():
    source = "1\n00:00:01,000 --> 00:00:02,000\nHi\n\n2\n00:00:04,000 --> 00:00:03,000\nBye\n"
    doc = parse_subtitle_text(source, ".srt")
    report = professional_subtitle_qa(doc, {"1": "مرحبا " * 20, "2": "وداعا"})
    assert any(issue.origin == "translation" and issue.code == "translation-expansion" for issue in report.issues)
    assert any(issue.origin == "pipeline" and issue.code == "invalid-duration" for issue in report.issues)


def test_deterministic_translation_qa_detects_content_and_consistency_regressions():
    source = """1
00:00:01,000 --> 00:00:03,000
Room 12 (east)

2
00:00:04,000 --> 00:00:06,000
- Hello
- Goodbye

3
00:00:07,000 --> 00:00:09,000
Open the gate

4
00:00:10,000 --> 00:00:12,000
Close the window

5
00:00:13,000 --> 00:00:15,000
Leave the city

6
00:00:16,000 --> 00:00:18,000
Open the gate
"""
    doc = parse_subtitle_text(source, ".srt")
    report = professional_subtitle_qa(doc, {
        "1": "الغرفة 13 الشرق",
        "2": "مرحباً وداعاً",
        "3": "نفس الترجمة",
        "4": "نفس الترجمة",
        "5": "نفس الترجمة",
        "6": "ترجمة مختلفة",
    })
    codes = {issue.code for issue in report.issues}
    assert {"numeric-content-changed", "bracket-balance-changed",
            "dual-speaker-dialogue-lost", "suspicious-identical-target",
            "inconsistent-repeated-source"} <= codes
