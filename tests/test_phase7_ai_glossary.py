import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderUsage, TranslationUnit
from nyx_ai_translator.providers.glossary_analysis import analyze_glossary_with_provider


def test_ai_glossary_uses_llm_provider_and_records_proposed_usage():
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="secret", model="model-a")
    captured = {}
    def fake_http(url, payload, **kwargs):
        captured.update(url=url, payload=payload, kwargs=kwargs)
        return {"choices": [{"message": {"content": json.dumps([{"source_term": "Maya", "suggested_target": "مايا", "kind": "character", "reason": "name"}])}}], "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30, "cost": 0.001}}
    usage = ProviderUsage()
    result = analyze_glossary_with_provider([TranslationUnit("1", "Maya arrived", "")], "ar", "openrouter", cfg, json_http=fake_http, usage=usage)
    assert result[0]["status"] == "proposed"
    assert result[0]["source_term"] == "Maya"
    assert usage.total_tokens == 30 and usage.cost == 0.001
    assert captured["url"].endswith("/chat/completions")


def test_ai_glossary_accepts_json_wrapped_in_markdown_fence():
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="secret", model="model-a")

    def fake_http(_url, _payload, **_kwargs):
        return {
            "choices": [{"message": {"content": "Here are the candidates:\n```json\n[{\"source_term\": \"Maya\", \"suggested_target\": \"Maya\"}]\n```"}}],
            "usage": {"total_tokens": 12},
        }

    result = analyze_glossary_with_provider(
        [TranslationUnit("1", "Maya arrived", "")],
        "ar",
        "openrouter",
        cfg,
        json_http=fake_http,
    )
    assert result == [{
        "source_term": "Maya",
        "suggested_target": "Maya",
        "kind": "term",
        "reason": "",
        "status": "proposed",
    }]


def test_ai_glossary_refuses_non_llm_provider_instead_of_silent_noop():
    with pytest.raises(RuntimeError, match="requires an LLM provider"):
        analyze_glossary_with_provider([], "ar", "free", core.default_config(), json_http=lambda *_a, **_k: {})
