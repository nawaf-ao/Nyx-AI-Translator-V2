from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from nyx_ai_translator.ocr import components


@mock.patch.object(components, "ensure_language_model")
@mock.patch.object(components, "ensure_tesseract_runtime")
def test_bootstrap_provisions_default_english_model(ensure_runtime, ensure_model):
    runtime = object()
    model = object()
    ensure_runtime.return_value = runtime
    ensure_model.return_value = model
    root = Path("components")

    result = components.ensure_standard_windows_ocr(
        root,
        allow_download=True,
        allow_install=True,
    )

    assert result == (runtime, model)
    ensure_runtime.assert_called_once_with(
        root,
        allow_download=True,
        allow_install=True,
    )
    language = ensure_model.call_args.args[0]
    assert language.tesseract_code == "eng"
    ensure_model.assert_called_once_with(language, root, allow_download=True)


def test_missing_model_error_has_gui_and_cli_guidance(tmp_path):
    language = next(
        item for item in components.supported_ocr_languages()
        if item.tesseract_code == "eng"
    )
    with pytest.raises(components.OcrComponentConsentRequired) as caught:
        components.ensure_language_model(language, tmp_path, allow_download=False)

    message = str(caught.value)
    assert "Allow Nyx-managed OCR components/language model download if missing" in message
    assert "--ocr-no-download" in message


def test_installer_uses_standard_ocr_bootstrap():
    installer = Path(__file__).resolve().parents[1] / "install-windows-full.ps1"
    text = installer.read_text(encoding="utf-8")
    assert "ensure_standard_windows_ocr" in text
    assert "Default English OCR model" in text


def test_missing_or_corrupt_installed_model_is_not_reported_as_available(tmp_path):
    language = next(
        item for item in components.supported_ocr_languages()
        if item.tesseract_code == "eng"
    )
    assert components.find_language_model(language, tmp_path) is None

    corrupt = tmp_path / "tessdata" / "eng.traineddata"
    corrupt.parent.mkdir(parents=True)
    corrupt.write_bytes(b"not a valid traineddata file")
    assert components.find_language_model(language, tmp_path) is None


def test_gui_uses_runtime_readiness_and_downloads_selected_language_on_demand():
    package_root = Path(__file__).resolve().parents[1] / "nyx_ai_translator"
    app_text = (package_root / "gui" / "app.py").read_text(encoding="utf-8")
    javascript = (package_root / "gui" / "static" / "nyx.js").read_text(encoding="utf-8")
    assert '"tesseract_english_model"' in app_text
    assert "ocrRuntimeReady = ocrRuntimeInstalled;" in javascript
    assert "Missing language models require download permission." in javascript
    assert "Auto can only use declared embedded track metadata" in javascript
    assert "Runtime ready; choose the visible subtitle language" in javascript


@pytest.mark.parametrize("component", ["setup", "helper"])
def test_direct_extractor_verifies_before_any_process(tmp_path, component, monkeypatch):
    from dataclasses import replace
    from hashlib import sha256

    for name, symbol in (("setup", "WINDOWS_TESSERACT"), ("helper", "WINDOWS_7ZIP_X64")):
        data = name.encode()
        (tmp_path / name).write_bytes(b"x" * len(data) if component == name else data)
        monkeypatch.setattr(components, symbol, replace(
            getattr(components, symbol), size=len(data), digest=sha256(data).hexdigest()))
    monkeypatch.setattr(components.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected tool"))
    with pytest.raises(components.OcrComponentError, match="verification"):
        components._extract_windows_runtime(tmp_path / "setup", tmp_path / "helper", tmp_path / "stage")
    assert not (tmp_path / "stage").exists()
