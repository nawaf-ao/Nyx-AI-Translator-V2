import importlib.util
import sys
from pathlib import Path

from nyx_ai_translator.subtitles import restore_tags

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Nyx-AI-Translator.py"


def load_module():
    spec = importlib.util.spec_from_file_location("nyx_ai_translator_ass", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_parse_ass_uses_events_format_when_text_field_is_not_standard_position():
    nyx = load_module()
    source = """[Events]\nFormat: Start, End, Text, Style\nDialogue: 0:00:01.00,0:00:02.00,Hello from custom format,Default\n"""

    doc = nyx.parse_subtitle_text(source, ".ass")

    assert len(doc.units) == 1
    assert doc.units[0].text == "Hello from custom format"


def test_rebuild_ass_preserves_dynamic_format_suffix_fields():
    nyx = load_module()
    source = """[Events]\nFormat: Start, End, Text, Style\nDialogue: 0:00:01.00,0:00:02.00,Hello from custom format,Default\n"""
    doc = nyx.parse_subtitle_text(source, ".ass")

    rebuilt = nyx.rebuild_subtitle(doc, {"1": "مرحبا من التنسيق المخصص"})

    assert "Dialogue: 0:00:01.00,0:00:02.00,مرحبا من التنسيق المخصص,Default" in rebuilt


def test_parse_ass_skips_vector_drawing_control_lines():
    nyx = load_module()
    source = """[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:02.00,Signs,,0,0,0,,{\\p1}m 0 0 l 10 10{\\p0}\nDialogue: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,Real dialogue\n"""

    doc = nyx.parse_subtitle_text(source, ".ass")

    assert [unit.text for unit in doc.units] == ["Real dialogue"]


def test_restore_tags_removes_only_stray_internal_placeholder_tokens():
    restored = restore_tags(
        "<TAG_1>مرحباً</TAG_1> <ASS_BREAK_9>بكم<INLINE_TAG_7>",
        {"<TAG_1>": "{\\i1}"},
    )

    assert restored == "{\\i1}مرحباً بكم"
