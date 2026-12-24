from __future__ import annotations

import copy
import time
from pathlib import Path

from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.gui.providers import PROVIDER_ROUTES, public_routes
from nyx_ai_translator.providers.discovery import ProviderModel


UNTESTED = {"ai-google-cloud", "ai-deepl"}


class ConfigStore:
    def __init__(self) -> None:
        self.value = core.default_config()
        self.value["providers"]["openrouter"].update(
            api_key="gate4-secret", model="openai/gpt-4o-mini", enabled=True,
        )

    def load(self) -> dict:
        return copy.deepcopy(self.value)

    def save(self, value: dict) -> None:
        self.value = copy.deepcopy(value)


def gate4_client(monkeypatch) -> tuple[TestClient, ConfigStore]:
    store = ConfigStore()
    app = create_app(
        session_token="gate4-session",
        config_loader=store.load,
        config_saver=store.save,
    )
    client = TestClient(app, base_url="http://127.0.0.1")
    client.get("/")
    return client, store


def test_registry_has_unique_routes_and_exact_honest_certification_set():
    assert len(PROVIDER_ROUTES) == 17
    assert len({route.slug for route in PROVIDER_ROUTES}) == len(PROVIDER_ROUTES)
    assert len({route.value for route in PROVIDER_ROUTES}) == len(PROVIDER_ROUTES)
    assert {route.slug for route in PROVIDER_ROUTES if route.certification == "not-tested"} == UNTESTED
    ollama = next(route for route in PROVIDER_ROUTES if route.slug == "local-ollama")
    assert ollama.certification == "partial"
    assert {r.slug for r in PROVIDER_ROUTES if r.certification == "partial"} == {
        "free-mymemory", "ai-custom-openai", "local-custom-openai", "local-ollama",
    }
    assert {r.slug for r in PROVIDER_ROUTES if r.certification == "blocked"} == {"ai-azure"}
    assert "quality" in ollama.certification_note.casefold()
    assert {route.category for route in PROVIDER_ROUTES} == {
        "Agent subscription", "Free online", "AI / premium", "Local / offline",
    }


def test_bootstrap_and_shell_expose_warning_without_any_secret(monkeypatch):
    client, _store = gate4_client(monkeypatch)
    shell = client.get("/").text
    payload = client.get("/api/bootstrap")
    assert "Provider Center" in shell
    assert "Not tested by SubNyx" in shell
    assert 'type="file"' not in shell
    assert "gate4-secret" not in payload.text
    routes = payload.json()["provider_routes"]
    assert routes[0]["readiness"] == "automatic routing"
    assert {item["slug"] for item in routes if item["certification"] == "not-tested"} == UNTESTED
    script = (Path(__file__).parents[1] / "nyx_ai_translator" / "gui" / "static" / "nyx.js").read_text(encoding="utf-8")
    assert 'return route.has_api_key ? "Stored — enter only to replace" : "No key stored"' in script
    assert "Configure this route before model discovery." in script
    assert 'error.status === 404 && error.code === "job-not-found"' in script
    assert 'error.message === "job not found"' not in script
    assert '$("#errorSummary").hidden = true' in script
    assert '$("#modelSearch").value = ""' in script


def test_provider_routes_endpoint_requires_session(monkeypatch):
    store = ConfigStore()
    app = create_app(config_loader=store.load, config_saver=store.save)
    client = TestClient(app, base_url="http://127.0.0.1")
    assert client.get("/api/providers").status_code == 403
    client.get("/")
    assert client.get("/api/providers").status_code == 200


def test_write_only_configuration_never_returns_or_overwrites_blank_secret(monkeypatch):
    client, store = gate4_client(monkeypatch)
    response = client.post("/api/providers/ai-openai/configure", json={
        "api_key": "new-openai-secret",
        # Session storage makes this write-only contract portable to headless
        # Linux CI, where an operating-system keyring may intentionally be absent.
        "credential_mode": "session",
        "base_url": "https://api.openai.example/v1",
        "model": "example-model",
        "enabled": True,
    })
    assert response.status_code == 200
    assert store.value["providers"]["openai"]["api_key"] == "new-openai-secret"
    assert "new-openai-secret" not in response.text
    assert response.json()["route"]["certification"] == "tested"
    blank = client.post("/api/providers/ai-openai/configure", json={"api_key": ""})
    assert blank.status_code == 200
    assert store.value["providers"]["openai"]["api_key"] == "new-openai-secret"
    cleared = client.post("/api/providers/ai-openai/configure", json={"clear_api_key": True})
    assert cleared.status_code == 200
    assert store.value["providers"]["openai"]["api_key"] == ""


