import json

from nyx_ai_translator import core
from nyx_ai_translator.providers import capabilities, discovery


def test_capability_registry_normalizes_aliases_and_is_data_driven():
    cap = capabilities.provider_capabilities("ai:openrouter")
    assert cap.name == "openrouter"
    assert cap.supports_model_discovery
    assert cap.supports_prompt_context
    assert cap.recommended_concurrency == 4
    assert capabilities.provider_capabilities("free:auto").authentication == "none"
    assert len(capabilities.list_provider_capabilities()) >= 13


def test_openrouter_model_discovery_marks_free_models():
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(enabled=True, api_key="secret")
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return {"data": [
            {"id": "vendor/free", "name": "Free", "pricing": {"prompt": "0", "completion": "0"}},
            {"id": "vendor/paid", "pricing": {"prompt": "0.1", "completion": "0.2"}},
        ]}

    models = discovery.discover_models("openrouter", cfg, json_get=fake_get)
    assert [(m.id, m.free) for m in models] == [("vendor/free", True), ("vendor/paid", False)]
    assert calls[0][0].startswith("https://openrouter.ai/api/v1/models?")
    assert "sort=most-popular" in calls[0][0]
    assert calls[0][1]["headers"]["Authorization"] == "Bearer secret"


def test_gemini_and_ollama_discovery_normalize_provider_shapes():
    cfg = core.default_config()
    cfg["providers"]["gemini"].update(enabled=True, api_key="secret")

    gemini = discovery.discover_models("gemini", cfg, json_get=lambda *_a, **_k: {"models": [
        {"name": "models/gemini-test", "displayName": "Gemini Test", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]},
    ]})
    assert [m.id for m in gemini] == ["gemini-test"]
    ollama = discovery.discover_models("ollama", cfg, json_get=lambda *_a, **_k: {"models": [{"name": "qwen:small"}]})
    assert [m.id for m in ollama] == ["qwen:small"]


def test_health_distinguishes_configuration_from_live_endpoint():
    cfg = core.default_config()
    missing = discovery.provider_health("openrouter", cfg)
    assert missing["status"] == "not-ready"
    assert "API key is missing" in missing["problems"]
    cfg["providers"]["openrouter"].update(enabled=True, api_key="secret")
    healthy = discovery.provider_health("openrouter", cfg, json_get=lambda *_a, **_k: {"data": [{"id": "x"}]})
    assert healthy["status"] == "ready"
    assert healthy["model_count"] == 1


def test_provider_capability_cli_outputs_json(capsys):
    assert core.main(["--provider-capabilities"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert any(item["name"] == "openrouter" for item in report)
