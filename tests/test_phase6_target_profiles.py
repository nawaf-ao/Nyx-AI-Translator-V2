
import pytest

from nyx_ai_translator import core as nyx
from nyx_ai_translator.pipeline.profiles import (
    ARABIC_MEDIA_PROFILE,
    UNIVERSAL_PROFILE,
    profile_generation_enforced,
    resolve_target_profile,
    with_arabic_gender_mode,
)


def unit(text="Hello"):
    return nyx.TranslationUnit(id="1", text=text, original_text=text)


def test_auto_profile_selects_arabic_only_for_arabic_target():
    assert resolve_target_profile("auto", "ar") is ARABIC_MEDIA_PROFILE
    assert resolve_target_profile("auto", "Arabic") is ARABIC_MEDIA_PROFILE
    # Phase 24 Gate 9: Spanish (and de/fr/ru/he) get a short language profile; others stay universal.
    assert resolve_target_profile("auto", "es").name == "spanish-media"
    assert resolve_target_profile("auto", "ja").name == UNIVERSAL_PROFILE.name


def test_arabic_profile_rejects_non_arabic_target():
    with pytest.raises(ValueError, match="not compatible"):
        resolve_target_profile("arabic-media", "de")


def test_arabic_prompt_has_arabic_media_rules_without_genre_hardcoding():
    messages = nyx.translation_prompt([unit("I warned Maya")], "en", "ar")
    system = messages[0]["content"]
    request = messages[1]["content"]

    assert "Target-language profile: arabic-media" in system
    assert "Modern Standard Arabic" in system
    assert "surrounding cues" in system
    assert "otherwise use masculine agreement" not in system
    assert "without inheriting feminine agreement" not in system
    assert "current cue" not in system
    assert "Arabic agreement contract for every supplied ID" not in request
    assert "do not explain, censor, add or omit meaning" in system
    assert "Demon Lord" not in system
    assert "Air Slash" not in system


def test_strict_arabic_gender_mode_is_explicit_and_high_guidance():
    profile = with_arabic_gender_mode(resolve_target_profile("auto", "ar"), "strict")
    messages = nyx.translation_prompt(
        [unit("I warned Maya")], "en", "ar", target_profile=profile,
    )
    system = messages[0]["content"]
    request = messages[1]["content"]

    assert "current cue" in system
    assert "masculine agreement" in system
    assert "singular, dual, or plural" in system
    assert "Arabic agreement contract for every supplied ID" in request
    assert "unknown_gender: masculine" in request


def test_strict_arabic_gender_contract_is_not_applied_to_non_english_source():
    profile = with_arabic_gender_mode(resolve_target_profile("auto", "ar"), "strict")
    messages = nyx.translation_prompt(
        [unit("Tu le mérites")], "fr", "ar", target_profile=profile,
    )

    assert "Arabic agreement contract" not in messages[1]["content"]
    assert "unknown_gender: masculine" not in messages[1]["content"]
    assert "gender-ambiguous" not in messages[0]["content"]
    assert "prior Arabic feminine form" not in messages[0]["content"]


def test_non_arabic_prompt_uses_only_universal_rules():
    system = nyx.translation_prompt([unit()], "en", "fr")[0]["content"]

    assert "professional audiovisual subtitle translator" in system
    assert "Target-language profile: arabic-media" not in system
    assert "Modern Standard Arabic" not in system


def test_non_arabic_prompt_does_not_include_arabic_agreement_contract():
    request = nyx.translation_prompt([unit("You deserve this")], "en", "fr")[1]["content"]

    assert "Arabic agreement contract" not in request
    assert "unknown_gender: masculine" not in request


def test_profile_enforcement_truthfully_distinguishes_llm_and_direct_mt():
    assert profile_generation_enforced("openrouter")
    assert profile_generation_enforced("local:ollama")
    assert not profile_generation_enforced("free")
    assert not profile_generation_enforced("deepl")


@pytest.mark.parametrize(
    ("provider", "enforced"),
    [("free", False), ("openrouter", True)],
)
def test_pipeline_trace_records_selected_profile_and_enforcement(tmp_path, monkeypatch, provider, enforced):
    source = tmp_path / f"{provider}.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello Maya.\n", encoding="utf-8")
    monkeypatch.setattr(
        nyx,
        "translate_units",
        lambda units, *args, **kwargs: {item.id: "مرحبًا يا مايا." for item in units},
    )
    trace = {}

    nyx.translate_subtitle_file(
        source, "en", "ar", provider, nyx.default_config(), overwrite=True, trace=trace,
    )

    assert trace["target_profile"]["name"] == "arabic-media"
    assert trace["target_profile"]["generation_enforced"] is enforced
    assert trace["target_profile"]["qa_profile"] == "arabic-media"


def test_default_config_uses_automatic_target_profile_selection():
    assert nyx.default_config()["general"]["target_profile"] == "auto"
    assert nyx.default_config()["general"]["arabic_gender_mode"] == "off"


def test_english_target_review_does_not_flag_expected_english_as_leftover(tmp_path):
    source = "1\n00:00:01,000 --> 00:00:02,000\nمرحبًا يا مايا.\n"
    document = nyx.parse_subtitle_text(source, ".srt")
    output = nyx.rebuild_subtitle(document, {"1": "Hello, Maya."})
    validation = nyx.validate_output(document, output, "en")
    review = tmp_path / "review.csv"

    nyx.write_review_csv(
        review, document, {"1": "Hello, Maya."}, validation, "openrouter",
        target_language="en",
    )

    assert "likely untranslated English leftover" not in review.read_text(encoding="utf-8")
    assert ",ok,,openrouter" in review.read_text(encoding="utf-8")
