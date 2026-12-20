import pytest

from nyx_ai_translator import core
from nyx_ai_translator.languages import prompt_language
from nyx_ai_translator.pipeline import checkpoint


@pytest.mark.parametrize("source,target,expected", [
    ("en", "ar", "Arabic (ar)"), ("ja", "ar", "Arabic (ar)"), ("ko", "ar", "Arabic (ar)"),
    ("zh", "ar", "Arabic (ar)"), ("ar", "en", "English (en)"), ("ja", "fr", "French (fr)"),
    ("ar", "de", "German (de)"), ("en", "es", "Spanish (es)"), ("ja", "ru", "Russian (ru)"),
    ("en", "he", "Hebrew (he)"), ("en", "ja", "Japanese (ja)"), ("en", "pt_BR", "Brazilian Portuguese (pt-BR)"),
    ("auto", "ar", "Arabic (ar)"), ("eng", "zh-Hans", "Simplified Chinese (zh-Hans)"),
    ("fr", "fr-CA", "French (fr-CA)"), ("en", "xyz", "xyz"), ("und", "fa", "Persian (fa)"),
])
def test_prompt_labels(source, target, expected):
    cfg = core.default_config()
    unit = core.TranslationUnit("1", "Hello", "Hello")
    system, user = core.translation_prompt([unit], source, target, target_profile=core.active_target_profile(cfg, target))
    assert expected in system["content"] and f"Target language: {expected}\n" in user["content"]
    assert "English you" not in system["content"]
    assert ("Modern Standard Arabic" in system["content"]) == (target == "ar")
    if source in {"auto", "und"}:
        assert "Source language: automatically detect" in user["content"]
    else:
        assert f"from {prompt_language(source)} to {expected}" in system["content"]


def test_old_prompt_checkpoint_is_incompatible_only_for_model_paths(monkeypatch):
    cfg = core.default_config()
    cfg["general"].update(review_provider="", fallback_providers=[])

    def fingerprint(provider):
        return checkpoint.translation_contract_fingerprint(cfg, provider, "en", "ar")

    model, direct = fingerprint("openrouter"), fingerprint("deepl")
    monkeypatch.setattr(checkpoint, "LLM_TRANSLATION_PROMPT_REVISION", "name-spans-3")
    assert fingerprint("openrouter") != model
    assert fingerprint("deepl") == direct
