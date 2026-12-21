"""Interface language is local to the browser, independent of subtitle targets."""

import json
from pathlib import Path
import re

from bs4 import BeautifulSoup
import pytest


STATIC = Path(__file__).parents[1] / "nyx_ai_translator" / "gui" / "static"
LANGUAGES = ("en", "ar", "fa", "id", "fr", "vi", "pt-BR", "da", "es", "it")


def unique_object(items):
    result = dict(items)
    assert len(result) == len(items), "Duplicate locale key"
    return result


def catalog(language):
    raw = (STATIC / "locales" / f"{language}.json").read_text("utf-8")
    return json.loads(raw, object_pairs_hook=unique_object)


@pytest.mark.parametrize("language", LANGUAGES)
def test_ui_catalog_contract(language):
    data = catalog(language)
    assert data["schema_version"] == 1
    assert data["language"] == language
    assert data["direction"] == ("rtl" if language in ("ar", "fa") else "ltr")
    strings = data["strings"]
    source = catalog("en")["strings"]
    assert strings.keys() == source.keys()
    assert strings["SubNyx"] == "SubNyx"
    assert strings["AI Subtitle Translator"] == "AI Subtitle Translator"
    for key in ("SubNyx — AI Subtitle Translator home", "SubNyx — AI Subtitle Translator official logo"):
        assert "SubNyx — AI Subtitle Translator" in strings[key]
    for key, original in source.items():
        value = strings[key]
        assert isinstance(value, str) and value.strip(), key
        # Preserve repeated placeholders, intentional spaces around appended values and line breaks.
        assert sorted(re.findall(r"\{\w+\}", value)) == sorted(re.findall(r"\{\w+\}", original)), key
        assert value.count("\n") == original.count("\n"), key
        assert value.startswith(" ") == original.startswith(" "), key
        assert value.endswith(" ") == original.endswith(" "), key
        assert "\ufffd" not in value, key


def test_literal_translation_keys_are_in_the_source_catalog():
    source = catalog("en")["strings"]
    for module in ("nyx.js", "playback-review.js"):
        script = (STATIC / module).read_text("utf-8")
        literals = re.findall(r'(?<!\w)(?:t|tr|msg)\(("(?:[^"\\]|\\.)*")', script)
        assert literals
        assert not {json.loads(value) for value in literals}.difference(source), module


def test_language_choices_have_an_english_fallback():
    # Runtime options are populated from a single JS registry. The HTML remains usable before JS loads.
    soup = BeautifulSoup((STATIC / "index.html").read_text("utf-8"), "html.parser")
    for selector in ("#uiLanguage", "#uiLanguageToggle"):
        control = soup.select_one(selector)
        assert control.name == "select"
        first = control.find("option")
        assert first["value"] == "en" and first.get_text(strip=True) == "English"
        assert first.get("lang") == "en" and first.get("translate") == "no"

