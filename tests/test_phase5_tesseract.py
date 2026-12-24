from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from nyx_ai_translator.ocr.components import ComponentSpec, InstalledComponent, TesseractRuntime
from nyx_ai_translator.ocr.languages import resolve_ocr_language
from nyx_ai_translator.ocr.pgs import PgsCrop
from nyx_ai_translator.ocr.render import RenderedPgsComposition, preprocessing_variants
from nyx_ai_translator.ocr.tesseract import (
    OcrRecognitionError,
    parse_tesseract_tsv,
    recognize_rendered_cue,
    suspicious_ocr_text,
)


HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"


def row(line: int, word: int, confidence: float, text: str) -> str:
    return f"5\t1\t1\t1\t{line}\t{word}\t0\t0\t10\t10\t{confidence}\t{text}\n"


def fixture():
    rendered = RenderedPgsComposition(
        1, 1000, 2000, Image.new("RGBA", (100, 30), "white"),
        PgsCrop(10, 20, 100, 30), 1920, 1080, False,
    )
    runtime = TesseractRuntime(Path("tesseract"), "5.5", False)
    spec = ComponentSpec("eng.traineddata", "1", "https://example", 1, "0" * 40, "git-sha1")
    model = InstalledComponent(spec, Path("tessdata/eng.traineddata"), "0" * 64)
    return rendered, runtime, model, resolve_ocr_language("English")


def test_ocr_avoids_pillow_imagemath(monkeypatch):
    # Reassess the CVE-2026-137940 exception before introducing either module.
    import sys

    package = Path(__file__).resolve().parents[1] / "nyx_ai_translator"
    for path in package.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "ImageMath" not in source and "_imagingmath" not in source, path

    for module in ("PIL.ImageMath", "PIL._imagingmath"):
        monkeypatch.setitem(sys.modules, module, None)
    rendered, *_ = fixture()
    variants = preprocessing_variants(rendered)
    assert [variant.image.mode for variant in variants] == ["RGB", "L", "1"]


def runner_for(outputs):
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        output = outputs[len(calls) - 1]
        return SimpleNamespace(returncode=0, stdout=output.encode(), stderr=b"")

    return runner, calls


def test_parse_tsv_reconstructs_lines_and_character_weighted_words():
    text, words = parse_tesseract_tsv(HEADER + row(1, 1, 90, "Hello") + row(1, 2, 80, "world") + row(2, 1, 70, "Again"))
    assert text == "Hello world\nAgain"
    assert [word.confidence for word in words] == [90, 80, 70]


def test_parse_tsv_does_not_treat_leading_quote_as_multiline_csv_field():
    text, words = parse_tesseract_tsv(
        HEADER + row(1, 1, 95, '"Wow,') + row(1, 2, 96, "cried") + row(1, 3, 97, "Nellie.")
    )
    assert text == '"Wow, cried Nellie.'
    assert len(words) == 3


def test_arabic_raw_line_is_last_resort_and_always_flagged():
    from dataclasses import replace

    rendered, runtime, model, _ = fixture()
    im = Image.new("RGBA", (110, 20))
    for x in range(5, 100, 5):
        im.paste("white", (x, 4, x+2, 15))
    rendered = replace(rendered, image=im)
    language = resolve_ocr_language("Arabic")
    text = "انتظر عند الباب"
    runner, calls = runner_for([HEADER]*5 + [HEADER + row(1, 1, 92, text)])
    result = recognize_rendered_cue(rendered, runtime, model, language, runner=runner)
    assert result.text == text and len(calls) == 6
    assert "check-raw-line-recovery" in result.warnings
    assert result.page_segmentation_mode == 13
    from nyx_ai_translator.ocr.reconstruct import ocr_results_to_cues
    assert "check-raw-line-recovery" in ocr_results_to_cues([result], "ara")[0][0].warnings
    runner, calls = runner_for([HEADER + row(1, 1, 93, text)]*2)
    result = recognize_rendered_cue(rendered, runtime, model, language, runner=runner)
    assert len(calls) == 2 and "check-raw-line-recovery" not in result.warnings


