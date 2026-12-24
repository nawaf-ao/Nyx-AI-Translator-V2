"""Gate 1: job, settings and agent contract boundaries."""
from dataclasses import fields
import json
import platform
import shutil
from unittest.mock import Mock

from fastapi.testclient import TestClient
import jsonschema
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AGENT_REQUEST_SCHEMA, AgentRequest, load_agent_schema
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec, OcrJobOptions
from nyx_ai_translator.gui.settings import GuiDefaults
from nyx_ai_translator.ocr.config import OcrSettings
from phase31_support import FIXTURES, estimate_guard
from test_phase10_agent_cli import _invoke


BAD = ["false", "true", 0, 1, None, [], {}]
OPTIONS = [(cls, item) for cls in (GuiJobSpec, OcrJobOptions, GuiDefaults)
           for item in fields(cls) if type(item.default) is bool]


@pytest.mark.parametrize(("cls", "item"), OPTIONS, ids=[f"{c.__name__}-{f.name}" for c, f in OPTIONS])
def test_exact_booleans(cls, item):
    base = {"input_path": "ten.srt", "show_name": "Nyx", "style_profile": "netflix-arabic"} if cls is GuiJobSpec else {}

    def mapped(values):
        if cls is OcrJobOptions:
            return GuiJobSpec.from_mapping({"input_path": "ten.srt", "ocr": values}).ocr
        return cls.from_mapping(values)

    assert getattr(mapped(base), item.name) is item.default
    for value in (True, False):
        values = {**base, item.name: value}
        if item.name == "contributor_opt_in" and value:
            values["translator_note_text"] = "Alex"
        assert getattr(cls(**values), item.name) is value
        assert getattr(mapped(values), item.name) is value
    for bad in BAD:
        values = {**base, item.name: bad}
        with pytest.raises(ValueError, match=item.name):
            cls(**values)
        with pytest.raises(ValueError, match=item.name):
            mapped(values)


@pytest.mark.parametrize("bad", [None, False, 0, "", [], [["install_runtime", True]], {"extra": True}])
def test_ocr_requires_an_object_of_known_options(bad):
    with pytest.raises(ValueError, match="OCR|ocr"):
        GuiJobSpec.from_mapping({"input_path": "x", "ocr": bad})
    with pytest.raises(ValueError, match="OCR|ocr"):
        GuiJobSpec(input_path="x", ocr=bad)


@pytest.mark.parametrize("action", ["estimate", "translate", "start", "inspect"])
def test_schema_and_runtime_payload_limits(action):
    schema = jsonschema.Draft202012Validator(load_agent_schema(AGENT_REQUEST_SCHEMA))
    limit = 80 if action == "inspect" else max(80, len(fields(GuiJobSpec)))
    job = json.loads(json.dumps(GuiJobSpec(input_path="ten.srt").as_dict()))
    payload = job if action != "inspect" else {str(i): i for i in range(limit)}
    assert len(payload) == limit
    request = AgentRequest(action=action, payload=payload).as_dict()
    schema.validate(request)
    if action != "inspect":
        assert GuiJobSpec.from_mapping(payload).input_path == "ten.srt"
    request["payload"]["excess"] = True
    assert not schema.is_valid(request)
    with pytest.raises(ValueError, match="cannot exceed"):
        AgentRequest.from_mapping(request)
    with pytest.raises(ValueError, match="encoded size"):
        AgentRequest(action=action, payload={"context": "ن" * 530000})


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    platform.system()
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(core, "apply_env_overrides", lambda cfg: None)
    vault = Mock()
    vault.get.return_value = ""
    vault.set.side_effect = AssertionError("unexpected credential write")
    monkeypatch.setattr(core.credential_store, "default_store", lambda: vault)
    source = tmp_path / "ten.srt"
    shutil.copyfile(FIXTURES / "ten.srt", source)
    return source


def test_full_job_requests_through_machine_cli(isolated, tmp_path):
    output = tmp_path / "ten.ar.srt"
    launcher = Mock(return_value=None)

    def translate(path, *args, **kwargs):
        assert path == isolated and kwargs["overwrite"] is False
        shutil.copyfile(path, output)
        return output

    service = AgentService(
        config_loader=core.default_config, allowed_roots=[tmp_path], translator=translate,
        job_manager_factory=lambda: AgentJobManager(
            db_path=tmp_path / "jobs.db", worker_launcher=launcher, config_loader=core.default_config,
        ),
    )
    with estimate_guard():
        for action in ("estimate", "translate", "start"):
            payload = GuiJobSpec(input_path=str(isolated)).as_dict()
            assert len(payload) == len(fields(GuiJobSpec))
            request = AgentRequest(action=action, payload=payload, request_id="full")
            code, result, _, _ = _invoke(["--request", "-"], service=service,
                                         stdin_text=json.dumps(request.as_dict()))
            assert code == 0 and result["request_id"] == "full"
    assert output.read_bytes() == isolated.read_bytes()
    launcher.assert_called_once()


