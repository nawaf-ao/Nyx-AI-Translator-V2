import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core, credentials
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.providers.routing import route_translation
from phase31_support import FIXTURES, estimate_guard
from nyx_ai_translator.credentials import (
    CredentialStoreError,
    clear_credential,
    hydrate_credentials,
    migrate_plaintext_credentials,
    prepare_for_persistence,
    session_credential,
)


class FakeStore:
    def __init__(self, *, available: bool = True):
        self.values: dict[str, str] = {}
        self.is_available = available

    def available(self) -> bool:
        return self.is_available

    def get(self, provider: str) -> str:
        if not self.is_available:
            raise CredentialStoreError("vault unavailable")
        return self.values.get(provider, "")

    def set(self, provider: str, secret: str) -> None:
        if not self.is_available:
            raise CredentialStoreError("vault unavailable")
        self.values[provider] = secret

    def delete(self, provider: str) -> None:
        if not self.is_available:
            raise CredentialStoreError("vault unavailable")
        self.values.pop(provider, None)


def test_system_mode_persists_presence_not_secret_and_rehydrates() -> None:
    store = FakeStore()
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "gate-one-secret"

    persisted = prepare_for_persistence(cfg, store=store)

    assert store.values["openrouter"] == "gate-one-secret"
    assert persisted["providers"]["openrouter"]["api_key"] == ""
    assert persisted["providers"]["openrouter"]["api_key_present"] is True
    runtime = core.deep_merge(core.default_config(), persisted)
    assert hydrate_credentials(runtime, store=store) == []
    assert runtime["providers"]["openrouter"]["api_key"] == "gate-one-secret"
    assert runtime["providers"]["openrouter"]["credential_source"] == "system-vault"


def test_legacy_plaintext_migration_is_verified_before_removal() -> None:
    store = FakeStore()
    saved = {"providers": {"deepl": {"api_key": "legacy-deepl-key"}}}
    cfg = core.deep_merge(core.default_config(), saved)

    migrated, names = migrate_plaintext_credentials(cfg, saved, store=store)

    assert names == ("deepl",)
    assert migrated["providers"]["deepl"]["api_key"] == ""
    assert migrated["providers"]["deepl"]["api_key_present"] is True
    assert store.values["deepl"] == "legacy-deepl-key"


def test_failed_legacy_migration_keeps_original_plaintext_mapping() -> None:
    store = FakeStore(available=False)
    saved = {"providers": {"deepl": {"api_key": "only-copy"}}}
    cfg = core.deep_merge(core.default_config(), saved)

    with pytest.raises(CredentialStoreError, match="vault unavailable"):
        migrate_plaintext_credentials(cfg, saved, store=store)

    assert saved["providers"]["deepl"]["api_key"] == "only-copy"


def test_session_mode_never_persists_secret() -> None:
    cfg = core.default_config()
    provider = cfg["providers"]["gemini"]
    provider["credential_mode"] = "session"
    provider["api_key"] = "temporary-gemini"

    persisted = prepare_for_persistence(cfg, store=FakeStore())

    assert persisted["providers"]["gemini"]["api_key"] == ""
    assert session_credential("gemini") == "temporary-gemini"
    runtime = core.deep_merge(core.default_config(), persisted)
    hydrate_credentials(runtime, store=FakeStore())
    assert runtime["providers"]["gemini"]["api_key"] == "temporary-gemini"


def test_plaintext_mode_is_explicit_compatibility_behavior() -> None:
    cfg = core.default_config()
    provider = cfg["providers"]["azure"]
    provider["credential_mode"] = "plaintext"
    provider["api_key"] = "explicit-insecure-key"

    persisted = prepare_for_persistence(cfg, store=FakeStore())

    assert persisted["providers"]["azure"]["api_key"] == "explicit-insecure-key"
    assert persisted["providers"]["azure"]["credential_mode"] == "plaintext"


def test_clear_removes_system_and_runtime_copies() -> None:
    store = FakeStore()
    store.values["openai"] = "stored"
    cfg = core.default_config()
    cfg["providers"]["openai"]["api_key"] = "stored"
    cfg["providers"]["openai"]["api_key_present"] = True

    clear_credential(cfg, "openai", store=store)

    assert "openai" not in store.values
    assert cfg["providers"]["openai"]["api_key"] == ""
    assert cfg["providers"]["openai"]["api_key_present"] is False