def test_high_confidence_color_attempt_is_compared_with_binary_before_stopping():
    rendered, runtime, model, language = fixture()
    runner, calls = runner_for([HEADER + row(1, 1, 96, "Hello")] * 2)
    result = recognize_rendered_cue(rendered, runtime, model, language, runner=runner)
    assert result.text == "Hello"
    assert result.confidence == 96
    assert len(calls) == 2
    assert "tessedit_create_tsv=1" in calls[0]


def test_low_confidence_and_suspicious_attempts_retry_and_choose_best():
    rendered, runtime, model, language = fixture()
    runner, calls = runner_for([
        HEADER + row(1, 1, 45, "|"),
        HEADER + row(1, 1, 88, "Better"),
    ])
    result = recognize_rendered_cue(rendered, runtime, model, language, runner=runner)
    assert result.text == "Better"
    assert result.variant == "alpha-binary"
    assert len(result.attempts) == 2
    assert len(calls) == 2


def test_symbol_only_dialogue_line_retries_and_selects_clean_binary_result():
    rendered, runtime, model, language = fixture()
    broken = HEADER + row(1, 1, 96, "Hello") + row(2, 1, 90, "0]\\")
    clean = HEADER + row(1, 1, 96, "Hello") + row(2, 1, 95, "Okay")
    runner, calls = runner_for([broken, clean])
    result = recognize_rendered_cue(rendered, runtime, model, language, runner=runner)
    assert result.text == "Hello\nOkay"
    assert result.variant == "alpha-binary"
    assert len(calls) == 2


def test_clean_but_incomplete_color_attempt_loses_to_stronger_binary_result():
    rendered, runtime, model, language = fixture()
    incomplete = HEADER + row(1, 1, 86, "entering")
    complete = HEADER + row(1, 1, 96, "I") + row(2, 1, 96, "entering")
    runner, calls = runner_for([incomplete, complete])
    result = recognize_rendered_cue(rendered, runtime, model, language, runner=runner)
    assert result.text == "I\nentering"
    assert result.variant == "alpha-binary"
    assert len(calls) == 2


def test_high_confidence_trademark_garble_loses_to_clean_color_result():
    rendered, runtime, model, language = fixture()
    clean = HEADER + row(1, 1, 76, "Help!")
    garbled = HEADER + row(1, 1, 96, "Help!™")
    runner, calls = runner_for([clean, garbled, clean])
    result = recognize_rendered_cue(rendered, runtime, model, language, runner=runner)
    assert result.text == "Help!"
    assert result.variant == "color-dark"
    assert len(calls) == 3


def test_wide_multiline_result_does_not_fall_through_to_single_line_psm7():
    rendered, runtime, model, language = fixture()
    rendered = RenderedPgsComposition(
        rendered.index, rendered.start_ms, rendered.end_ms,
        Image.new("RGBA", (240, 30), "white"), rendered.position,
        rendered.canvas_width, rendered.canvas_height, rendered.forced,
    )
    multiline = HEADER + row(1, 1, 95, "|") + row(2, 1, 96, "entering")
    runner, calls = runner_for([multiline, multiline, multiline])
    result = recognize_rendered_cue(rendered, runtime, model, language, runner=runner)
    assert result.text == "|\nentering"
    assert result.page_segmentation_mode == 6
    assert len(calls) == 3


def test_all_empty_attempts_raise_actionable_error():
    rendered, runtime, model, language = fixture()
    runner, _ = runner_for([HEADER] * 5)
    with pytest.raises(OcrRecognitionError, match="all Tesseract attempts failed"):
        recognize_rendered_cue(rendered, runtime, model, language, runner=runner)


@pytest.mark.parametrize(
    ("text", "warning"),
    [("| Hello", "standalone-pipe"), ("????", "no-letters"), ("a������", "repeated-character")],
)
def test_suspicious_text_signals(text, warning):
    assert warning in suspicious_ocr_text(text)


@pytest.mark.parametrize(
    ("text", "warning"),
    [("Hello\n0] \\", "no-letter-line"), ("Hello\n= \\[e}", "symbol-heavy-line")],
)
def test_suspicious_line_level_signals(text, warning):
    assert warning in suspicious_ocr_text(text)


@pytest.mark.parametrize(
    ("text", "warning"),
    [("Pear! frowned.", "mid-sentence-exclamation"), ("Help!™", "unexpected-symbol")],
)
def test_suspicious_selection_symbols(text, warning):
    assert warning in suspicious_ocr_text(text)
