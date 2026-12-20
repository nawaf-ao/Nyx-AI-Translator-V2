from __future__ import annotations

import json
import math
import re
from pathlib import Path

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from nyx_ai_translator.gui.app import create_app


ROOT = Path(__file__).parents[1]
STATIC = ROOT / "nyx_ai_translator" / "gui" / "static"


def _locale(language: str) -> dict:
    return json.loads(
        (STATIC / "locales" / f"{language}.json").read_text(encoding="utf-8")
    )


def _relative_luminance(hex_color: str) -> float:
    channels = [
        int(hex_color[index : index + 2], 16) / 255
        for index in (1, 3, 5)
    ]
    linear = [
        value / 12.92
        if value <= 0.04045
        else math.pow((value + 0.055) / 1.055, 2.4)
        for value in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(first: str, second: str) -> float:
    bright, dark = sorted(
        (_relative_luminance(first), _relative_luminance(second)),
        reverse=True,
    )
    return (bright + 0.05) / (dark + 0.05)


def test_english_and_arabic_resources_are_versioned_complete_and_parallel() -> None:
    english = _locale("en")
    arabic = _locale("ar")

    assert english["schema_version"] == arabic["schema_version"] == 1
    assert english["language"] == "en" and english["direction"] == "ltr"
    assert arabic["language"] == "ar" and arabic["direction"] == "rtl"
    assert set(english["strings"]) == set(arabic["strings"])
    assert len(english["strings"]) >= 150
    assert all(value.strip() for value in english["strings"].values())
    assert all(value.strip() for value in arabic["strings"].values())
    arabic_values = "\n".join(arabic["strings"].values())
    assert len(re.findall(r"[\u0600-\u06ff]", arabic_values)) >= 500


def test_static_gui_has_labels_names_landmarks_and_valid_references() -> None:
    soup = BeautifulSoup(
        (STATIC / "index.html").read_text(encoding="utf-8"),
        "html.parser",
    )
    assert soup.html["lang"] == "en"
    assert soup.html["dir"] == "ltr"
    assert soup.find("meta", attrs={"name": "viewport"})
    assert soup.find("a", class_="skip-link")["href"] == "#mainContent"
    assert soup.find("main", id="mainContent")["tabindex"] == "-1"
    assert soup.find(id="errorSummary")["role"] == "alert"
    assert soup.find(id="toast")["aria-live"] == "polite"
    assert soup.find("select", id="uiLanguage")
    english_option = soup.find("select", id="uiLanguage").find(
        "option", attrs={"value": "en"}
    )
    assert english_option.has_attr("selected")

    ids = [element["id"] for element in soup.select("[id]")]
    assert len(ids) == len(set(ids))
    for image in soup.find_all("img"):
        assert image.get("alt", "").strip()
    for button in soup.find_all("button"):
        assert button.get_text(" ", strip=True) or button.get("aria-label", "").strip()
    for control in soup.select("input:not([type=hidden]), select, textarea"):
        external_label = (
            soup.find("label", attrs={"for": control.get("id")})
            if control.get("id")
            else None
        )
        assert (
            control.find_parent("label")
            or external_label
            or control.get("aria-label")
        )
    for element in soup.select("[aria-describedby]"):
        for target in element["aria-describedby"].split():
            assert soup.find(id=target), (element.get("id"), target)
    for dialog in soup.find_all("dialog"):
        labelled_by = dialog.get("aria-labelledby")
        assert labelled_by and soup.find(id=labelled_by)


def test_keyboard_focus_rtl_reduced_motion_and_zoom_foundations_are_explicit() -> None:
    script = (STATIC / "nyx.js").read_text(encoding="utf-8")
    css = (STATIC / "nyx.css").read_text(encoding="utf-8")

    assert "installRovingKeyboard" in script
    assert all(key in script for key in ("ArrowLeft", "ArrowRight", "Home", "End"))
    assert 'document.querySelectorAll("[data-section]")' in script
    assert '["Enter", " "].includes(event.key)' in script
    assert 'heading.focus({preventScroll:true})' in script
    assert 'summary.focus({preventScroll:false})' in script
    assert "button:focus-visible" in css and "outline: 3px solid" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert 'html[dir="rtl"] .app-shell' in css
    assert 'html[dir="rtl"] .sidebar' in css
    assert "@media (max-width: 700px)" in css
    assert "min-width: 320px" in css


def test_core_palette_meets_text_contrast_floor() -> None:
    # Primary and muted text are the two broadest text colors in the interface.
    assert _contrast("#f6f8ff", "#030617") >= 7
    assert _contrast("#9ba7cf", "#0d1430") >= 4.5
    # Focus cyan against the darkest controls remains highly visible.
    assert _contrast("#31c8ff", "#070d26") >= 4.5


def test_locale_switch_is_ui_only_and_never_mutates_translation_languages() -> None:
    script = (STATIC / "nyx.js").read_text(encoding="utf-8")
    start = script.index("async function setUiLanguage")
    end = script.index("async function initializeLocalization")
    switch_body = script[start:end]

    assert "document.documentElement.lang" not in switch_body
    assert "sourceLanguage" not in switch_body
    assert "targetLanguage" not in switch_body
    assert "ocrLanguage" not in switch_body
    assert 'localStorage.setItem("nyx.uiLanguage"' in switch_body
    assert "document.documentElement.lang = uiLocale.language" in script
    assert "document.documentElement.dir = uiLocale.direction" in script


def test_english_is_default_and_language_switch_refreshes_dynamic_content() -> None:
    script = (STATIC / "nyx.js").read_text(encoding="utf-8")

    assert 'const DEFAULT_UI_LANGUAGE = "en";' in script
    assert (
        'localStorage.getItem("nyx.uiLanguage") || DEFAULT_UI_LANGUAGE'
        in script
    )
    assert "function refreshLocalizedDynamicContent()" in script
    assert "renderProviders(providerRoutes)" in script
    assert "updateProviderHint()" in script
    assert "refreshLocalizedDynamicContent();" in script


def test_gui_serves_both_locale_resources_without_session_or_secrets(
    tmp_path: Path,
) -> None:
    app = create_app(
        session_token="gate6",
        job_db_path=tmp_path / "jobs.sqlite3",
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        english = client.get("/static/locales/en.json")
        arabic = client.get("/static/locales/ar.json")

    assert english.status_code == arabic.status_code == 200
    assert english.headers["content-type"].startswith("application/json")
    assert arabic.json()["direction"] == "rtl"
    serialized = english.text + arabic.text
    assert "api_key" not in serialized
    # The public setup labels name credential storage and the Windows vault.
    for label in ("Credential storage", "System mode uses Windows Credential Manager, macOS Keychain, or Linux Secret Service. "
                  "Plaintext mode is explicit and less secure."):
        serialized = serialized.replace(label, "")
    assert "credential" not in serialized.casefold()
