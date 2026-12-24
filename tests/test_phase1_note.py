import importlib.util
import sys
from pathlib import Path

import pytest

from nyx_ai_translator.pipeline.qa import add_translator_note_to_output as decorate
from nyx_ai_translator.subtitles import parse_subtitle_text
from nyx_ai_translator.subtitles.credits import DEFAULT_TRANSLATOR_NOTE, METADATA, SUBNYX_METADATA, authored_credit_id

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
    assert with_note == "0\n00:00:00,000 --> 00:00:03,000\n" + r"{\an8}Translated by Nyx-AI-Translator" + "\n\n" + text
    assert "NYX-TRANSLATION: generated-by=Nyx AI Translator" not in with_note
    assert with_note.index("Translated by Nyx-AI-Translator") < with_note.index("مرحبا")


def test_add_translator_note_to_ass_once_after_events_format():
    nyx = load_module()
    text = """[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,مرحبا\n"""

    with_note = nyx.add_translator_note_to_output(text, "ass", "Translated by Nyx-AI-Translator")
    twice = nyx.add_translator_note_to_output(with_note, "ass", "Translated by Nyx-AI-Translator")

    assert with_note.count("Translated by Nyx-AI-Translator") == 1
    assert twice.count("Translated by Nyx-AI-Translator") == 1
    assert r"{\an8\fscx70\fscy70}Translated by Nyx-AI-Translator" in with_note
    assert twice == with_note


@pytest.mark.parametrize("ext,section,size,override", [
    (".ass", "V4+ Styles", "40", r"{\an8\fs28}"),
    (".ssa", "V4 Styles", "27.5", r"{\an8\fs19.25}"),
    (".ass", "V4+ Styles", "NaN", r"{\an8\fscx70\fscy70}"),
    (".ssa", "V4 Styles", "0", r"{\an8\fscx70\fscy70}"),
])
def test_credit_size_inherits_last_default_style(ext, section, size, override):
    header = (
        f"[{section}]\nFormat: Fontsize, Name, ScaleX, ScaleY\n"
        f"Style: 64,Default,100,100\nStyle: {size},Default,125,90\nStyle: 18,Caption,100,100\n"
        "[Events]\nFormat: Start, End, Style, Actor, Effect, Text\n"
    )
    cue = "Dialogue: 0:00:05.00,0:00:07.00,Default,Kim,,{\\fs32}Hello\n"
    hidden = f"; {METADATA}\n; {SUBNYX_METADATA}\n" + header
    assert decorate(header + cue, ext, visible=False) == hidden + cue
    label = "ترجمة, Team"
    result = decorate(header + cue, ext, label)
    credit = "Dialogue: 0:00:00.00,0:00:03.00,Default,Nyx Translator,nyx-translator-credit,"
    assert result == f"; {METADATA}\n" + header + credit + override + label + "\n" + cue
    assert decorate(result, ext, label) == result


@pytest.mark.parametrize("field", ["Actor", "Effect"])
def test_partial_credit_fields_require_exact_opening(field):
    text = ("[V4+ Styles]\nFormat: Name, Fontsize\nStyle: Default,30\n"
            f"[Events]\nFormat: Start, End, {field}, Text\nDialogue: 0:00:04.00,0:00:06.00,,Hi\n")
    result = decorate(text, ".ass")
    prefix = r"{\an8\fs21}"
    assert prefix + DEFAULT_TRANSLATOR_NOTE in result
    for opening in (result, result.replace(prefix, r"{\an8}")):
        assert authored_credit_id(parse_subtitle_text(opening, ".ass")) == "1"
        assert decorate(opening, ".ass") == opening
    custom = decorate(text, ".ass", "Studio")
    assert decorate(custom, ".ass", "Studio") == custom
    lookalike = result.replace(prefix, r"{\an8\fs22}")
    assert authored_credit_id(parse_subtitle_text(lookalike, ".ass")) is None


@pytest.mark.parametrize("ext", [".vtt", ".webvtt"])
def test_vtt_credit_style_is_scoped_and_avoids_existing_classes(ext):
    header = ("WEBVTT\n\nSTYLE\n::cue(.nyx-translator-credit) { color: red; }\n\n"
              "REGION\nid:r\n\n")
    cue = ("id\n00:04.000 --> 00:06.000 region:r\n"
           "<c.blue.nyx-translator-credit-1>Hello</c> .nyx-translator-credit-2\n")
    legacy_hidden = header + f"NOTE {METADATA}\n\n"
    hidden = legacy_hidden + f"NOTE {SUBNYX_METADATA}\n\n"
    assert decorate(header + cue, ext, visible=False) == hidden + cue
    note = "A & <b> --> B"
    result = decorate(header + cue, ext, note)
    timing = "nyx-translator-note\n00:00:00.000 --> 00:00:03.000 line:5% position:50% align:center\n"
    rule = "STYLE\n::cue(.nyx-translator-credit-2) { font-size: 70%; }\n\n"
    assert result == legacy_hidden + rule + timing + "<c.nyx-translator-credit-2>A &amp; &lt;b> --&gt; B</c>\n\n" + cue
    assert decorate(result, ext, note) == result
    legacy = legacy_hidden + timing + "A &amp; &lt;b> --&gt; B\n\n" + cue
    assert decorate(legacy, ext, note) == legacy


def test_translate_subtitle_file_can_add_signature_note(tmp_path, monkeypatch):
    nyx = load_module()
    sub = tmp_path / "demo.en.srt"
    sub.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    cfg = nyx.default_config()
    cfg["general"]["add_translator_note"] = True

    monkeypatch.setattr(nyx, "translate_units", lambda units, *args, **kwargs: {units[0].id: "مرحبا"})

    out = nyx.translate_subtitle_file(sub, "en", "ar", "free", cfg, overwrite=True)

    text = out.read_text(encoding="utf-8")
    assert DEFAULT_TRANSLATOR_NOTE in text
    assert "00:00:00,000 --> 00:00:03,000" in text
    assert "مرحبا" in text
