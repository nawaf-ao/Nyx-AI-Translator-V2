"""Attribution belongs only to a single job and its locally saved subtitle."""
import asyncio
import copy
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import cli, core, diagnostics
from nyx_ai_translator.agent.contracts import AgentRequest
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.agent.mcp_server import build_server
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.storage import leases
from test_phase33_gate2 import fields, route as offline_route, rows

route = offline_route
OPENING = "0\n00:00:00,000 --> 00:00:03,000\n{\\an8}Translated by SubNyx"
REPLIES = {"The train is here.": "Le train est là.", "Where is my ticket?": "Où est mon billet ?"}
PERSON = "Samira"
SAVED = "Previous Studio"


@pytest.fixture
def source(tmp_path, route, monkeypatch):
    cfg, install, _ = route
    cfg["general"].update(add_translator_note=False, translator_note_text=SAVED)
    monkeypatch.setattr(core, "load_config", lambda: copy.deepcopy(cfg))
    monkeypatch.setattr(leases, "state_root", lambda **kw: tmp_path / "state")
    install(lambda req, n: rows([REPLIES[t] for t in fields(req)["text"]]))
    path = tmp_path / "train.en.srt"
    path.write_text("1\n00:00:04,000 --> 00:00:05,000\nThe train is here.\n\n"
                    "2\n00:00:05,000 --> 00:00:06,000\nWhere is my ticket?\n", encoding="utf-8")
    yield path
    diagnostics.close_diagnostics()


def _check_output(path, opening):
    body = path.read_text("utf-8-sig")
    expected = path.with_name("train.en.srt").read_text("utf-8")
    for text, reply in REPLIES.items():
        expected = expected.replace(text, reply)
    assert body == (opening + "\n\n" if opening else "") + expected


def test_cli_credit_scope_and_machine_output(source, route, capsys):
    _, _, calls = route
    args = ["--subtitle", str(source), "--provider", "deepl", "--from", "en", "--to", "fr", "--resume"]
    for options, expected in [
        (["--translator-note", "off"], ""),
        ([], OPENING),
        (["--translator-note-text", PERSON], OPENING + "\nContributor — " + PERSON),
        (["--translator-note", "auto"], OPENING),
        (["--translator-note-text", "Translated By Nyx-AI-Translator"], OPENING),
        (["--translator-note", "off", "--translator-note-text", "Translated by SubNyx"], ""),
    ]:
        assert cli.main([*args, *options]) == 0
        streams = capsys.readouterr()
        assert core.LEGACY_CREDIT_NOTICE in streams.err
        assert ("--translator-note-text" in streams.err) == ("--translator-note-text" in options)
        assert PERSON not in streams.err and SAVED not in streams.err
        output, = streams.out.splitlines()
        _check_output(Path(output), expected)
    assert [fields(req)["text"] for req in calls] == [list(REPLIES)]
    checkpoint, = source.parent.joinpath(".nyx-progress").glob("*.json")
    for name in (SAVED, PERSON):
        assert name not in checkpoint.read_text("utf-8") and name.encode() not in calls[0].data


@pytest.mark.parametrize("options", [
    ["--translator-note", "off", "--translator-note-text", PERSON],
    ["--translator-note-text", "Translated by SubNyx "],
    ["--translator-note-text", PERSON + "\n"], ["--translator-note-text", PERSON + "{\\i1}"],
])
def test_cli_rejects_invalid_credit_before_transport(source, route, capsys, options):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--subtitle", str(source), "--provider", "deepl", "--to", "fr", *options])
    streams = capsys.readouterr()
    assert exc.value.code == 2 and not streams.out and PERSON not in streams.err
    assert not route[2] and not list(source.parent.glob("*.fr*.srt"))


