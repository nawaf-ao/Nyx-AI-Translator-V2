import json
from pathlib import Path

from nyx_ai_translator.core import parse_subtitle_text
from nyx_ai_translator.pipeline.source_language import resolve_source_language
from nyx_ai_translator.providers.routing import provider_language_decision


FIXTURES = Path(__file__).parent / "fixtures" / "phase6"


def test_seven_language_qualification_matrix_resolves_expected_sources():
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))

    assert set(manifest["fixtures"]) == {
        "english.srt", "arabic.srt", "french.srt", "german.srt",
        "japanese.srt", "spanish.srt", "mixed.srt",
    }
    for filename, expected in manifest["fixtures"].items():
        doc = parse_subtitle_text((FIXTURES / filename).read_text(encoding="utf-8"), ".srt")
        result = resolve_source_language("auto", doc.units)
        assert result.mixed is expected["mixed"], filename
        if expected["expected_source"]:
            assert result.resolved == expected["expected_source"], filename
            assert result.confidence >= 0.75, filename


def test_qualification_routes_are_locked_except_intentional_mixed_auto():
    for provider in ("free", "openrouter"):
        for source in ("en", "ar", "fr", "de", "ja", "es"):
            decision = provider_language_decision(provider, source, "ar" if source != "ar" else "en")
            assert decision.source_mode == "locked-explicit"
            assert decision.source_code == source
        mixed = provider_language_decision(provider, "auto", "ar")
        assert mixed.source_mode in {"native-auto", "model-auto"}
        assert mixed.source_code is None

