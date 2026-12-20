import json
from pathlib import Path

from nyx_ai_translator.core import parse_subtitle_text, translation_prompt
from nyx_ai_translator.models import TranslationUnit


FIXTURES = Path(__file__).parent / "fixtures" / "phase6"


def test_phase6_multilingual_srt_fixtures_are_structurally_valid():
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))

    for filename in manifest["fixtures"]:
        text = (FIXTURES / filename).read_text(encoding="utf-8")
        document = parse_subtitle_text(text, ".srt")
        assert document.format == "srt"
        assert len(document.units) == manifest["cue_count"]
        assert [unit.id for unit in document.units] == [str(index) for index in range(1, 13)]
        assert all(unit.text.strip() for unit in document.units)
        assert "\ufffd" not in text


def test_phase6_baseline_prompt_keeps_explicit_and_auto_source_modes_distinct():
    unit = TranslationUnit(id="1", text="Bonjour", original_text="Bonjour")

    explicit = translation_prompt([unit], "fr", "de")
    automatic = translation_prompt([unit], "auto", "de")

    assert "from French (fr) to German (de)" in explicit[0]["content"]
    assert "Automatically detect the source language" not in explicit[0]["content"]
    assert "Automatically detect the source language" in automatic[0]["content"]
    assert "Source language: automatically detect" in automatic[1]["content"]
    assert "Target language: German (de)" in automatic[1]["content"]


def test_phase6_baseline_global_prompt_has_no_target_specific_hardcoding():
    unit = TranslationUnit(id="1", text="The party begins", original_text="The party begins")
    system = translation_prompt([unit], "en", "es")[0]["content"]

    assert "Arabic" not in system
    assert "Demon Lord" not in system
    assert "party as" not in system
    assert "professional audiovisual subtitle translator" in system
