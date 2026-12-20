from nyx_ai_translator.pipeline.output_modes import bilingual_translations, normalize_targets
from nyx_ai_translator.subtitles import parse_subtitle_text, rebuild_subtitle


def test_targets_are_deduplicated_but_remain_separate_languages():
    assert normalize_targets("ar", "French,ar,ja") == ["ar", "fr", "ja"]


def test_bilingual_srt_is_composed_locally_without_changing_timing():
    source = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"
    doc = parse_subtitle_text(source, ".srt")
    output = rebuild_subtitle(doc, bilingual_translations(doc, {"1": "مرحبا"}))
    assert "Hello\nمرحبا" in output
    assert "00:00:01,000 --> 00:00:02,000" in output


def test_bilingual_ass_uses_ass_line_break_and_preserves_tags():
    source = "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\i1}Hello\n"
    doc = parse_subtitle_text(source, ".ass")
    output = rebuild_subtitle(doc, bilingual_translations(doc, {"1": "مرحبا"}))
    assert "{\\i1}Hello\\Nمرحبا" in output
