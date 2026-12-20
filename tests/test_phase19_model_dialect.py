import copy

import pytest

from nyx_ai_translator.models import ProviderError, ProviderUsage, TranslationUnit
from nyx_ai_translator.providers.backends import translate_openai_compatible
from nyx_ai_translator.providers.protocol import parse_json_mapping, translation_prompt


def config(model="test-model"):
    return {"providers": {"custom_openai": {"base_url": "http://localhost:1234/v1", "model": model, "max_output_tokens": 200}}}


def run(cfg, transport, usage=None):
    return translate_openai_compatible(
        [TranslationUnit("1", "Hello", "Hello")], "en", "fr", "custom_openai", cfg,
        json_http=transport, translation_prompt=translation_prompt,
        parse_json_mapping=parse_json_mapping, usage=usage,
    )


def test_explicit_parameter_negotiation_is_bounded_cached_and_model_scoped():
    calls = []
    def transport(_url, payload, **_kwargs):
        calls.append(copy.deepcopy(payload))
        if "temperature" in payload:
            raise ProviderError("provider-http", "provider HTTP 400 (Unsupported parameter: 'temperature')", status=400, reason="temperature")
        if "max_tokens" in payload:
            raise ProviderError("provider-http", "provider HTTP 400 ('max_tokens' is not supported; use 'max_completion_tokens' instead)",
                                status=400, reason="max_completion_tokens")
        return {"choices": [{"message": {"content": '[{"id":"1","text":"Bonjour"}]'}}]}
    cfg = config()
    usage = ProviderUsage()
    assert run(cfg, transport, usage) == {"1": "Bonjour"}
    assert len(calls) == 3
    assert calls[-1]["max_completion_tokens"] == 200
    assert "reasoning_effort" not in calls[-1]
    assert usage.request_count == 3
    assert usage.as_dict()["network_attempt_count"] == len(calls)
    run(cfg, transport)
    assert len(calls) == 4
    cfg["providers"]["custom_openai"]["model"] = "other-model"
    run(cfg, transport)
    assert len(calls) == 7


@pytest.mark.parametrize("category,message", [
    ("auth", "provider HTTP 401 unsupported temperature"),
    ("rate-limit", "provider HTTP 429 unsupported temperature"),
    ("provider-http", "provider HTTP 400 invalid request"),
    ("provider-http", "provider HTTP 400 context too long, temperature=0.2"),
])
def test_unrelated_failures_are_not_negotiated(category, message):
    calls = []
    def transport(*_args, **_kwargs):
        calls.append(True)
        raise ProviderError(category, message)
    with pytest.raises(ProviderError):
        run(config(), transport)
    assert len(calls) == 1