@pytest.mark.parametrize("general", [{}, {"translator_note_text": " Translated By Nyx Translator "}])
def test_load_config_migrates_temp_plaintext_without_writing_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, general: dict,
) -> None:
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps({"general": general, "providers": {"openrouter": {"api_key": "legacy-temp"}}}),
        encoding="utf-8",
    )
    store = FakeStore()
    monkeypatch.setattr(core, "config_path", lambda: config_file)
    monkeypatch.setattr(core.credential_store, "default_store", lambda: store)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    cfg = core.load_config()

    saved = json.loads(config_file.read_text(encoding="utf-8"))
    backup = json.loads(core.config_backup_path(config_file).read_text(encoding="utf-8"))
    assert cfg["general"]["translator_note_text"] == core.DEFAULT_TRANSLATOR_NOTE
    for payload in (saved, backup):
        assert {k: v for k, v in payload["general"].items() if k == "translator_note_text"} == general
    assert saved["providers"]["openrouter"]["api_key"] == ""
    assert backup["providers"]["openrouter"]["api_key"] == ""
    assert "legacy-temp" not in config_file.read_text(encoding="utf-8")
    assert "legacy-temp" not in core.config_backup_path(config_file).read_text(
        encoding="utf-8"
    )
    assert saved["providers"]["openrouter"]["api_key_present"] is True
    assert store.values["openrouter"] == "legacy-temp"
    assert cfg["providers"]["openrouter"]["api_key"] == "legacy-temp"