def test_stale_and_forged_jobs_rejected_without_dispatch(source, tmp_path):
    deny = Mock(side_effect=AssertionError("unexpected launch"))
    client = AgentService(
        config_loader=core.load_config, translator=deny, allowed_roots=[tmp_path],
        job_manager_factory=lambda: AgentJobManager(config_loader=core.load_config,
                                                    db_path=tmp_path / "agent.db", worker_launcher=deny),
    )
    server = build_server(lambda: client)
    app = create_app(config_loader=core.load_config, translator=deny, job_db_path=tmp_path / "gui.db")
    with TestClient(app, base_url="http://127.0.0.1") as browser:
        browser.get("/").raise_for_status()
        for values in (
            {"translator_note": "off"}, {"translator_note_text": PERSON},
            {"_credit_contributor": PERSON}, {"contributor_opt_in": "true", "translator_note_text": PERSON},
            {"contributor_opt_in": True, "translator_note_text": PERSON + "\u202e"},
            {"contributor_opt_in": True, "translator_note_text": "  "},
            {"contributor_opt_in": True, "translator_note_text": ["invalid"]},
        ):
            payload = dict(input_path=str(source), provider="deepl", target_languages=["fr"], **values)
            reply = browser.post("/api/jobs", json=payload)
            assert reply.status_code == 400 and PERSON not in reply.text
            response, code = client.execute(AgentRequest("translate", payload))
            assert code == 2 and PERSON not in response.error.message
            _, result = asyncio.run(server.call_tool("nyx_start_translation", {"job": payload}))
            assert result["error"]["code"] == "invalid_input" and PERSON not in json.dumps(result)
        assert not app.state.nyx_runtime.jobs.list()
    deny.assert_not_called()


@pytest.mark.parametrize("legacy", [False, True])
def test_durable_queue_retry_and_run_again(source, tmp_path, route, monkeypatch, legacy):
    database = tmp_path / "jobs.sqlite3"
    spec = GuiJobSpec(input_path=str(source), provider="deepl", source_language="en",
                      target_languages=("fr",), resume=True, translator_note="off" if legacy else "on",
                      translator_note_text=PERSON, contributor_opt_in=not legacy, report_json=True)
    jobs = GuiJobService(core.load_config, db_path=database)
    try:
        queued = jobs.submit(spec, enqueue=False)
        if legacy:
            assert "contributor_opt_in" not in json.loads(queued._stored_spec)
    finally:
        jobs.shutdown()
    jobs = GuiJobService(core.load_config, db_path=database, recover_interrupted=False)
    try:
        done = jobs.run_pending(queued.id)
        assert done.state == JobState.COMPLETED, done.error
        _check_output(done.output_path, OPENING if legacy else OPENING + "\nContributor — " + PERSON)
        assert len(route[2]) == 1 and fields(route[2][0])["text"] == list(REPLIES)
        assert PERSON not in done.report_path.read_text("utf-8") + json.dumps(done.public())
        retry = GuiJobSpec.from_mapping(jobs.retry_payload(done))
        assert retry.contributor_opt_in is not legacy and retry.translator_note_text == PERSON
        monkeypatch.setattr(jobs, "_enqueue", lambda job: None)
        new = jobs.run_again(done.id)
        assert not new.spec.contributor_opt_in and new.spec.translator_note_text is None
        assert new.spec.translator_note == "auto"
    finally:
        jobs.shutdown()


def test_rollback_values_stay_local_and_runtime_flags_cannot_be_imported(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    cfg = core.default_config()
    transfer = core.export_transferable_settings(cfg)
    transfer["general"].update(add_translator_note=False, translator_note_text=SAVED)
    imported = core.import_transferable_settings(transfer, cfg)
    assert core.has_legacy_credit(imported)
    run = core.with_run_credit(imported, contributor=PERSON)
    assert core.credits.export_credit(run["general"]) == (True, "Translated by SubNyx\nContributor — " + PERSON)
    core.save_config(run)
    saved = json.loads(core.config_path().read_text("utf-8"))["general"]
    assert saved["add_translator_note"] is False and saved["translator_note_text"] == SAVED
    assert "_credit_contributor" not in saved and PERSON not in json.dumps(saved)
    assert SAVED not in json.dumps(core.export_transferable_settings(imported))
    for key, value in (("_credit_contributor", PERSON), ("contributor_opt_in", True)):
        transfer["general"][key] = value
        with pytest.raises(ValueError, match="single job"):
            core.import_transferable_settings(transfer, cfg)
        transfer["general"].pop(key)
