"""Durable estimates use a local state path, including across SQLite connections."""
import json
from pathlib import Path
import platform
import shutil
import time
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState, can_transition
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.storage import publication
from phase31_support import FIXTURES, cue_signature, estimate_guard, source_hash


@pytest.fixture
def source(tmp_path, monkeypatch):
    platform.system()  # Prewarm Windows platform discovery outside the process guard.
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "settings")
    monkeypatch.setattr(core, "provider_setup_status", lambda *_: pytest.fail("provider readiness"))
    path = tmp_path / "ten.srt"
    shutil.copyfile(FIXTURES / path.name, path)
    before = source_hash(path), cue_signature(path)
    yield path
    assert before == (source_hash(path), cue_signature(path))
    assert not (core.config_dir() / "agent-assisted.sqlite3").exists()


def _spec(source, **options):
    return GuiJobSpec(input_path=str(source), estimate_only=True, provider="agent:codex", **options)


def _states(job, *expected):
    data = job if isinstance(job, dict) else job.public()
    assert data["summary"]["estimate_only"] and data["output_path"] is None
    events = data["events"]
    actual = [event["state"] for event in events]
    assert actual == ["created", "queued", *expected]
    assert data["state"] == actual[-1]
    assert all(can_transition(a, b) for a, b in zip(actual, actual[1:]) if a != b)
    assert not {"translating", "waiting-agent", "paused"}.intersection(actual)
    assert all("starting translation" not in e["message"].lower() for e in events)
    return data


def _jobs(guard, db, **options):
    forbidden = Mock(side_effect=AssertionError("unexpected translation"))
    return guard.manage_jobs(GuiJobService(core.default_config, forbidden, db_path=db,
                                           folder_translator=forbidden, **options))


@pytest.mark.parametrize("suffix", ["srt", "ass", "ssa", "vtt"])
@pytest.mark.parametrize("targets", [("ar",), ("ar", "fr")])
def test_gui_estimate_events_and_report(source, tmp_path, suffix, targets):
    path = source.with_suffix("." + suffix)
    if path != source:
        shutil.copyfile(FIXTURES / path.name, path)
    before = source_hash(path), cue_signature(path)
    report_dir = tmp_path / "reports"
    forbidden = Mock(side_effect=AssertionError("unexpected translation"))
    with estimate_guard():
        app = create_app(config_loader=core.default_config, job_db_path=tmp_path / "gui.db",
                         translator=forbidden, folder_translator=forbidden)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            client.get("/")
            response = client.post("/api/jobs", json=_spec(
                path, target_languages=targets, full_review=True, review_provider="openrouter",
                reviewer_consent=True, fallback_providers=("openai",), glossary_analysis="ai",
                artifact_directory=str(report_dir), price_input_per_million=1, price_output_per_million=2,
            ).as_dict())
            assert response.status_code == 200
            url = "/api/jobs/" + response.json()["id"]
            deadline = time.monotonic() + 5
            while True:
                data = client.get(url).json()
                if data["state"] in {"failed", "completed"}:
                    break
                assert time.monotonic() < deadline
                time.sleep(0.01)
            _states(data, "scanning", "validating", "completed")
            assert Path(data["report_path"]).parent == report_dir
            report = client.get(url + "/artifacts/estimate").json()
            assert report == data["usage"]["estimate"]
            assert report["units"] == 10 and report["target_count"] == len(targets)
            # The translator, optional backup and OpenRouter reviewer have different billing bases.
            assert report["estimated_cost"] is report["estimated_cost_all_targets"] is None
            assert report["price_basis"]
            assert "full_review" in report
    forbidden.assert_not_called()
    assert before == (source_hash(path), cue_signature(path))


def test_queued_cancel_and_pause_refusal(source, tmp_path):
    with estimate_guard() as guard:
        service = _jobs(guard, tmp_path / "gui.db")
        job = service.submit(_spec(source), enqueue=False)
        for action in (service.pause, service.continue_job):
            with pytest.raises(ValueError, match="Estimates cannot"):
                action(job.id)
        _states(service.stop(job.id), "stopped")
        _states(service.run_pending(job.id), "stopped")
        assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize("error", [False, True])