def test_no_side_effects_for_invalid_public_requests(isolated, tmp_path, monkeypatch):
    forbidden = Mock(side_effect=AssertionError("unexpected side effect"))
    db = tmp_path / "agent.db"
    monkeypatch.setattr(AgentJobManager, "_reserve", forbidden)
    service = AgentService(config_loader=core.default_config, allowed_roots=[tmp_path],
                           job_manager_factory=lambda: AgentJobManager(
                               db_path=db, worker_launcher=forbidden, config_loader=core.default_config))
    canary = "private-invalid-value"
    with estimate_guard():
        app = create_app(config_loader=core.default_config, translator=forbidden, config_saver=forbidden)
        jobs = app.state.nyx_runtime.jobs
        monkeypatch.setattr(jobs._executor, "submit", forbidden)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            client.get("/")
            for key in ("overwrite", "review_csv", "reviewer_consent", "full_review", "estimate_only",
                        "ocr.allow_download", "ocr.install_runtime", "unknown_option"):
                for bad in [*BAD, canary]:
                    option = {"ocr": {key[4:]: bad}} if key.startswith("ocr.") else {key: bad}
                    payload = {"input_path": str(isolated), "provider": "agent_assisted", **option}
                    response = client.post("/api/jobs", json=payload)
                    assert response.status_code == 400 and canary not in response.text
                    for action in ("start", "translate", "estimate"):
                        request = AgentRequest(action=action, request_id="طلب", idempotency_key="once", payload=payload)
                        code, result, raw, err = _invoke(["--request", "-"], service=service,
                                                         stdin_text=json.dumps(request.as_dict()))
                        assert code == 2 and result["request_id"] == "طلب"
                        assert result["error"]["code"] == "invalid_input"
                        assert canary not in raw + err
            assert not jobs.list()
    forbidden.assert_not_called()
    assert not list(tmp_path.glob("*.csv"))
    assert not (tmp_path / "agent-assisted.sqlite3").exists()