def test_configuration_rejects_unknown_fields_and_unsafe_url(monkeypatch):
    client, _store = gate4_client(monkeypatch)
    assert client.post(
        "/api/providers/ai-openai/configure", json={"secret_dump": True},
    ).status_code == 400
    response = client.post(
        "/api/providers/ai-openai/configure", json={"base_url": "file:///private"},
    )
    assert response.status_code == 400
    assert "http:// or https://" in response.json()["error"]


def test_health_is_redacted_and_certification_is_independent(monkeypatch):
    client, _store = gate4_client(monkeypatch)

    def fake_health(provider, cfg, *, json_get):
        assert provider == "openrouter"
        return {
            "provider": provider,
            "status": "unhealthy",
            "problems": [f"upstream rejected {cfg['providers'][provider]['api_key']}"],
            "models": [{"id": "must-not-leak-from-health"}],
        }

    monkeypatch.setattr("nyx_ai_translator.gui.app.provider_discovery.provider_health", fake_health)
    response = client.get("/api/providers/ai-openrouter/health")
    assert response.status_code == 200
    assert response.json()["certification"] == "tested"
    assert response.json()["problems"] == ["upstream rejected [REDACTED]"]
    assert "models" not in response.json()
    assert "gate4-secret" not in response.text


def test_models_are_searchable_paginated_and_selectable(monkeypatch):
    client, store = gate4_client(monkeypatch)
    models = [ProviderModel(f"model-{index:02d}", f"Model {index:02d}", "openrouter") for index in range(25)]
    monkeypatch.setattr(
        "nyx_ai_translator.gui.app.provider_discovery.discover_models",
        lambda provider, cfg, *, json_get, sort: models,
    )
    page = client.get("/api/providers/ai-openrouter/models?page=2&page_size=10").json()
    assert page["total"] == 25 and page["pages"] == 3 and page["page"] == 2
    assert [item["id"] for item in page["items"]] == [f"model-{index:02d}" for index in range(10, 20)]
    search = client.get("/api/providers/ai-openrouter/models?q=model-24").json()
    assert search["total"] == 1 and search["items"][0]["id"] == "model-24"
    selected = client.post("/api/providers/ai-openrouter/model", json={"model": "model-24"})
    assert selected.status_code == 200
    assert store.value["providers"]["openrouter"]["model"] == "model-24"
    assert "gate4-secret" not in selected.text


def test_non_model_provider_rejects_model_selection(monkeypatch):
    client, _store = gate4_client(monkeypatch)
    response = client.post("/api/providers/ai-deepl/model", json={"model": "not-applicable"})
    assert response.status_code == 400
    assert "does not use selectable models" in response.json()["error"]


def test_unready_provider_is_blocked_before_translation(tmp_path):
    subtitle = tmp_path / "small.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    called = []
    service = GuiJobService(core.default_config, lambda *args, **kwargs: called.append(True))
    try:
        try:
            service.submit(GuiJobSpec(input_path=str(subtitle), provider="openai"))
        except ValueError as exc:
            assert "not ready" in str(exc) and "needs API key" in str(exc)
        else:
            raise AssertionError("unconfigured OpenAI route was queued")
        assert called == []
    finally:
        service.shutdown()


def test_ready_but_uncertified_route_keeps_warning_event(tmp_path):
    subtitle = tmp_path / "small.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    cfg = core.default_config()
    cfg["providers"]["google_cloud"].update(api_key="test-key", enabled=True)

    def translator(path, *args, **kwargs):
        time.sleep(0.02)
        output = path.with_name("small.ar.srt")
        output.write_text("1\n00:00:01,000 --> 00:00:02,000\nمرحبا\n", encoding="utf-8")
        return output

    service = GuiJobService(lambda: cfg, translator)
    try:
        job = service.submit(GuiJobSpec(input_path=str(subtitle), provider="google_cloud"))
        deadline = time.time() + 2
        while time.time() < deadline and service.get(job.id).state.value not in {"completed", "failed"}:
            time.sleep(0.01)
        public = service.get(job.id).public()
        assert any("Not tested by SubNyx" in event["message"] for event in public["events"])
    finally:
        service.shutdown()


def test_public_routes_never_include_secret_values():
    cfg = core.default_config()
    cfg["providers"]["openai"]["api_key"] = "do-not-serialize"
    serialized = repr(public_routes(cfg))
    assert "do-not-serialize" not in serialized
    route = next(item for item in public_routes(cfg) if item["slug"] == "ai-openai")
    assert route["has_api_key"] is True
    assert route["certification"] == "tested"
