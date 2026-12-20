from nyx_ai_translator import core
from nyx_ai_translator.models import SubtitleDocument, TranslationUnit
from nyx_ai_translator.subtitles import parse_ass, parse_srt, parse_vtt, rebuild_subtitle


def test_core_uses_extracted_subtitle_models_and_functions():
    assert core.TranslationUnit is TranslationUnit
    assert core.SubtitleDocument is SubtitleDocument
    assert core.parse_ass is parse_ass
    assert core.parse_srt is parse_srt
    assert core.parse_vtt is parse_vtt
    assert core.rebuild_subtitle is rebuild_subtitle


def test_extracted_srt_module_roundtrip():
    source = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"
    doc = parse_srt(source, ".srt")
    assert rebuild_subtitle(doc, {"1": "مرحبا"}) == "1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n"


def test_extracted_ass_module_preserves_dynamic_fields_and_tags():
    source = (
        "[Events]\n"
        "Format: Layer, Start, End, Style, Text, Effect\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,{\\an8}Hello,fx\n"
    )
    doc = parse_ass(source, ".ass")
    assert rebuild_subtitle(doc, {"1": "مرحبا"}) == source.replace("Hello", "مرحبا")


def test_extracted_vtt_module_preserves_webvtt_shell():
    source = "WEBVTT\n\n00:01.000 --> 00:02.000 line:90%\nHello\n"
    doc = parse_vtt(source, ".vtt")
    assert doc.output_ext == ".vtt"
    assert rebuild_subtitle(doc, {"1": "مرحبا"}) == source.replace("Hello", "مرحبا")