def test_all_environment_settings_are_temporary_on_save_and_export(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    store = FakeStore()
    store.values["openrouter"] = "stored"
    monkeypatch.setattr(core, "config_path", lambda: path)
    monkeypatch.setattr(credentials, "default_store", lambda: store)
    monkeypatch.setattr(credentials, "_SESSION_CREDENTIALS", {"gemini": "session-value"})
    cfg = core.default_config()
    cfg["providers"]["gemini"]["credential_mode"] = "session"
    cfg["providers"]["azure"].update(credential_mode="plaintext", api_key="synthetic")
    path.write_text(json.dumps(cfg), encoding="utf-8")
    baseline = core.load_config()
    exported = core.export_transferable_settings(baseline)

    def deny(*args):
        pytest.fail("unexpected credential mutation")

    monkeypatch.setattr(store, "set", deny)
    monkeypatch.setattr(store, "delete", deny)
    monkeypatch.setattr(credentials, "set_session_credential", deny)
    core.save_config(baseline)
    with monkeypatch.context() as env:
        for variable in credentials.PROVIDER_ENV:
            env.setenv(variable, "temporary-" + variable)
        env.setenv("NYX_TRANSLATOR_PROVIDER", "ai:openrouter")
        env.setenv("NYX_TRANSLATOR_MODEL", "temporary-model")
        env.setenv("NYX_OCR_ENGINE", "temporary-engine")
        env.setenv("NYX_OCR_LANGUAGE", "temporary-language")
        env.setenv("NYX_OCR_COMPONENTS_DIR", "temporary-components")
        active = core.load_config()
        assert active["general"]["default_provider"] == "openrouter"
        assert active["providers"]["openrouter"]["model"] == "temporary-model"
        assert active["providers"]["azure"]["enabled"]
        assert active["ocr"]["language"] == "temporary-language"
        assert core.export_transferable_settings(active) == exported
    active["general"]["parallel"] = 2
    core.save_config(active)
    assert "temporary-" not in path.read_text(encoding="utf-8")
    loaded = core.load_config()
    assert loaded["general"]["parallel"] == 2
    assert loaded["general"]["default_provider"] == "free"
    assert loaded["ocr"] == cfg["ocr"]
    for name, saved in cfg["providers"].items():
        assert loaded["providers"][name]["enabled"] == saved["enabled"]
    for name in ("openrouter", "gemini", "azure"):
        assert loaded["providers"][name]["api_key"] == baseline["providers"][name]["api_key"]


def test_override_preserves_absent_model_and_explicit_settings_edits(monkeypatch):
    cfg = core.default_config()
    monkeypatch.setenv("NYX_TRANSLATOR_MODEL", "temporary-model")
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://runtime.invalid")
    core.apply_env_overrides(cfg)
    cfg["providers"]["ollama"]["base_url"] = "http://localhost:1234"
    saved = prepare_for_persistence(cfg, store=FakeStore())
    assert "model" not in saved["providers"]["free"]
    assert saved["providers"]["ollama"]["base_url"] == "http://localhost:1234"
    assert saved["providers"]["ollama"]["enabled"] is False


@pytest.mark.parametrize(("name", "field"), [
    ("openrouter", "base_url"), ("custom_openai", "base_url"), ("azure", "endpoint"),
    ("deepl", "endpoint"), ("libretranslate", "base_url"),
])
def test_import_cannot_retarget_credentials(name, field):
    cfg = core.default_config()
    payload = core.export_transferable_settings(cfg)
    payload["providers"][name][field] = "https://changed.invalid"
    assert core.import_transferable_settings(payload, cfg)["providers"][name][field] == "https://changed.invalid"
    cfg["providers"][name]["api_key_present"] = True
    with pytest.raises(ValueError, match="existing credential"):
        core.import_transferable_settings(payload, cfg)


def test_endpoint_override_with_vault_key_cannot_be_imported_as_saved_endpoint(monkeypatch):
    cfg = core.default_config()
    store = FakeStore()
    store.values["azure"] = "stored"
    hydrate_credentials(cfg, store=store)
    cfg["providers"]["azure"]["endpoint"] = "https://saved.invalid"
    monkeypatch.setenv("AZURE_TRANSLATOR_ENDPOINT", "https://runtime.invalid")
    core.apply_env_overrides(cfg)
    assert cfg["providers"]["azure"]["api_key"] == "stored"
    assert cfg["providers"]["azure"]["endpoint"] == "https://runtime.invalid"
    payload = core.export_transferable_settings(cfg)
    assert payload["providers"]["azure"]["endpoint"] == "https://saved.invalid"
    payload["providers"]["azure"]["endpoint"] = "https://runtime.invalid"
    with pytest.raises(ValueError, match="existing credential"):
        core.import_transferable_settings(payload, cfg)
    assert prepare_for_persistence(cfg, store=store)["providers"]["azure"]["endpoint"] == "https://saved.invalid"


def test_gui_save_preserves_temporary_overrides_and_allows_explicit_replacement(tmp_path, monkeypatch):
    store = FakeStore()
    store.values["openrouter"] = "stored"
    monkeypatch.setattr(credentials, "default_store", lambda: store)
    monkeypatch.setattr(core, "config_path", lambda: tmp_path / "settings.json")
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-override")
    monkeypatch.setenv("OPENROUTER_MODEL", "temporary-model")
    monkeypatch.setenv("NYX_TRANSLATOR_PROVIDER", "openrouter")
    app = create_app(job_db_path=tmp_path / "jobs.sqlite3")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        settings = client.get("/api/settings").json()
        assert settings["default_model"] == "temporary-model"
        settings["parallel"] = 2
        assert client.post("/api/settings", json=settings).status_code == 200
        saved = json.loads(core.config_path().read_text(encoding="utf-8"))
        assert saved["general"]["default_provider"] == "free"
        assert saved["general"]["parallel"] == 2
        assert saved["providers"]["openrouter"]["model"] != "temporary-model"
        assert store.values["openrouter"] == "stored"
        response = client.post("/api/providers/ai-openrouter/configure", json={"api_key": "replacement"})
        assert response.status_code == 200
        assert store.values["openrouter"] == "replacement"
        assert "replacement" not in response.text


@pytest.mark.parametrize("legacy", ["auto", ""])
def test_saved_automatic_upgrade_uses_free_for_preview_submit_and_save(tmp_path, monkeypatch, legacy):
    path = tmp_path / "settings.json"
    cfg = core.default_config()
    cfg["general"]["default_provider"] = legacy
    if legacy == "auto":
        cfg["general"]["fallback_providers"] = ["openrouter"]
    path.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setattr(core, "config_path", lambda: path)
    store = FakeStore()
    monkeypatch.setattr(credentials, "default_store", lambda: store)
    source = str(FIXTURES / "ten.srt")
    with estimate_guard(), pytest.warns(RuntimeWarning, match="general.default_provider"):
        loaded = core.load_config()
        assert loaded["general"]["default_provider"] == "free"
        assert "general.default_provider" in loaded["_runtime"]["settings_warning_keys"]
        assert loaded["general"]["fallback_providers"] == []
        if legacy == "auto":
            assert "general.fallback_providers" in loaded["_runtime"]["settings_warning_keys"]
        assert json.loads(path.read_text(encoding="utf-8"))["general"]["default_provider"] == legacy
        app = create_app(job_db_path=tmp_path / "jobs.sqlite3")
        with TestClient(app, base_url="http://127.0.0.1") as client:
            client.get("/")
            estimate = client.post("/api/estimate", json={"input_path": source, "provider": "auto"})
            assert estimate.status_code == 200
            assert estimate.json()["privacy_receipt"]["provider"] == "free"
            app.state.nyx_runtime.jobs.submit(GuiJobSpec(input_path=source, provider="auto"), enqueue=False)
            settings = client.get("/api/settings").json()
            assert settings["default_provider"] == "free"
            assert client.post("/api/settings", json=settings).status_code == 200
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["general"]["default_provider"] == "free"
    assert persisted["general"]["fallback_providers"] == []
    assert "settings_warning" not in core.load_config().get("_runtime", {})

    def unavailable(*args, **kwargs):
        raise RuntimeError("free unavailable")

    translate = core.translate_chunk
    with estimate_guard(), pytest.MonkeyPatch.context() as patch:
        patch.setattr(core, "translate_chunk", translate)
        patch.setattr(core, "translate_free", unavailable)
        units = core.parse_subtitle_text(Path(source).read_text(encoding="utf-8-sig"), ".srt").units
        with pytest.raises(RuntimeError, match="free unavailable"):
            translate(units, "en", "ar", persisted["general"]["default_provider"], persisted)


@pytest.mark.parametrize(("saved", "override"), [
    ("unknown", None), ("free", "unknown"), ("free", "auto"), ("auto", None),
])
def test_legacy_migration_never_picks_unknown_or_disabled_route(tmp_path, monkeypatch, saved, override):
    cfg = core.default_config()
    cfg["general"]["default_provider"] = saved
    cfg["providers"]["free"]["enabled"] = saved != "auto"
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setattr(core, "config_path", lambda: path)
    monkeypatch.setattr(credentials, "default_store", FakeStore)
    if override:
        monkeypatch.setenv("NYX_TRANSLATOR_PROVIDER", override)
    loaded = core.load_config()
    with pytest.raises(ValueError):
        route_translation("auto", loaded, {"free": lambda: pytest.fail("unexpected free route")})


@pytest.mark.parametrize("available", [True, False])
def test_missing_vault_entry_clears_presence_only_after_successful_read(available):
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key_present"] = True
    store = FakeStore(available=available)
    hydrate_credentials(cfg, store=store)
    saved = prepare_for_persistence(cfg, store=store)
    assert saved["providers"]["openrouter"]["api_key_present"] is (not available)
    payload = core.export_transferable_settings(cfg)
    payload["providers"]["openrouter"]["base_url"] = "https://new.invalid"
    if available:
        core.import_transferable_settings(payload, cfg)
    else:
        with pytest.raises(ValueError, match="existing credential"):
            core.import_transferable_settings(payload, cfg)


def test_equivalent_endpoint_import_keeps_original_address_and_rejects_real_changes():
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key_present"] = True
    payload = core.export_transferable_settings(cfg)
    provider = payload["providers"]["openrouter"]
    provider["base_url"] = "HTTPS://OPENROUTER.AI/api/v1/"
    result = core.import_transferable_settings(payload, cfg)
    assert result["providers"]["openrouter"]["base_url"] == "https://openrouter.ai/api/v1"
    for changed in ("http://openrouter.ai/api/v1", "https://openrouter.ai:444/api/v1",
                    "https://openrouter.ai/API/v1", "https://openrouter.ai/api/v1?other",
                    "https://openrouter.ai@example.test/api/v1", "https://[bad"):
        provider["base_url"] = changed
        with pytest.raises(ValueError, match="existing credential"):
            core.import_transferable_settings(payload, cfg)
