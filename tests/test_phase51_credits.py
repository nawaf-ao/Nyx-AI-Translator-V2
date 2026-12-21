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
    assert core.DEFAULT_TRANSLATOR_NOTE == GuiDefaults().translator_note_text == NEW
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


@pytest.mark.parametrize("raw", [{}, {KEY: OLD}, {KEY: ""}, {KEY: "My Nyx studio"}])
def test_gui_full_form_omission_and_explicit_edits(profile, raw):
    write_profile(profile, raw)
    app = create_app(session_token="credits", job_db_path=profile.with_name("jobs.sqlite3"))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        settings = client.get("/api/settings").json()
        assert settings.pop(KEY) == ("My Nyx studio" if raw.get(KEY) == "My Nyx studio" else NEW)
        settings["translator_note"] = False
        assert client.post("/api/settings", json=settings).status_code == 200
        assert not stored(profile)["add_translator_note"]
        assert {k: v for k, v in stored(profile).items() if k == KEY} == raw
        before = profile.read_bytes()
        assert client.post("/api/settings", json={**settings, KEY: "X" * 501}).status_code == 400
        assert profile.read_bytes() == before
        for text in ("ترجمة الفريق", "Translated by Nyx Translator", ""):
            assert client.post("/api/settings", json={**settings, KEY: text}).status_code == 200
            assert stored(profile)[KEY] == text
        assert client.post("/api/settings", json={**settings, KEY: NEW}).status_code == 200
        assert KEY not in stored(profile)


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
def test_job_overrides_preserve_literal_labels(profile, monkeypatch, capsys, interface, override):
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
                          translator_note_text=override)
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
    expected = NEW if override is None or (interface == "gui" and override == "") else override
    doc = core.parse_subtitle_text(path.read_text(encoding="utf-8-sig"), ".srt")
    assert len(doc.units) == 2 + bool(expected)
    if expected:
        assert doc.units[0].original_text == r"{\an8}" + expected
    assert [unit.text for unit in doc.units[-2:]] == list(replies.values())