def test_settings_validation_before_save_and_import(isolated, tmp_path):
    saver = Mock()
    app = create_app(config_loader=core.default_config, config_saver=saver)
    path = tmp_path / "transfer.json"
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        for key in ("overwrite", "review_csv", "ocr_allow_download", "ocr_install_runtime"):
            assert client.post("/api/settings", json={key: "false"}).status_code == 400
        for section, key in (("general", "overwrite_existing"), ("general", "default_review_csv"),
                             ("ocr", "allow_download"), ("ocr", "install_confirmed"), ("ocr", None)):
            payload = core.export_transferable_settings(core.default_config())
            payload[section] = {key: "false"} if key else None
            path.write_text(json.dumps(payload), encoding="utf-8")
            result = client.post("/api/settings/import", json={"path": str(path), "confirmed": True})
            assert result.status_code == 400
        saver.assert_not_called()
        payload = core.export_transferable_settings(core.default_config())
        payload["ocr"].update(allow_download=False, install_confirmed=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        assert client.post("/api/settings/import", json={"path": str(path), "confirmed": True}).status_code == 200
        assert saver.call_args.args[0]["ocr"]["install_confirmed"] is True


@pytest.mark.parametrize("bad", BAD)
def test_invalid_stored_flags_never_authorize(isolated, bad):
    cfg = core.default_config()
    cfg["general"].update(overwrite_existing=bad, default_review_csv=bad)
    cfg["ocr"].update(allow_download=bad, install_confirmed=bad, enabled=bad)
    with pytest.warns(RuntimeWarning, match="general.overwrite_existing"):
        loaded = _load_isolated(cfg)
    for settings in (GuiDefaults.from_config(cfg), GuiDefaults.from_config(loaded)):
        assert not settings.overwrite and not settings.review_csv
        assert not settings.ocr_allow_download and not settings.ocr_install_runtime
    ocr = OcrSettings.from_mapping(cfg["ocr"])
    assert not ocr.enabled and not ocr.install_confirmed and not ocr.allow_download
    assert loaded["ocr"]["enabled"] is False


def _load_isolated(cfg):
    core.config_path().write_text(json.dumps(cfg), encoding="utf-8")
    return core.load_config()


@pytest.mark.parametrize("schema", [1, core.CONFIG_SCHEMA_VERSION])
def test_switch_recovery_preserves_originals_and_warns_across_migration(isolated, schema):
    cfg = core.default_config()
    cfg["schema_version"] = schema
    canary = "private-switch-content"
    cfg["_runtime"] = {"settings_warning_keys": [canary]}
    cfg["general"].update(preserve_format=1, rtl_ass_auto_direction="true", add_translator_note=canary,
                          default_report_json=[], scene_aware_batching={}, default_quality="fast",
                          translator_note_text="ترجمة", overwrite_existing=1, full_review="true",
                          reviewer_consent="true", rolling_summary=1, term_proposals=1,
                          nfo_context=1, series_memory=1, cast_scene_list=1,
                          default_review_csv="true", default_review_html="true")
    cfg["ocr"].update(keep_intermediate=None, enabled=1, install_confirmed=1, allow_download="true")
    with pytest.warns(RuntimeWarning, match="general.preserve_format") as notices:
        first = _load_isolated(cfg)
        second = core.load_config()
    assert len(notices) == 2 and all(canary not in str(w.message) for w in notices)
    for loaded in (first, second):
        for key in ("preserve_format", "rtl_ass_auto_direction", "add_translator_note",
                    "default_report_json", "scene_aware_batching"):
            assert loaded["general"][key] is True
        for key in ("overwrite_existing", "full_review", "reviewer_consent", "rolling_summary",
                    "term_proposals", "nfo_context", "series_memory", "cast_scene_list",
                    "default_review_csv", "default_review_html"):
            assert loaded["general"][key] is False
        for key in ("enabled", "install_confirmed", "allow_download"):
            assert loaded["ocr"][key] is False
        assert loaded["ocr"]["keep_intermediate"] is True
        assert loaded["general"]["translator_note_text"] == "ترجمة"
        assert loaded["general"]["default_quality"] == "fast"
        assert "general.rtl_ass_auto_direction" in loaded["_runtime"]["settings_warning"]
        assert "ocr.allow_download" in loaded["_runtime"]["settings_warning_keys"]
        assert canary not in str(loaded["_runtime"])
    for raw in (cfg, first):
        defaults = GuiDefaults.from_config(raw)
        assert defaults.rtl_ass_auto_direction and "translator_note" not in defaults.as_dict()
        assert defaults.report_json and defaults.ocr_keep_intermediate and defaults.batch_mode == "scene"
        assert OcrSettings.from_mapping(raw["ocr"]).keep_intermediate
    disk = json.loads(core.config_path().read_text(encoding="utf-8"))
    assert disk["schema_version"] == core.CONFIG_SCHEMA_VERSION
    for section in ("general", "ocr"):
        for key, value in cfg[section].items():
            assert type(disk[section][key]) is type(value) and disk[section][key] == value
    if schema == 1:
        assert json.loads(core.config_backup_path().read_text(encoding="utf-8")) == cfg
        assert "_runtime" not in disk
    core.save_config(first)
    assert "settings_warning" not in core.load_config().get("_runtime", {})
    assert "_runtime" not in json.loads(core.config_path().read_text(encoding="utf-8"))


def test_explicit_false_output_preferences_survive_upgrade(isolated):
    cfg = core.default_config()
    cfg["schema_version"] = 1
    cfg["general"].update(preserve_format=False, rtl_ass_auto_direction=False, add_translator_note=False,
                          default_report_json=False, scene_aware_batching=False)
    cfg["ocr"].update(keep_intermediate=False, allow_download=True)
    loaded = _load_isolated(cfg)
    settings = GuiDefaults.from_config(loaded)
    assert loaded["general"]["preserve_format"] is False
    assert loaded["general"]["add_translator_note"] is False
    assert not settings.rtl_ass_auto_direction and not settings.report_json
    assert "translator_note" not in settings.as_dict()
    assert not settings.ocr_keep_intermediate and settings.ocr_allow_download and settings.batch_mode == "fixed"
    assert not OcrSettings.from_mapping(loaded["ocr"]).keep_intermediate
    assert "settings_warning" not in loaded.get("_runtime", {})


def test_invalid_sections_on_backup_recovery(isolated):
    core.config_path().write_text("{", encoding="utf-8")
    core.config_backup_path().write_text('{"general": null, "ocr": []}', encoding="utf-8")
    with pytest.warns(RuntimeWarning) as notices:
        cfg = core.load_config()
    assert len(notices) == 2
    assert cfg["_runtime"]["config_status"] == "recovered-from-backup"
    assert cfg["_runtime"]["settings_warning_keys"] == ["general", "ocr"]
    assert cfg["general"]["preserve_format"] and cfg["general"]["rtl_ass_auto_direction"]
    assert not cfg["ocr"]["allow_download"] and not cfg["ocr"]["install_confirmed"]
    assert json.loads(core.config_path().read_text(encoding="utf-8"))["ocr"] == []


def test_safe_settings_notice_in_gui_and_diagnostics(isolated, monkeypatch):
    monkeypatch.setattr(core, "check_requirements", lambda: {"python_ok": True, "tools": {}})
    canary = "private-invalid-value"
    with pytest.warns(RuntimeWarning):
        cfg = _load_isolated({"general": {"rtl_ass_auto_direction": canary},
                              "ocr": {"allow_download": canary}})
    with estimate_guard(), TestClient(create_app(config_loader=lambda: cfg),
                                       base_url="http://127.0.0.1") as client:
        assert 'id="settingsWarning"' in client.get("/").text
        for path in ("/api/bootstrap", "/api/diagnostics"):
            response = client.get(path)
            assert response.status_code == 200 and canary not in response.text
            assert response.json()["settings_warning_keys"] == ["general.rtl_ass_auto_direction",
                                                               "ocr.allow_download"]
        assert response.json()["settings_warning"] == cfg["_runtime"]["settings_warning"]
