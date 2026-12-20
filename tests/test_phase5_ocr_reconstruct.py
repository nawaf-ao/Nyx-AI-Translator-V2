from __future__ import annotations


import pytest

from nyx_ai_translator.ocr.pgs import PgsCrop
from nyx_ai_translator.ocr.reconstruct import (
    clean_ocr_text,
    ocr_results_to_cues,
    serialize_ocr_srt,
    write_ocr_srt,
)
from nyx_ai_translator.ocr.tesseract import TesseractCueResult


def result(index=1, start=2993, end=4161, text="Hello"):
    return TesseractCueResult(
        index, start, end, text, 95.0, 80.0, "color-dark", 6, 0.2, [],
        PgsCrop(10, 20, 300, 60), False, [],
    )


def test_contextual_pipe_pronoun_repair_is_narrow_and_auditable():
    cleaned = clean_ocr_text("| told you.\nAm | serious?\n- | look forward to it.\n|... Sorry.")
    assert cleaned.text == "I told you.\nAm I serious?\n- I look forward to it.\nI... Sorry."
    assert cleaned.repairs == ("standalone-pipe-to-I:4",)
    assert cleaned.warnings == ()
    assert clean_ocr_text("A | B").text == "A | B"
    assert clean_ocr_text("pipe | separator").text == "pipe I separator"
    assert clean_ocr_text("| told you", "ara").text == "| told you"


def test_cleanup_normalizes_whitespace_without_destroying_lines():
    assert clean_ocr_text("  First   line \r\n\r\n Second\tline  ").text == "First line\nSecond line"


@pytest.mark.parametrize("text", [
    "Do they hate Youl?", "Do they trust Youl?", "Do they hate Yara?",
    "They hate\nYoul!", "They hate YOUL!", "They hate youl!", "They hate YouI?",
])
def test_cleanup_keeps_recognized_words_regardless_of_nearby_dialogue(text):
    raw = result(text=text)
    cues, repairs = ocr_results_to_cues([raw])
    assert repairs == {}
    assert raw.text == cues[0].text == text
    assert serialize_ocr_srt(cues) == f"1\n00:00:02,993 --> 00:00:04,161\n{text}\n"


def test_glyph_repair_preserves_nearby_name_and_original_recognition():
    raw = result(text="| hate Youl!")
    cues, repairs = ocr_results_to_cues([raw])
    assert raw.text == "| hate Youl!"
    assert cues[0].text == "I hate Youl!"
    assert repairs == {1: ("standalone-pipe-to-I:1",)}


def test_results_convert_to_positioned_cues_and_record_repairs():
    cues, repairs = ocr_results_to_cues([result(text="but | guess")])
    assert cues[0].text == "but I guess"
    assert cues[0].position and cues[0].position.x == 10
    assert cues[0].warnings == []
    assert repairs == {1: ("standalone-pipe-to-I:1",)}


def test_srt_serialization_is_utf8_ready_and_millisecond_exact(tmp_path):
    cues, _ = ocr_results_to_cues([
        result(1, 2993, 4161, "First\nline"),
        result(2, 5370, 7414, "Second"),
    ])
    expected = (
        "1\n00:00:02,993 --> 00:00:04,161\nFirst\nline\n\n"
        "2\n00:00:05,370 --> 00:00:07,414\nSecond\n"
    )
    assert serialize_ocr_srt(cues) == expected
    path = write_ocr_srt(cues, tmp_path / "ocr.en.srt")
    assert path.read_bytes() == expected.encode("utf-8")


def test_missing_end_time_is_rejected():
    with pytest.raises(ValueError, match="end time"):
        ocr_results_to_cues([result(end=None)])
