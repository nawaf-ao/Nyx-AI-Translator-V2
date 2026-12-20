import csv
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Nyx-AI-Translator.py"


def load_module():
    spec = importlib.util.spec_from_file_location("nyx_ai_translator_qa_review", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_validate_output_reports_low_arabic_ratio_and_leftover_english():
    nyx = load_module()
    source = """1
00:00:01,000 --> 00:00:02,000
Hello

2
00:00:03,000 --> 00:00:04,000
World
"""
    doc = nyx.parse_subtitle_text(source, ".srt")
    output = nyx.rebuild_subtitle(doc, {"1": "مرحبا", "2": "this should be Arabic"})

    result = nyx.validate_output(doc, output, target_language="ar")

    assert any("Arabic quality warning" in warning for warning in result.warnings)
    assert any("low Arabic ratio" in warning for warning in result.warnings)


def test_validate_output_detects_placeholder_corruption_in_rebuilt_output():
    nyx = load_module()
    source = """[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\an8}Hello\\Nthere
"""
    doc = nyx.parse_subtitle_text(source, ".ass")
    # Simulate a corrupted provider result by bypassing restore_tags/rebuild and validating raw bad output.
    bad_output = """[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,مرحبا هناك
"""

    result = nyx.validate_output(doc, bad_output, target_language="ar")

    assert any("missing subtitle styling/control" in error for error in result.errors)


def test_write_review_csv_contains_original_translation_and_warnings(tmp_path):
    nyx = load_module()
    source = """1
00:00:01,000 --> 00:00:02,000
Hello

2
00:00:03,000 --> 00:00:04,000
World
"""
    doc = nyx.parse_subtitle_text(source, ".srt")
    translations = {"1": "مرحبا", "2": "world"}
    output = nyx.rebuild_subtitle(doc, translations)
    validation = nyx.validate_output(doc, output, target_language="ar")
    review_path = tmp_path / "review.csv"

    nyx.write_review_csv(review_path, doc, translations, validation, provider="openrouter")

    rows = list(csv.DictReader(review_path.open(encoding="utf-8")))
    assert rows[0]["id"] == "1"
    assert rows[0]["original"] == "Hello"
    assert rows[0]["translated"] == "مرحبا"
    assert rows[0]["provider"] == "openrouter"
    assert rows[1]["id"] == "2"
    assert rows[1]["translated"] == "world"
    assert "warning" in rows[1]["severity"]


def test_review_csv_restores_ass_controls_before_warning_check(tmp_path):
    nyx = load_module()
    source = """[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hello\\Nworld\n"""
    doc = nyx.parse_subtitle_text(source, ".ass")
    unit = doc.units[0]
    translations = {unit.id: "?????<ASS_BREAK_1>???????"}
    output = nyx.rebuild_subtitle(doc, translations)
    validation = nyx.validate_output(doc, output, target_language="ar")
    review_path = tmp_path / "review.csv"
    nyx.write_review_csv(review_path, doc, translations, validation, provider="openrouter")
    row = list(csv.DictReader(review_path.open(encoding="utf-8")))[0]
    assert row["translated"] == "?????\\N???????"
    assert "missing subtitle styling/control" not in row["warnings"]


def test_ass_arabic_ratio_ignores_latin_metadata():
    nyx = load_module()
    source = """[Script Info]\nTitle: English metadata title\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: Default,Arial,20\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hello world\n"""
    doc = nyx.parse_subtitle_text(source, ".ass")
    output = nyx.rebuild_subtitle(doc, {doc.units[0].id: "????? ???????"})
    result = nyx.validate_output(doc, output, target_language="ar")
    assert not any("low Arabic ratio" in warning for warning in result.warnings)


def test_translate_subtitle_file_writes_review_csv_when_requested(tmp_path, monkeypatch):
    nyx = load_module()
    sub = tmp_path / "demo.en.srt"
    sub.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    cfg = nyx.default_config()
    monkeypatch.setattr(nyx, "translate_units", lambda units, *args, **kwargs: {units[0].id: "مرحبا"})

    out = nyx.translate_subtitle_file(sub, "en", "ar", "free", cfg, overwrite=True, review_csv=True)

    review = out.with_suffix(".review.csv")
    assert review.exists()
    text = review.read_text(encoding="utf-8")
    assert "Hello" in text
    assert "مرحبا" in text


def test_main_translator_note_cli_enables_signature(monkeypatch, tmp_path, capsys):
    nyx = load_module()
    sub = tmp_path / "demo.en.srt"
    sub.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    monkeypatch.setattr(nyx, "translate_units", lambda units, *args, **kwargs: {units[0].id: "مرحبا"})
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))

    rc = nyx.main(["--subtitle", str(sub), "--to", "ar", "--provider", "free", "--overwrite", "--translator-note", "on"])

    assert rc == 0
    out_path = Path(capsys.readouterr().out.strip())
    assert "Translated By Nyx Translator" in out_path.read_text(encoding="utf-8")
