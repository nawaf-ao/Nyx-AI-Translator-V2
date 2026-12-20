from __future__ import annotations


import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.ocr import (
    OcrBoundingBox,
    OcrCue,
    OcrRequest,
    OcrResult,
    OcrSettings,
    default_component_dir,
    resolve_ocr_language,
)
from nyx_ai_translator.ocr.languages import OcrLanguageError


@pytest.mark.parametrize(
    ("value", "code", "tesseract"),
    [
        ("English", "en", "eng"),
        ("eng", "en", "eng"),
        ("Arabic", "ar", "ara"),
        ("jpn", "ja", "jpn"),
        ("zh-TW", "zh-Hant", "chi_tra"),
    ],
)
def test_resolve_ocr_language_aliases(value, code, tesseract):
    language = resolve_ocr_language(value)
    assert language.code == code
    assert language.tesseract_code == tesseract
    assert language.model_filename == f"{tesseract}.traineddata"


def test_auto_ocr_language_uses_track_hint_but_rejects_unknown():
    assert resolve_ocr_language("auto", "eng").display_name == "English"
    with pytest.raises(OcrLanguageError, match="--ocr-language"):
        resolve_ocr_language("auto", "und")


def test_unsupported_ocr_language_lists_supported_choices():
    with pytest.raises(OcrLanguageError, match="Unsupported OCR language"):
        resolve_ocr_language("Klingon")


def test_ocr_settings_validate_and_serialize(tmp_path):
    settings = OcrSettings.from_mapping({
        "enabled": True,
        "engine": "tesseract",
        "language": "English",
        "components_dir": str(tmp_path),
        "allow_download": False,
        "install_confirmed": True,
        "confidence_threshold": 72,
        "cue_timeout_seconds": 12,
        "max_workers": 2,
    })
    assert settings.components_dir == tmp_path
    assert settings.as_dict()["confidence_threshold"] == 72.0
    assert settings.install_confirmed is True
    with pytest.raises(ValueError, match="between 0 and 100"):
        OcrSettings.from_mapping({"confidence_threshold": 101})
    with pytest.raises(ValueError, match="at least 1"):
        OcrSettings.from_mapping({"max_workers": 0})


def test_default_component_dir_is_user_scoped(monkeypatch, tmp_path):
    monkeypatch.setattr("nyx_ai_translator.ocr.config.platform.system", lambda: "Windows")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert default_component_dir() == tmp_path / "Nyx-AI-Translator" / "components" / "ocr"


def test_ocr_result_contract_is_json_ready(tmp_path):
    request = OcrRequest(tmp_path / "input.sup", "eng", track=SubtitleTrack(3, 0, 3, "hdmv_pgs_subtitle", "eng"))
    cue = OcrCue(1, 1000, 2500, "Hello", 98.5, OcrBoundingBox(10, 20, 300, 80), image_path=tmp_path / "cue.png")
    result = OcrResult(request, [cue], "tesseract", "5.5.0", "eng.traineddata", elapsed_seconds=1.25)
    payload = result.as_dict()
    assert payload["cue_count"] == 1
    assert payload["cues"][0]["position"]["width"] == 300
    assert payload["language"] == "eng"


def test_invalid_ocr_cue_timing_and_confidence_are_rejected():
    with pytest.raises(ValueError, match="end time"):
        OcrCue(1, 1000, 1000)
    with pytest.raises(ValueError, match="confidence"):
        OcrCue(1, 1000, 1001, confidence=101)


def test_default_config_contains_optional_ocr_section():
    cfg = core.default_config()
    assert cfg["ocr"]["enabled"] is False
    assert cfg["ocr"]["engine"] == "auto"
    assert cfg["ocr"]["allow_download"] is True


def test_cli_ocr_options_update_config_for_existing_text_pipeline(tmp_path, monkeypatch):
    source = tmp_path / "sample.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
    captured = {}

    def fake_translate(path, source_language, target_language, provider, cfg, **kwargs):
        captured.update(cfg["ocr"])
        return tmp_path / "sample.ar.srt"

    monkeypatch.setattr(core, "load_config", core.default_config)
    monkeypatch.setattr(core, "translate_input_file", fake_translate)
    rc = core.main([
        "--subtitle", str(source), "--to", "ar", "--ocr",
        "--ocr-language", "English", "--ocr-engine", "tesseract",
        "--ocr-components-dir", str(tmp_path / "components"),
        "--ocr-no-download", "--ocr-install-runtime", "--keep-ocr-intermediate",
    ])
    assert rc == 0
    assert captured["enabled"] is True
    assert captured["language"] == "English"
    assert captured["engine"] == "tesseract"
    assert captured["allow_download"] is False
    assert captured["install_confirmed"] is True


def test_needs_ocr_message_points_to_standard_nyx_flags():
    message = core.needs_ocr_message(SubtitleTrack(3, 0, 3, "hdmv_pgs_subtitle", "eng"))
    assert "--ocr" in message
    assert "--ocr-language" in message
    assert "Docker" not in message