def test_cross_process_cancel_during_scan_wins(source, tmp_path, monkeypatch, error):
    db = tmp_path / "jobs.db"
    with estimate_guard() as guard, AgentJobManager(
        db_path=db, config_loader=core.default_config, worker_launcher=lambda *_: None,
    ) as owner:
        job, _ = owner.start(_spec(source).as_dict(), idempotency_key="estimate")
        worker = _jobs(guard, db, recover_interrupted=False)
        original = core.estimate_file

        def scanning(*args, **kwargs):
            assert owner.get(job.id).state == JobState.SCANNING
            with pytest.raises(ValueError, match="cannot be paused"):
                owner.pause(job.id)
            owner.cancel(job.id)
            if error:
                raise ValueError("read interrupted")
            return original(*args, **kwargs)

        monkeypatch.setattr(core, "estimate_file", scanning)
        _states(worker.run_pending(job.id), "scanning", "stopping", "stopped")
        _states(owner.get(job.id), "scanning", "stopping", "stopped")
        assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize("fail", [False, True])
def test_publication_is_the_stop_cutoff(source, tmp_path, monkeypatch, fail):
    with estimate_guard() as guard:
        db = tmp_path / "jobs.db"
        worker = _jobs(guard, db)
        job = worker.submit(_spec(source), enqueue=False)
        controller = _jobs(guard, db, recover_interrupted=False)
        original = publication._publish_no_clobber
        reached = []

        def publish(stage, path):
            reached.append(path)
            assert controller.refresh(job.id).state == JobState.VALIDATING
            with pytest.raises(ValueError, match="finalized"):
                controller.stop(job.id)
            if fail:
                raise OSError("report publication failed")
            return original(stage, path)

        monkeypatch.setattr(publication, "_publish_no_clobber", publish)
        result = worker.run_pending(job.id)
        assert len(reached) == 1
        _states(result, "scanning", "validating", "failed" if fail else "completed")
        assert reached[0].exists() is not fail
        if fail:
            assert "publication failed" in result.error and result.report_path is None


def test_scan_failure_redacts_and_retry_revalidates(source, tmp_path, monkeypatch):
    secret = "fictional local test credential"
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = secret
    with estimate_guard() as guard:
        service = guard.manage_jobs(GuiJobService(lambda: cfg, db_path=tmp_path / "jobs.db"))
        job = service.submit(_spec(source), enqueue=False)
        monkeypatch.setattr(core, "estimate_file", Mock(side_effect=ValueError(secret)))
        failed = _states(service.run_pending(job.id), "scanning", "failed")
        assert secret not in json.dumps(failed)
        damaged = dict(job.spec.as_dict(), input_mode="folder", input_path=str(tmp_path))
        service._db.execute("UPDATE gui_jobs SET spec_json=? WHERE id=?", (json.dumps(damaged), job.id))
        service._db.commit()
        with pytest.raises(ValueError, match="folder estimate"):
            service.retry(job.id)
        with pytest.raises(ValueError, match="folder estimate"):
            service.retry_selected(job.id, [str(source)])


@pytest.mark.parametrize("stage", ["queued", "scanning", "validating"])
@pytest.mark.parametrize("agent", [False, True])
def test_recovery_is_local_and_never_resumes_translation(source, tmp_path, stage, agent):
    db = tmp_path / "jobs.db"
    with estimate_guard() as guard:
        service = _jobs(guard, db)
        job = service.submit(_spec(source), enqueue=False)
        if stage != "queued":
            service._update(job, JobState.SCANNING, "Scanning subtitle for estimate")
        if stage == "validating":
            service._update(job, JobState.VALIDATING, "Finalizing estimate report")
        service._db.execute("UPDATE gui_jobs SET created_at=0 WHERE id=?", (job.id,))
        service._db.commit()
        if agent:
            with AgentJobManager(db_path=db, config_loader=core.default_config) as manager:
                result = manager.get(job.id)
        else:
            result = _jobs(guard, db).get(job.id)
        expected = {"queued": ["stopped"], "scanning": ["scanning", "stopping", "stopped"],
                    "validating": ["scanning", "validating", "failed"]}
        _states(result, *expected[stage])
        assert not list(tmp_path.glob("*.json"))
