"""New requests, saved preferences, and Phase 38 compatibility. Offline only."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core, credentials
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import _preview_config, create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.projects import ProjectDefaults, ProjectError, ProjectStore


def controls(spec):
    return spec.batch_tokens, spec.context_memory, spec.qa_mode


@pytest.fixture
def settings(tmp_path):
    cfg = core.default_config()
    cfg["general"].update(default_provider="ollama", character_name_style="off")
    cfg["providers"]["ollama"].update(model="local-A", enabled=True)
    cfg["providers"]["openrouter"].update(model="other-B", api_key="private-canary")
    app = create_app(session_token="defaults", config_loader=lambda: cfg, config_saver=cfg.update,
                     job_db_path=tmp_path / "jobs.sqlite3")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        yield client, cfg


def test_settings_roundtrip_and_legacy_omission(settings):
    client, cfg = settings
    old = client.get("/api/settings").json()
    response = client.post("/api/settings", json={**old, "rtl_ass_auto_direction": False})
    assert response.json()["rtl_ass_auto_direction"] is False
    legacy = {k: v for k, v in old.items() if k not in {"rtl_ass_auto_direction", "character_name_style"}}
    assert client.post("/api/settings", json=legacy).status_code == 200
    assert not cfg["general"]["rtl_ass_auto_direction"]
    assert cfg["general"]["character_name_style"] == "off"
    for value in ("false", 1, None):
        assert client.post("/api/settings", json={**old, "rtl_ass_auto_direction": value}).status_code == 400
    assert not cfg["general"]["rtl_ass_auto_direction"]
    assert client.post("/api/settings", json=old).json()["rtl_ass_auto_direction"]


def test_switch_without_model_is_not_clear(settings):
    client, cfg = settings
    payload = client.get("/api/settings").json()
    payload.pop("default_model")
    payload["default_provider"] = "openrouter"
    result = client.post("/api/settings", json=payload)
    assert "private-canary" not in result.text
    assert result.json()["default_model"] == "other-B"
    assert client.post("/api/settings", json={**payload, "default_model": ""}).json()["default_model"] == ""
    assert cfg["providers"]["ollama"]["model"] == "local-A"


@pytest.mark.parametrize("quality,budget,context,qa", [
    ("balanced", 900, "smart", "normal"), ("fast", 1500, "none", "relaxed"),
    ("refined", 600, "smart", "pro"), ("best", 600, "smart", "pro"),
])
def test_preview_controls_and_explicit_values(quality, budget, context, qa):
    payload = dict(input_path="example.srt", quality=quality, provider="ollama")
    spec, cfg = _preview_config(payload, core.default_config())
    assert controls(spec) == (budget, context, qa)
    assert cfg["_runtime"]["explicit_quality_controls"] == ["batch_token_budget", "context_memory", "qa_mode"]
    payload.update(batch_tokens=900, qa_mode="normal", context_memory="smart", rtl_ass_auto_direction=False)
    spec, cfg = _preview_config(payload, core.default_config())
    assert controls(spec) == (900, "smart", "normal")
    assert cfg["general"]["rtl_ass_auto_direction"] is False


def test_old_project_precedence_and_provider_binding(tmp_path):
    store = ProjectStore.create(tmp_path, "Synthetic", defaults=ProjectDefaults(
        provider="ollama", model="local", quality="fast", bilingual=True))
    assert store.bind_job_payload({"provider": "local:ollama"})["model"] == "local"
    assert not store.bind_job_payload({"provider": "openrouter"}).get("model")
    assert store.bind_job_payload({"provider": "openrouter", "model": "new"})["model"] == "new"
    raw = dict(input_path="example.srt", project_path=str(store.path))
    spec, _ = _preview_config(raw, core.default_config())
    assert controls(spec) == (1500, "smart", "normal")
    assert spec.bilingual and spec.model == "local"
    spec, _ = _preview_config(dict(raw, context_memory="none", model=None, bilingual=False), core.default_config())
    assert not spec.bilingual and spec.model is None and spec.context_memory == "none"


def test_new_project_and_submission(settings, tmp_path, monkeypatch):
    client, _ = settings
    result = client.post("/api/projects", json={"parent_path": str(tmp_path), "name": "Example",
                                               "defaults": {"quality": "fast", "provider": "ollama"}})
    defaults = result.json()["defaults"]
    assert (defaults["qa_mode"], defaults["context_memory"]) == ("relaxed", "none")
    submitted = []
    def submit(self, spec):
        submitted.append(spec)
        return Mock(public=lambda: {"id": "test"})
    monkeypatch.setattr(GuiJobService, "submit", submit)
    assert client.post("/api/jobs", json={"input_path": "example.srt", "quality": "refined"}).status_code == 200
    assert controls(submitted[0]) == (600, "smart", "pro")


def test_durable_start_and_upgrade_replay(tmp_path):
    path = tmp_path / "example.en.srt"
    path.write_text("1\n00:00:00,000 --> 00:00:02,000\nExample.\n", encoding="utf-8")
    payload = dict(input_path=str(path), quality="fast", provider="free", target_languages=["fr"], resume=True)
    launch = Mock(return_value=-1)
    with AgentJobManager(db_path=tmp_path / "jobs.sqlite3", config_loader=core.default_config,
                         worker_launcher=launch) as jobs:
        old = GuiJobSpec.from_mapping(payload)
        previous, _ = jobs.start(old.as_dict(), idempotency_key="before")
        replay, reused = jobs.start(payload, idempotency_key="before")
        assert reused and replay.id == previous.id and launch.call_count == 1
        assert controls(replay.spec) == (900, "smart", "normal")
        new, reused = jobs.start(payload, idempotency_key="after")
        assert not reused and controls(new.spec) == (1500, "none", "relaxed")
        with pytest.raises(ValueError, match="idempotency"):
            jobs.start(dict(payload, batch_tokens=901), idempotency_key="after")
        assert launch.call_count == 2
        with jobs._db:
            jobs._db.execute("UPDATE gui_jobs SET state='failed' WHERE id=?", (previous.id,))
        retried, _ = jobs.retry(previous.id, idempotency_key="retry")
        assert controls(retried.spec) == (900, "smart", "normal")
        assert jobs.retry(previous.id, idempotency_key="retry")[1] and launch.call_count == 3


def test_fast_summary_supports_legacy_replay_and_new_requests(tmp_path):
    path = tmp_path / "example.en.srt"
    path.touch()
    raw = dict(input_path=str(path), quality="fast", provider="ollama", target_languages=["fr"], rolling_summary=True)
    launch = Mock(return_value=-1)
    cfg = core.default_config()
    cfg["providers"]["ollama"].update(enabled=True, model="local")
    with AgentJobManager(db_path=tmp_path / "jobs.sqlite3", config_loader=lambda: cfg,
                         worker_launcher=launch) as jobs:
        original, _ = jobs.start(GuiJobSpec.from_mapping(raw).as_dict(), idempotency_key="legacy")
        replay, reused = jobs.start(raw, idempotency_key="legacy")
        assert reused and original.id == replay.id and launch.call_count == 1
        assert controls(replay.spec) == (900, "smart", "normal")
        new, reused = jobs.start(raw, idempotency_key="new")
        assert not reused and controls(new.spec) == (1500, "smart", "relaxed")
        assert controls(_preview_config(raw, cfg)[0]) == controls(new.spec)
        assert GuiJobSpec.from_request(dict(raw, context_memory="full")).context_memory == "full"
        with pytest.raises(ValueError, match="Smart or Full"):
            jobs.start(dict(raw, context_memory="none"), idempotency_key="invalid")
        assert launch.call_count == 2
        assert jobs._db.execute("SELECT count(*) FROM agent_idempotency").fetchone()[0] == 2


def test_agent_translate_reports_incompatible_checkpoint_without_progress(tmp_path, monkeypatch):
    source = tmp_path / "station.en.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:03,000\nThe old station.\n", encoding="utf-8")
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(enabled=True, api_key="synthetic", structured_replies=False)
    cfg["general"].update(request_interval=0, add_translator_note=False)
    service = AgentService(config_loader=lambda: cfg)
    answer = Mock(side_effect=lambda units, *a, **kw: {u.id: "La vieille gare." for u in units})
    monkeypatch.setattr(core, "translate_chunk", answer)
    monkeypatch.setattr(core, "json_http", Mock(side_effect=AssertionError("unexpected request")))
    raw = dict(input_path=str(source), source_language="en", target_languages=["fr"], provider="openrouter",
               quality="fast", overwrite=True, resume=True, checkpoint_dir=str(tmp_path / "checkpoints"))
    original = dict(raw, context_memory="smart", batch_tokens=900, qa_mode="normal")

    def translate(payload):
        response, code = service.execute(AgentRequest(AgentAction.TRANSLATE, payload))
        assert code == 0, response.error
        return response

    translate(original)
    changed = translate(raw)
    notice = next((w for w in changed.warnings if "charges" in w), None)
    assert notice and notice in changed.result["targets"][0]["warnings"]
    assert answer.call_count == 2
    assert notice not in translate(original).warnings
    assert answer.call_count == 2


def test_agent_estimate_matches_gui(tmp_path, monkeypatch):
    path = tmp_path / "example.en.srt"
    path.write_text("1\n00:00:00,000 --> 00:00:02,000\nExample.\n", encoding="utf-8")
    capture = Mock(return_value={})
    monkeypatch.setattr(core, "estimate_file", capture)
    service = AgentService(config_loader=core.default_config)
    payload = dict(input_path=str(path), provider="ollama", quality="fast")
    for extra, budget in [({}, 1500), ({"batch_tokens": 900}, 900)]:
        service._estimate({**payload, **extra}, core.default_config(), None)
        kw = capture.call_args.kwargs
        assert kw["batch_token_budget"] == budget
        assert kw["cfg"]["general"]["context_memory"] == "none"


def test_menu_enter_preserves_quality_and_offers_saved_target(tmp_path, monkeypatch):
    cfg = core.default_config()
    cfg["general"].update(default_quality="refined", default_target_language="fr")
    monkeypatch.setattr(core, "save_config", lambda *_: None)
    monkeypatch.setattr("builtins.input", lambda _: "")
    core.configure_quality_mode(cfg)
    assert cfg["general"]["default_quality"] == "refined"
    source = tmp_path / "example.srt"
    source.touch()
    answers = iter(["2", str(source), "", "", "7"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(core, "choose_provider", lambda _: "free")
    translate = Mock(return_value="synthetic")
    monkeypatch.setattr(core, "menu_translation", translate)
    core.interactive(cfg)
    assert translate.call_args.args[3] == "fr"


def test_sharing_failure_is_actionable_and_never_restores_stale_data(tmp_path, monkeypatch):
    store = ProjectStore.create(tmp_path, "Example")
    store.update({"notes": "current"})
    original = Path.read_text
    def blocked(path, *args, **kwargs):
        if path == store.manifest_path:
            raise PermissionError("sharing violation")
        return original(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", blocked)
        with pytest.raises(ProjectError, match="read"):
            store.load()
    assert store.load().notes == "current"


def test_environment_and_import_preserve_credentials(settings, monkeypatch, tmp_path):
    client, cfg = settings
    monkeypatch.setenv("OLLAMA_MODEL", "session")
    credentials.apply_env_overrides(cfg)
    payload = client.get("/api/settings").json()
    assert payload.pop("default_model") == "session"
    result = client.post("/api/settings", json=dict(payload, default_provider="local:ollama"))
    assert result.json()["default_model"] == "session"
    assert credentials.saved_settings(cfg)["providers"]["ollama"]["model"] == "local-A"
    transfer = core.export_transferable_settings(core.default_config())
    transfer["general"].update(default_provider="openrouter", rtl_ass_auto_direction=False)
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(transfer), encoding="utf-8")
    response = client.post("/api/settings/import", json={"path": str(path), "confirmed": True})
    assert response.status_code == 200
    assert not client.get("/api/settings").json()["rtl_ass_auto_direction"]
    assert "private-canary" not in response.text
    assert cfg["providers"]["openrouter"]["api_key"] == "private-canary"


def test_comparison_uses_confirmed_budget_and_route_model(settings, tmp_path, monkeypatch):
    client, _ = settings
    project = ProjectStore.create(tmp_path, "Compare", defaults=ProjectDefaults(
        provider="ollama", model="local", quality="fast"))
    source = tmp_path / "example.en.srt"
    source.write_text("".join(f"{i}\n00:00:0{i},000 --> 00:00:0{i+1},000\nExample.\n\n" for i in range(1, 4)),
                      encoding="utf-8")
    submitted = []

    def submit(self, spec):
        submitted.append(spec)
        job = Mock(id=f"test-{len(submitted)}")
        job.state.value = "queued"
        return job

    monkeypatch.setattr(GuiJobService, "submit", submit)
    body = dict(project_path=str(project.path), source_path=str(source), target_language="fr",
                routes=["local:ollama", "openrouter"])
    for extra, budget in [({}, 1500), ({"batch_tokens": 900}, 900)]:
        plan = client.post("/api/projects/comparisons/plan", json={**body, **extra}).json()
        result = client.post("/api/projects/comparisons/start", json={"token": plan["token"], "confirmed": True}).json()
        assert [item["status"] for item in result["submitted"]] == ["queued", "queued"]
        assert [(s.provider, s.model, controls(s)) for s in submitted[-2:]] == [
            ("ollama", "local", (budget, "smart", "normal")), ("openrouter", None, (budget, "smart", "normal"))]
    winner = client.post("/api/projects/comparisons/rate", json=dict(
        project_path=str(project.path), comparison_id=result["comparison_id"], route="openrouter",
        rating=5, set_project_default=True))
    assert winner.json()["defaults"]["model"] is None


@pytest.mark.parametrize("provider,context", [("free", "none"), ("ai:deepl", "none"), ("local:ollama", "smart")])
def test_route_and_name_inheritance(provider, context):
    cfg = core.default_config()
    cfg["general"]["character_name_style"] = "off"
    payload = dict(input_path="example.srt", provider=provider, target_languages=["fr"], quality="refined")
    spec, configured = _preview_config(payload, cfg)
    assert configured["general"]["context_memory"] == context
    assert configured["general"]["character_name_style"] == "off"
    assert spec.target_languages == ("fr",) and not spec.reviewer_consent
    _, configured = _preview_config(dict(payload, character_name_style="quotes", context_memory="nearby"), cfg)
    assert configured["general"]["character_name_style"] == "quotes"
    assert configured["general"]["context_memory"] == ("none" if provider == "free" else "nearby")
