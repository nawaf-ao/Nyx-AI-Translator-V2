import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Nyx-AI-Translator.py"


def load_module():
    spec = importlib.util.spec_from_file_location("nyx_ai_translator_note", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_add_translator_note_to_srt_once():
    nyx = load_module()
    text = "1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n"

    with_note = nyx.add_translator_note_to_output(text, "srt", "Translated by Nyx-AI-Translator")
    twice = nyx.add_translator_note_to_output(with_note, "srt", "Translated by Nyx-AI-Translator")

    assert with_note.count("Translated by Nyx-AI-Translator") == 1
    assert twice.count("Translated by Nyx-AI-Translator") == 1
    assert "00:00:00,000 --> 00:00:03,000" in with_note
    assert "{\\an8}Translated by Nyx-AI-Translator" in with_note
    assert "NYX-TRANSLATION: generated-by=Nyx AI Translator" not in with_note
    assert with_note.index("Translated by Nyx-AI-Translator") < with_note.index("مرحبا")


def test_add_translator_note_to_ass_once_after_events_format():
    nyx = load_module()
    text = """[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,مرحبا\n"""

    with_note = nyx.add_translator_note_to_output(text, "ass", "Translated by Nyx-AI-Translator")
    twice = nyx.add_translator_note_to_output(with_note, "ass", "Translated by Nyx-AI-Translator")

    assert with_note.count("Translated by Nyx-AI-Translator") == 1
    assert twice.count("Translated by Nyx-AI-Translator") == 1
    assert "{\\an8}Translated by Nyx-AI-Translator" in with_note


def test_translate_subtitle_file_can_add_signature_note(tmp_path, monkeypatch):
    nyx = load_module()
    sub = tmp_path / "demo.en.srt"
    sub.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    cfg = nyx.default_config()
    cfg["general"]["add_translator_note"] = True

    monkeypatch.setattr(nyx, "translate_units", lambda units, *args, **kwargs: {units[0].id: "مرحبا"})

    out = nyx.translate_subtitle_file(sub, "en", "ar", "free", cfg, overwrite=True)

    text = out.read_text(encoding="utf-8")
    assert "Translated By Nyx Translator" in text
    assert "00:00:00,000 --> 00:00:03,000" in text
    assert "مرحبا" in text
