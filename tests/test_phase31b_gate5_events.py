"""Late destinations and persisted event streams must stay disjoint."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.agent.cli import _check_event_output, AgentAction, AgentUnsafePathError
from nyx_ai_translator.agent.security import AgentPathPolicy, AgentPathNotAllowedError, validate_artifact_kind
from nyx_ai_translator.agent.service import _artifact
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService, JobState
from nyx_ai_translator.storage import publication
from phase31_support import estimate_guard
from phase31b_gate5_support import root as root, sample
from phase31b_support import translate_ten


def test_numbered_stream_protected_even_when_missing(root):
    source = sample(root)
    (root / "episode.fr.srt").write_bytes(b"first")
    stream = root / "episode.fr.2.srt"
    with publication.event_stream(stream):
        assert translate_ten(source).name == "episode.fr.3.srt"
    assert not stream.exists()
    occupied = root / "episode.fr.4.srt"
    occupied.write_bytes(b"events")
    with publication.event_stream(occupied):
        assert publication.artifact("review", occupied, b"sample") != occupied
        with pytest.raises(ValueError):
            publication.artifact("review", occupied, b"sample", generated=False)
    assert occupied.read_bytes() == b"events"


def test_cli_explicit_shared_destinations_before_work(root, monkeypatch, capsys):
    source = sample(root)
    with estimate_guard(), monkeypatch.context() as patch:
        patch.setattr(core, "load_config", core.default_config)
        patch.setattr(core, "configure_diagnostics", lambda *a, **kw: None)
        for option, path, output in [
            ("--subtitle", source, "--review-csv"),
            ("--folder", source.parent, "--report-json"),
        ]:
            assert core.main([option, str(path), "--from", "en", "--to", "ar", "--targets", "fr",
                              "--provider", "free", output, str(root / "single.csv")]) == 1
            assert "Multiple targets" in capsys.readouterr().err
    assert not (root / "single.csv").exists()


def test_early_manifest_and_glossary_checks(root):
    source = sample(root)
    payload = {"input_path": str(source), "target_languages": ["fr"]}
    with pytest.raises(AgentUnsafePathError):
        _check_event_output(root / "episode.fr.glossary.json", AgentAction.START, payload)
    folder = {"input_mode": "folder", "input_path": str(root)}
    with pytest.raises(AgentUnsafePathError):
        _check_event_output(root / ".nyx-runs/manifest.sqlite3-wal", AgentAction.START, folder)
    _check_event_output(root / "events.jsonl", AgentAction.START, folder)


def test_detached_worker_carries_event_reservation(root, tmp_path):
    source = sample(root)
    database = tmp_path / "queue.db"
    requested = root / "episode.en.ar.review.csv"
    requested.write_bytes(b"earlier evidence")
    stream = requested.with_suffix(".2.csv")

    def translator(path, *args, **kwargs):
        assert publication.current_event() == stream
        publication.artifact("review", kwargs["review_csv"], b"csv")
        return publication.artifact("translated-output", root / "out.ar.srt", path.read_bytes())

    with estimate_guard() as guard:
        submit = guard.manage_jobs(GuiJobService(core.default_config, db_path=database))
        with publication.event_stream(stream):
            job = submit.submit(GuiJobSpec(input_path=str(source), provider="free",
                                           artifact_directory=str(root), review_csv=True), enqueue=False)
        worker = guard.manage_jobs(GuiJobService(core.default_config, translator=translator,
                                               db_path=database, recover_interrupted=False))
        result = worker.run_pending(job.id)
        assert result.state == JobState.COMPLETED, result.message
        assert result.artifacts["review-ar"] == requested.with_suffix(".3.csv")
        assert not stream.exists() and requested.read_bytes() == b"earlier evidence"
        assert publication.current_event() is None


def test_agent_kinds_and_roots(root):
    allowed = root / "allowed"
    allowed.mkdir()
    policy = AgentPathPolicy.from_roots([allowed])
    path = publication.json_artifact("glossary", allowed / "terms.json", [])
    assert _artifact("glossary-ar", path, policy).path == str(path)
    with pytest.raises(AgentPathNotAllowedError):
        _artifact("review-ar", sample(root), policy)
    with pytest.raises(ValueError):
        validate_artifact_kind("glossary-../ar")


def test_export_routes_do_not_replace(root, tmp_path):
    app = create_app(session_token="test", config_loader=core.default_config,
                     job_db_path=tmp_path / "jobs.sqlite3", series_root=tmp_path / "series")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        for route, data in [
            ("review/presets/save", {"path": str(root / "preset.json"), "preset": {
                "name": "sample", "version": 1,
                "rules": [{"find": "word", "replacement": "term", "whole_word": True}]}}),
            ("series/glossary/export", {"source": "en", "target": "ar",
                                        "show": "Synthetic", "path": str(root / "terms-export.json")}),
            ("settings/export", {"path": str(root / "settings-export.json")}),
            ("series/cast/export", {"show": "Synthetic", "path": str(root / "cast.json")}),
            ("season-terms/export", {"out": str(root / "terms.json"), "entries": [
                {"source_term": "Beacon", "target_term": "منارة", "episodes": 2, "occurrences": 3}]}),
        ]:
            path = Path(data.get("path") or data["out"])
            first = client.post("/api/" + route, json=data)
            assert first.status_code == 200, first.text
            path.write_bytes(b"edited")
            assert client.post("/api/" + route, json=data).status_code == 400
            assert path.read_bytes() == b"edited"
