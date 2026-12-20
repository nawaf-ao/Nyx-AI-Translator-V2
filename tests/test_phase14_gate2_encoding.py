import codecs
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.subtitle_encoding import (
    SubtitleEncodingError,
    SubtitleEncodingUncertain,
    decode_subtitle_bytes,
    normalize_encoding,
    read_subtitle_text,
)


SRT = "1\n00:00:01,000 --> 00:00:03,000\n{line}\n"


@pytest.mark.parametrize(
    ("encoding", "payload_encoding", "expected"),
    [
        ("utf-8", "utf-8", "Hello café"),
        ("utf-8-sig", "utf-8-sig", "Hello café"),
        ("utf-16-le", "utf-16", "Hello café"),
        ("utf-16-be", "utf-16", "Hello café"),
        ("utf-32-le", "utf-32", "Hello café"),
        ("utf-32-be", "utf-32", "Hello café"),
    ],
)
def test_bom_and_unicode_inputs_decode_exactly(
    encoding: str, payload_encoding: str, expected: str,
) -> None:
    text = SRT.format(line=expected)
    if encoding == "utf-8":
        data = text.encode("utf-8")
    elif encoding == "utf-8-sig":
        data = text.encode("utf-8-sig")
    elif encoding == "utf-16-le":
        data = codecs.BOM_UTF16_LE + text.encode("utf-16-le")
    elif encoding == "utf-16-be":
        data = codecs.BOM_UTF16_BE + text.encode("utf-16-be")
    elif encoding == "utf-32-le":
        data = codecs.BOM_UTF32_LE + text.encode("utf-32-le")
    else:
        data = codecs.BOM_UTF32_BE + text.encode("utf-32-be")

    decision = decode_subtitle_bytes(data)

    assert expected in decision.text
    assert decision.encoding == payload_encoding
    assert "\ufffd" not in decision.text


def test_utf16_without_bom_uses_null_pattern() -> None:
    decision = decode_subtitle_bytes(
        SRT.format(line="Plain text").encode("utf-16-le")
    )
    assert decision.encoding == "utf-16-le"
    assert decision.method == "utf16-null-pattern"


def test_windows_1252_subtitle_is_detected_without_replacement() -> None:
    text = SRT.format(line="Café déjà vu — bientôt")
    decision = decode_subtitle_bytes(text.encode("cp1252"))
    assert decision.encoding == "cp1252"
    assert "Café déjà vu" in decision.text
    assert "\ufffd" not in decision.text


def test_windows_1256_arabic_subtitle_is_detected() -> None:
    text = SRT.format(line="مرحبا بالعالم، كيف حالك؟")
    decision = decode_subtitle_bytes(text.encode("cp1256"))
    assert decision.encoding == "cp1256"
    assert "مرحبا بالعالم" in decision.text
    assert decision.confidence >= 0.90


def test_ambiguous_legacy_input_stops_before_translation() -> None:
    with pytest.raises(SubtitleEncodingUncertain) as caught:
        decode_subtitle_bytes(b"Price: \x80")
    assert "no provider request was made" in str(caught.value)
    assert "cp1252" in caught.value.candidates


def test_explicit_override_is_strict_and_does_not_modify_source(
    tmp_path: Path,
) -> None:
    source = tmp_path / "legacy.en.srt"
    original = SRT.format(line="Price: €").encode("cp1252")
    source.write_bytes(original)

    decision = read_subtitle_text(source, override="windows-1252")

    assert "Price: €" in decision.text
    assert decision.method == "user-override"
    assert source.read_bytes() == original
    with pytest.raises(SubtitleEncodingError):
        read_subtitle_text(source, override="utf-8")


def test_estimate_reports_encoding_and_accepts_override(tmp_path: Path) -> None:
    source = tmp_path / "legacy.ar.srt"
    source.write_bytes(SRT.format(line="مرحبا بالعالم").encode("cp1256"))

    report = core.estimate_file(source, input_encoding="windows-1256")

    assert report["units"] == 1
    assert report["input_encoding"]["encoding"] == "cp1256"
    assert report["input_encoding"]["method"] == "user-override"


def test_gui_job_contract_rejects_unknown_encoding() -> None:
    with pytest.raises(ValueError, match="Unknown subtitle encoding"):
        GuiJobSpec(input_path="sample.srt", input_encoding="made-up-encoding")
    assert (
        GuiJobSpec(input_path="sample.srt", input_encoding="windows-1256")
        .input_encoding
        == "windows-1256"
    )


def test_normalize_encoding_aliases() -> None:
    assert normalize_encoding("Windows-1252") == "cp1252"
    assert normalize_encoding("windows-1256") == "cp1256"
    assert normalize_encoding("UTF16-LE") == "utf-16-le"
