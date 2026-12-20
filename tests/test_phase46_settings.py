"""Typed provider permissions and optional OCR settings at profile boundaries."""

import copy
import json
import math
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec, OcrJobOptions
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.ocr import pipeline
from nyx_ai_translator.ocr.config import OcrSettings
from phase31_support import FIXTURES, estimate_guard, record_provider_requests


BAD_SWITCHES = ["false", "true", 0, 1, None, [], {"private-value": 1}]
OCR_FIELDS = ("components_dir", "confidence_threshold", "cue_timeout_seconds", "max_workers")


@pytest.fixture
def vault(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    store = Mock()
    keys = {}
    store.get.side_effect = lambda name: keys.get(name, "")
    store.set.side_effect = keys.__setitem__
    monkeypatch.setattr(core.credential_store, "default_store", lambda: store)
    return store


def write_profile(settings):
    core.config_path().write_text(json.dumps(settings), encoding="utf-8")


@pytest.mark.parametrize("bad", BAD_SWITCHES)
def test_transfer_only_boolean_permissions_for_every_provider(vault, bad):
    current = core.default_config()
    current["providers"]["openai"]["api_key"] = "synthetic-credential"
    before = copy.deepcopy(current)
    payload = core.export_transferable_settings(current)
    payload["general"]["default_quality"] = "fast"
    for name in (*current["providers"], "google_free", "mymemory"):
        candidate = copy.deepcopy(payload)
        candidate["providers"].setdefault(name, {})["enabled"] = bad
        original = copy.deepcopy(candidate)
        with pytest.raises(ValueError, match=f"providers.{name}.enabled") as error:
            core.import_transferable_settings(candidate, current)
        assert "private-value" not in str(error.value)
        assert current == before and candidate == original
    assert not vault.mock_calls


def test_gui_rejected_import_is_atomic_including_credentials_and_backup(tmp_path, vault):
    current = core.default_config()
    current["providers"]["openai"]["api_key"] = "synthetic-credential"
    core.save_config(current)
    core.save_config(core.load_config())
    files = (core.config_path(), core.config_backup_path())
    before = [path.read_bytes() for path in files]
    payload = core.export_transferable_settings(core.load_config())
    payload["general"]["default_target_language"] = "fr"
    payload["providers"]["custom_openai"]["enabled"] = True
    transfer = tmp_path / "transfer.json"
    vault.reset_mock()
    with estimate_guard(), TestClient(create_app(), base_url="http://127.0.0.1") as client:
        client.get("/")
        for field in ("providers.openai.enabled", *("ocr." + key for key in OCR_FIELDS)):
            candidate = copy.deepcopy(payload)
            target = candidate
            for part in field.split(".")[:-1]:
                target = target[part]
            target[field.split(".")[-1]] = {"private-value": "false"}
            transfer.write_text(json.dumps(candidate), encoding="utf-8")
            result = client.post("/api/settings/import", json={"path": str(transfer), "confirmed": True})
            assert result.status_code == 400 and field in result.json()["error"]
            assert "private-value" not in result.text and "synthetic-credential" not in result.text
            assert [path.read_bytes() for path in files] == before
    assert core.load_config()["providers"]["openai"]["api_key"] == "synthetic-credential"
    vault.set.assert_not_called()
    vault.delete.assert_not_called()


@pytest.mark.parametrize("name", ["openai", "custom_openai"])
@pytest.mark.parametrize("enabled", [False, True])
def test_valid_transfer_preserves_explicit_choice_and_auto_gate(vault, name, enabled):
    payload = core.export_transferable_settings(core.default_config())
    payload["providers"][name]["enabled"] = enabled
    payload["general"]["default_provider"] = name
    core.save_config(core.import_transferable_settings(payload))
    loaded = core.load_config()
    send = Mock(return_value={"a": "Bonjour", "b": "Au revoir"})
    dispatch = core.provider_routing.route_translation
    if enabled:
        assert dispatch("auto", loaded, {name: send}) == send.return_value
    else:
        with pytest.raises(ValueError, match="disabled"):
            dispatch("auto", loaded, {name: send})
    assert send.call_count == int(enabled)
    assert dispatch(name, loaded, {name: send}) == send.return_value
    assert send.call_count == 1 + int(enabled)


@pytest.mark.parametrize("bad", BAD_SWITCHES)
def test_invalid_saved_switch_blocks_auto_explicit_and_fallback_even_with_env(vault, monkeypatch, bad):
    settings = core.default_config()
    settings["general"].update(default_provider="openai", default_quality="fast")
    settings["providers"]["openai"]["enabled"] = bad
    write_profile(settings)
    original = core.config_path().read_bytes()
    monkeypatch.setenv("OPENAI_MODEL", "override")
    monkeypatch.setenv("OPENAI_API_KEY", "temporary-credential")
    monkeypatch.setenv("GEMINI_MODEL", "valid-overlay")
    with pytest.warns(RuntimeWarning, match="providers.openai.enabled") as notices:
        loaded = core.load_config()
    assert "private-value" not in str(notices[0].message)
    assert loaded["general"]["default_quality"] == "fast"
    assert loaded["providers"]["openai"]["enabled"] is False
    assert loaded["providers"]["gemini"]["enabled"] is True
    send = Mock(side_effect=AssertionError("unexpected dispatch"))
    monkeypatch.setattr(core, "translate_openai_compatible", send)
    monkeypatch.setattr(core, "translate_free", send)
    units = [TranslationUnit("a", "Hello", "Hello")]
    for route in ("auto", "ai:openai", "free"):
        loaded["general"]["fallback_providers"] = ["ai:openai"] if route == "free" else []
        with pytest.raises(ValueError, match="providers.openai.enabled"):
            core.translate_chunk(units, "en", "fr", route, loaded)
    send.assert_not_called()
    assert core.config_path().read_bytes() == original


@pytest.mark.parametrize("interface", ["gui", "agent"])
def test_explicit_job_keeps_malformed_permission_warning_through_configuration(tmp_path, vault, interface):
    vault.set("openai", "synthetic-credential")
    cfg = core.default_config()
    cfg["providers"]["openai"]["enabled"] = "false"
    write_profile(cfg)
    source = tmp_path / "ten.srt"
    source.write_bytes((FIXTURES / "ten.srt").read_bytes())
    payload = {"input_path": str(source), "provider": "openai", "source_language": "en"}
    database = tmp_path / "jobs.db"
    field = "providers.openai.enabled"
    unexpected = Mock(side_effect=AssertionError("unexpected provider request"))
    with record_provider_requests(unexpected) as requests, pytest.warns(RuntimeWarning, match=field):
        if interface == "gui":
            with TestClient(create_app(job_db_path=database), base_url="http://127.0.0.1") as client:
                client.get("/")
                response = client.post("/api/jobs", json=payload)
                assert response.status_code == 400 and field in response.json()["error"]
        else:
            launch = Mock(side_effect=AssertionError("unexpected agent worker"))
            with AgentJobManager(db_path=database, worker_launcher=launch) as manager:
                with pytest.raises(ValueError, match=field):
                    manager.start(payload, idempotency_key="explicit-openai")
            launch.assert_not_called()
    assert requests == []


@pytest.mark.parametrize("bad", [None, [], ["private-value"], False, 1, "private-value"])
@pytest.mark.parametrize("section", ["providers", "providers.openai"])
def test_invalid_provider_containers_rejected_or_disabled(vault, monkeypatch, bad, section):
    cfg = core.default_config()
    cfg["general"].update(default_provider="openai", default_target_language="fr")
    payload = core.export_transferable_settings(cfg)
    for data in (cfg, payload):
        if section == "providers":
            data["providers"] = bad
        else:
            data["providers"]["openai"] = bad
    with pytest.raises(ValueError, match=section) as error:
        core.import_transferable_settings(payload)
    assert "private-value" not in str(error.value)
    write_profile(cfg)
    before = core.config_path().read_bytes()
    monkeypatch.setenv("OPENAI_MODEL", "override")
    with pytest.warns(RuntimeWarning, match=section):
        loaded = core.load_config()
    assert core.config_path().read_bytes() == before
    assert section in loaded["_runtime"]["settings_warning_keys"]
    assert loaded["general"]["default_target_language"] == "fr"
    assert loaded["providers"]["openai"]["enabled"] is False
    assert loaded["providers"]["free"]["enabled"] is (section != "providers")
    for name in ("auto", "openai"):
        with pytest.raises(ValueError, match=section):
            core.provider_routing.resolve_provider(name, loaded, require_enabled=True)
    assert core.provider_routing.resolve_provider("openai", loaded) == "openai"


def test_invalid_provider_section_survives_legacy_backup_recovery(vault):
    raw = {"schema_version": 1, "providers": ["invalid"], "general": {"default_quality": "fast"}}
    core.config_backup_path().write_text(json.dumps(raw), encoding="utf-8")
    core.config_path().write_text("{", encoding="utf-8")
    with pytest.warns(RuntimeWarning) as notices:
        loaded = core.load_config()
    assert len(notices) == 2 and loaded["_runtime"]["settings_warning_keys"] == ["providers"]
    assert loaded["general"]["default_quality"] == "fast"
    assert not any(provider["enabled"] for provider in loaded["providers"].values())
    assert json.loads(core.config_path().read_text(encoding="utf-8"))["providers"] == ["invalid"]


def test_vault_migration_and_recovery_retain_damaged_fields_and_warning(vault):
    raw = {"schema_version": 1, "providers": {"openai": {"enabled": "false", "api_key": "synthetic-credential"}},
           "ocr": {"max_workers": -1, "language": "English"}}
    write_profile(raw)
    for recovering in (False, True):
        if recovering:
            core.config_path().write_text("{", encoding="utf-8")
        with pytest.warns(RuntimeWarning):
            loaded = core.load_config()
        assert "providers.openai.enabled" in loaded["_runtime"]["settings_warning_keys"]
        assert loaded["providers"]["openai"]["enabled"] is False
        assert loaded["providers"]["openai"]["api_key"] == "synthetic-credential"
        assert loaded["ocr"]["language"] == "English"
        assert "ocr.max_workers" in loaded["_runtime"]["settings_warning_keys"]
        for file in (core.config_path(), core.config_backup_path()):
            persisted = file.read_text(encoding="utf-8")
            assert "synthetic-credential" not in persisted
            assert json.loads(persisted)["ocr"]["max_workers"] == -1
            assert json.loads(persisted)["providers"]["openai"]["enabled"] == "false"
    vault.set.assert_called_once_with("openai", "synthetic-credential")


@pytest.mark.parametrize("field", OCR_FIELDS)
def test_ocr_field_types_and_bounds(field):
    payload = core.export_transferable_settings(core.default_config())
    bad_values = {
        "components_dir": ["", " ", "bad\0path", 1],
        "confidence_threshold": ["65", -0.001, 100.001, 10**400],
        "cue_timeout_seconds": ["30", 0, -0.001, 10**400],
        "max_workers": ["1", 0, -1, 1.5],
    }
    for bad in [None, [], {}, True, False, math.inf, -math.inf, math.nan, *bad_values[field]]:
        payload["ocr"][field] = bad
        with pytest.raises(ValueError, match=f"ocr.{field}"):
            core.import_transferable_settings(payload)


def test_ocr_valid_boundaries_and_omitted_defaults(tmp_path, vault):
    payload = {"kind": "nyx-transferable-settings", "schema_version": 1}
    assert core.import_transferable_settings(payload)["ocr"] == core.default_config()["ocr"]
    for limit in (0, 65.5, 100):
        payload["ocr"] = dict(components_dir=str(tmp_path / "قراءة"), confidence_threshold=limit,
                              cue_timeout_seconds=0.001, max_workers=1)
        core.save_config(core.import_transferable_settings(payload))
        settings = OcrSettings.from_mapping(core.load_config()["ocr"])
        assert settings.components_dir == tmp_path / "قراءة"
        assert settings.confidence_threshold == limit and settings.cue_timeout_seconds == 0.001
        assert settings.max_workers == 1


@pytest.mark.parametrize("fields", [(key,) for key in OCR_FIELDS] + [OCR_FIELDS])
def test_damaged_profile_allows_plain_estimates_but_cannot_start_ocr(vault, tmp_path, monkeypatch, fields):
    raw = core.default_config()
    raw["ocr"].update(language="English", enabled=True, allow_download=True, install_confirmed=True)
    raw["ocr"].update({key: {"private-value": False} for key in fields})
    write_profile(raw)
    original = core.config_path().read_bytes()
    source = tmp_path / "sample.srt"
    source.write_bytes((FIXTURES / "ten.srt").read_bytes())
    monkeypatch.setattr(core, "check_requirements", lambda: {"python_ok": True, "tools": {}})
    run = Mock(side_effect=AssertionError("unexpected OCR"))
    monkeypatch.setattr(pipeline, "run_native_pgs_ocr", run)
    with estimate_guard(), pytest.warns(RuntimeWarning, match="ocr.") as warnings:
        loaded = core.load_config()
        assert set(loaded["_runtime"]["settings_warning_keys"]) == {"ocr." + key for key in fields}
        assert all(loaded["ocr"][key] is False for key in ("enabled", "allow_download", "install_confirmed"))
        assert core.main(["--estimate-only", "--subtitle", str(source), "--from", "en", "--to", "fr"]) == 0
        spec = GuiJobSpec(input_path=str(source), ocr=OcrJobOptions(enabled=True, language="English", install_runtime=True))
        configured = GuiJobService._configured_copy(spec, loaded)
        assert core.estimate_file(source, cfg=configured, source_language="en")["status"] == "estimated"
        with pytest.raises(ValueError, match="ocr."), core.prepare_estimate_input(tmp_path / "sample.sup", configured):
            pytest.fail("damaged OCR configuration accepted")
    assert all("private-value" not in str(w.message) for w in warnings)
    run.assert_not_called()
    assert core.config_path().read_bytes() == original
