import pytest

from nyx_ai_translator import core


def system(language, mode="auto"):
    cfg = core.default_config()
    cfg["general"]["character_name_style"] = mode
    return core.translation_prompt(
        [core.TranslationUnit("1", "Hello", "Hello")], "ja", language,
        target_profile=core.active_target_profile(cfg, language),
    )[0]["content"]


@pytest.mark.parametrize("language,marks", [
    ("ar", "«…»"), ("ar-SA", "«…»"), ("he", '"…"'), ("ja", "「…」"), ("ko", "“…”"),
    ("zh-Hans", "“…”"), ("zh-Hant", "「…」"), ("ur", "«…»"), ("fa", "«…»"),
])
def test_explicit_entity_rule(language, marks):
    prompt = system(language)
    assert f"Use {marks} around complete proper names" in prompt
    assert "(Alex Rivera)" in prompt and "never double-wrap" in prompt
    assert "ordinary words or places" not in prompt
    assert "titles and punctuation outside" in prompt


@pytest.mark.parametrize("language", ["en", "de", "fr", "es", "ru", "ar-Latn"])
def test_no_added_quotes(language):
    prompt = system(language)
    assert "without added quotes" in prompt and "(Alex Rivera)" in prompt
    if language == "ar-Latn":
        assert "in Latin script" in prompt and "in Arabic script" not in prompt


@pytest.mark.parametrize("mode", ["off", "quotes", "parentheses"])
def test_no_model_formatting_when_disabled(mode):
    prompt = system("ar", mode)
    assert "around complete proper names" not in prompt and "(Alex Rivera)" not in prompt
