"""Credit compatibility across settings, jobs and existing subtitles."""
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.gui.settings import GuiDefaults
from nyx_ai_translator.storage import leases
from nyx_ai_translator.subtitles import credits

NEW = "Translated by SubNyx"
OLD = "Translated By Nyx Translator"
SHIPPED = (OLD, "Translated By Nyx-AI-Translator", "Translated by Nyx-AI-Translator", NEW)
KEY = "translator_note_text"


@pytest.fixture
def profile(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(core, "config_path", lambda: path)
    monkeypatch.setattr(leases, "state_root", lambda **kw: tmp_path / "state")
    return path


def write_profile(path, general, version=core.CONFIG_SCHEMA_VERSION):
    path.write_text(json.dumps({"schema_version": version, "general": general}), encoding="utf8")
    return path.read_bytes()


def stored(path):
    data = json.loads(path.read_text(encoding="utf8"))
    assert "_runtime" not in data
    return data["general"]


@pytest.mark.parametrize("raw,expected", [
    *[({KEY: "  " + label + "\t"}, NEW) for label in SHIPPED],
    ({}, NEW), ({KEY: ""}, ""), ({KEY: " "}, " "),
    ({KEY: "Translated by Nyx Translator"}, "Translated by Nyx Translator"),
    ({KEY: OLD + " and friends"}, OLD + " and friends"),
    ({KEY: " ترجمة الفريق "}, " ترجمة الفريق "),
])
def test_upgrade_restart_and_unrelated_changes(profile, raw, expected):
    original = write_profile(profile, {**raw, "add_translator_note": False})
    for _ in range(2):
        cfg = core.load_config()
        assert cfg["general"][KEY] == expected
        assert not cfg["general"]["add_translator_note"]
        assert profile.read_bytes() == original
        assert not core.config_backup_path().exists()
    cfg["general"]["parallel"] = 3
    core.save_config(cfg)
    assert core.config_backup_path().read_bytes() == original
    assert core.load_config()["general"][KEY] == expected
    assert stored(profile)["parallel"] == 3
    assert {k: v for k, v in stored(profile).items() if k == KEY} == raw


@pytest.mark.parametrize("raw", [{}, {KEY: OLD}])
def test_schema_and_backup_migrations_preserve_credit(profile, raw):
    write_profile(profile, raw, version=1)
    cfg = core.load_config()
    assert cfg["general"][KEY] == NEW
    assert json.loads(profile.read_text(encoding="utf8"))["schema_version"] == core.CONFIG_SCHEMA_VERSION
    cfg.setdefault("_runtime", {})["refresh_config_backup"] = True
    core.save_config(cfg)
    for path in (profile, core.config_backup_path()):
        assert {k: v for k, v in stored(path).items() if k == KEY} == raw


def test_fresh_profile_and_transfer(profile):
    assert core.DEFAULT_TRANSLATOR_NOTE == NEW
    assert KEY not in GuiDefaults().as_dict()
    cfg = core.load_config()
    assert not profile.exists()
    core.save_config(cfg)
    assert KEY not in stored(profile)
    transfer = core.export_transferable_settings(cfg)
    transfer["general"][KEY] = OLD
    imported = core.import_transferable_settings(transfer, cfg)
    assert imported["general"][KEY] == NEW
    core.save_config(imported)
    assert stored(profile)[KEY] == OLD


@pytest.mark.parametrize("raw,notice", [
    ({}, False), ({KEY: OLD}, False), ({KEY: ""}, True), ({KEY: "My Nyx studio"}, True),
    ({"add_translator_note": False}, True),
])
def test_gui_full_form_omission_and_explicit_edits(profile, raw, notice):
    write_profile(profile, raw)
    app = create_app(session_token="credits", job_db_path=profile.with_name("jobs.sqlite3"))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        bootstrap = client.get("/api/bootstrap")
        assert bootstrap.json()["legacy_credit"] is notice and "My Nyx studio" not in bootstrap.text
        settings = client.get("/api/settings").json()
        assert not {"translator_note", KEY, "contributor_opt_in"} & settings.keys()
        settings["parallel"] = 3
        saved = client.post("/api/settings", json=settings)
        assert saved.status_code == 200 and saved.json() == settings
        assert stored(profile)["parallel"] == 3
        assert {k: v for k, v in stored(profile).items() if k == KEY} == {k: v for k, v in raw.items() if k == KEY}
        assert stored(profile)["add_translator_note"] is raw.get("add_translator_note", True)
        before = profile.read_bytes()
        for change in ({"translator_note": False}, {"add_translator_note": False},
                       {"contributor_opt_in": True}, {KEY: "private-name"}, {KEY: "X" * 501},
                       {KEY: "ترجمة الفريق"}, {KEY: ""}, {KEY: NEW}):
            response = client.post("/api/settings", json={**settings, **change})
            assert response.status_code == 400 and "private-name" not in response.text
            assert client.patch("/api/settings", json=change).status_code == 400
            assert profile.read_bytes() == before


def test_gui_import_warns_without_publishing_a_saved_name(profile):
    payload = core.export_transferable_settings(core.default_config())
    payload["general"].update(translator_note_text="private-name", add_translator_note=False)
    path = profile.with_name("transfer.json")
    path.write_text(json.dumps(payload), encoding="utf8")
    app = create_app(session_token="credits", job_db_path=profile.with_name("jobs.sqlite3"))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        result = client.post("/api/settings/import", json={"path": str(path), "confirmed": True})
        assert result.status_code == 200 and result.json()["legacy_credit"] is True
        assert "private-name" not in result.text and KEY not in result.json()["settings"]
        assert "private-name" not in client.get("/api/settings").text
        assert client.get("/api/bootstrap").json()["legacy_credit"] is True
    assert stored(profile)[KEY] == "private-name" and not stored(profile)["add_translator_note"]


@pytest.mark.parametrize("label", SHIPPED)
def test_existing_openings_are_recognized_once(profile, label):
    body = "1\n00:00:03,000 --> 00:00:05,000\nNyx and SubNyx\n"
    source = credits.OPENING + label + "\n\n" + body
    doc = core.parse_subtitle_text(source, ".srt")
    assert credits.authored_credit_id(doc) == doc.units[0].id
    assert core.add_translator_note_to_output(source, "srt") == source
    for lookalike in (label.swapcase(), label + " Studio"):
        text = credits.OPENING + lookalike + "\n\n" + body
        assert credits.authored_credit_id(core.parse_subtitle_text(text, ".srt")) is None
    for field in ("Effect", "Actor"):
        ass = (f"[Events]\nFormat: Start, End, {field}, Text\n"
               "Dialogue: 0:00:03.00,0:00:05.00,,Nyx and SubNyx\n")
        output = core.add_translator_note_to_output(ass, "ass", label)
        assert core.add_translator_note_to_output(output, "ass") == output


@pytest.mark.parametrize("interface", ["gui", "cli"])
@pytest.mark.parametrize("override", [None, OLD, "ترجمة الفريق", ""])
def test_job_overrides_keep_fixed_credit(profile, monkeypatch, capsys, interface, override):
    original = write_profile(profile, {KEY: OLD, "add_translator_note": False})
    source = profile.with_name("example.en.srt")
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nA door\n\n"
                      "2\n00:00:03,000 --> 00:00:04,000\nA window\n", encoding="utf8")
    calls = []
    replies = {"1": "باب", "2": "نافذة"}

    def offline(units, *args, **kwargs):
        calls.extend((unit.id, unit.text) for unit in units)
        return {unit.id: replies[unit.id] for unit in units}

    monkeypatch.setattr(core, "translate_units", offline)
    if interface == "gui":
        spec = GuiJobSpec(input_path=str(source), provider="free", translator_note="on",
                          translator_note_text=override, contributor_opt_in=override == "ترجمة الفريق")
        cfg = GuiJobService._configured_copy(spec, core.load_config())
        path = core.translate_subtitle_file(source, "en", "ar", "free", cfg)
    else:
        args = ["--subtitle", str(source), "--to", "ar", "--provider", "free", "--translator-note", "on"]
        if override is not None:
            args += ["--translator-note-text", override]
        assert core.main(args) == 0
        path = Path(capsys.readouterr().out.strip())
    assert calls == [("1", "A door"), ("2", "A window")]
    assert profile.read_bytes() == original
    expected = NEW + ("\nContributor — ترجمة الفريق" if override == "ترجمة الفريق" else "")
    doc = core.parse_subtitle_text(path.read_text(encoding="utf-8-sig"), ".srt")
    assert len(doc.units) == 3
    assert doc.units[0].original_text == r"{\an8}" + expected
    assert [unit.text for unit in doc.units[-2:]] == list(replies.values())
