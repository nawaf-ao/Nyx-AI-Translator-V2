import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderError, ProviderUsage, TranslationUnit
from nyx_ai_translator.providers import backends, free, http, protocol, routing


def unit(text="Hello"):
    return TranslationUnit(id="1", text=text, original_text=text)


def test_core_uses_extracted_provider_models_and_protocol():
    assert core.ProviderError is ProviderError
    assert core.ProviderUsage is ProviderUsage
    assert core.normalize_provider_alias is routing.normalize_provider_alias
    assert core.provider_routing_summary is routing.provider_routing_summary
    assert core.parse_json_mapping is protocol.parse_json_mapping
    assert core.translation_prompt is protocol.translation_prompt
    assert core.deep_translator_language is free.deep_translator_language


def test_provider_router_owns_alias_and_dispatch_behavior():
    cfg = {"general": {"default_provider": "free"}}
    assert routing.normalize_provider_alias(" AI:OpenRouter ") == "openrouter"
    assert routing.route_translation("free:auto", cfg, {"free": lambda: {"1": "مرحبا"}}) == {"1": "مرحبا"}


def test_openrouter_backend_owns_payload_controls_and_protocol():
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update({
        "api_key": "test", "model": "example/model", "sort": "latency",
        "provider_order": ["Example"], "allow_fallbacks": False,
        "reasoning_effort": "low",
    })
    captured = {}

    def fake_http(url, payload, **kwargs):
        captured.update({"url": url, "payload": payload, "kwargs": kwargs})
        return {
            "choices": [{"message": {"content": json.dumps([{"id": "1", "text": "مرحبا"}])}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12, "cost": 0.001},
        }

    usage = ProviderUsage()
    result = backends.translate_openai_compatible(
        [unit()], "en", "ar", "openrouter", cfg,
        json_http=fake_http, translation_prompt=protocol.translation_prompt,
        parse_json_mapping=protocol.parse_json_mapping, usage=usage,
    )
    assert result == {"1": "مرحبا"}
    assert captured["payload"]["provider"] == {
        "sort": "latency", "order": ["Example"], "allow_fallbacks": False,
    }
    assert captured["payload"]["reasoning"] == {"effort": "low"}
    assert usage.total_tokens == 12


def test_gemini_uses_current_free_model_and_header_authentication():
    cfg = core.default_config()
    cfg["providers"]["gemini"].update({"api_key": "test"})
    captured = {}

    def fake_http(url, payload, **kwargs):
        captured.update({"url": url, "payload": payload, "kwargs": kwargs})
        return {
            "candidates": [{
                "content": {"parts": [{"text": json.dumps([{"id": "1", "text": "مرحبا"}])}]},
            }],
            "usageMetadata": {
                "promptTokenCount": 9,
                "candidatesTokenCount": 3,
                "totalTokenCount": 12,
            },
        }

    usage = ProviderUsage()
    result = backends.translate_gemini(
        [unit()], "en", "ar", cfg, json_http=fake_http,
        translation_prompt=protocol.translation_prompt,
        parse_json_mapping=protocol.parse_json_mapping,
        usage=usage,
    )

    assert result == {"1": "مرحبا"}
    assert captured["url"].endswith("/models/gemini-flash-lite-latest:generateContent")
    assert "key=" not in captured["url"]
    assert captured["kwargs"]["headers"] == {"x-goog-api-key": "test"}
    assert usage.provider == "gemini"
    assert usage.model == "gemini-flash-lite-latest"
    assert usage.request_count == 1
    assert usage.prompt_tokens == 9
    assert usage.completion_tokens == 3
    assert usage.total_tokens == 12


@pytest.mark.parametrize("provider,response", [
    ("openrouter", {"choices": []}),
    ("openai", {"choices": [{"message": {"content": ""}}]}),
])
def test_openai_compatible_malformed_envelope_is_permanent_provider_error(
    provider, response,
):
    cfg = core.default_config()
    cfg["providers"][provider].update({
        "api_key": "test", "base_url": "https://example.invalid", "model": "test",
    })
    with pytest.raises(ProviderError) as caught:
        backends.translate_openai_compatible(
            [unit()], "en", "ar", provider, cfg,
            json_http=lambda *_args, **_kwargs: response,
            translation_prompt=protocol.translation_prompt,
            parse_json_mapping=protocol.parse_json_mapping,
        )
    assert caught.value.category == "malformed-response"
    assert caught.value.retryable is False


def test_gemini_malformed_envelope_is_permanent_provider_error():
    cfg = core.default_config()
    cfg["providers"]["gemini"]["api_key"] = "test"
    with pytest.raises(ProviderError) as caught:
        backends.translate_gemini(
            [unit()], "en", "ar", cfg,
            json_http=lambda *_args, **_kwargs: {"candidates": []},
            translation_prompt=protocol.translation_prompt,
            parse_json_mapping=protocol.parse_json_mapping,
        )
    assert caught.value.category == "malformed-response"


def test_libretranslate_backend_is_directly_callable():
    cfg = core.default_config()
    cfg["providers"]["libretranslate"].update({"base_url": "http://local", "api_key": ""})
    calls = []

    def fake_http(url, payload, **kwargs):
        calls.append((url, payload))
        return {"translatedText": "مرحبا"}

    usage = ProviderUsage()
    result = backends.translate_libretranslate(
        [unit()], "en", "ar", cfg, json_http=fake_http,
        normalize_language=core.normalize_language, usage=usage,
    )
    assert result == {"1": "مرحبا"}
    assert calls == [("http://local/translate", {"q": "Hello", "source": "en", "target": "ar", "format": "text"})]
    assert usage.provider == "libretranslate"
    assert usage.request_count == 1


def test_argos_can_use_container_http_bridge_without_host_package():
    cfg = core.default_config()
    cfg["providers"]["argos"]["base_url"] = "http://localhost:5001"
    calls = []

    def fake_http(url, payload, **kwargs):
        calls.append((url, payload, kwargs))
        return {"translatedText": "Ù…Ø±Ø­Ø¨Ø§"}

    usage = ProviderUsage()
    result = backends.translate_argos(
        [unit()], "en", "ar", cfg=cfg, json_http=fake_http,
        normalize_language=core.normalize_language, usage=usage,
    )

    assert result == {"1": "Ù…Ø±Ø­Ø¨Ø§"}
    assert calls == [(
        "http://localhost:5001/translate",
        {"q": "Hello", "source": "en", "target": "ar"},
        {"timeout": 180, "on_retry": usage.record_retry},
    )]
    assert usage.provider == "argos"
    assert usage.model == "en->ar"
    assert usage.request_count == 1


def test_http_and_backend_implementations_live_outside_core():
    assert http.json_http.__module__ == "nyx_ai_translator.providers.http"
    assert backends.translate_openai_compatible.__module__ == "nyx_ai_translator.providers.backends"
    assert free.translate_free.__module__ == "nyx_ai_translator.providers.free"
