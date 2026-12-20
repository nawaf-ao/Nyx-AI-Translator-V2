"""Synthetic save-only recovery through durable GUI and agent jobs."""
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AgentRequest
from nyx_ai_translator.agent.security import AgentPathPolicy
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService, JobRecord
from nyx_ai_translator.models import ProviderError
from nyx_ai_translator.storage import publication, recovery
from phase31_support import estimate_guard


DATA = "1\n00:00:00,000 --> 00:00:01,000\nإشارة\n".encode("utf-8-sig")


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    monkeypatch.delenv("NYX_AGENT_ALLOWED_ROOTS", raising=False)
    path = tmp_path / "media" / "sample.en.srt"
    path.parent.mkdir()
    path.write_bytes(b"1\n00:00:00,000 --> 00:00:01,000\nSignal\n")
    with estimate_guard():
        yield path


def _failure(path, lang, target, provider, cfg, *, trace, usage, extension=".srt", **kwargs):
    usage.record("openrouter", "synthetic", 1.0, {"usage": {"total_tokens": 23}})
    usage.record_retry(ProviderError("network", "synthetic"), 0)
    trace["publication_failure"] = {"completed_cues": 1}
    with recovery.completed(path, target, extension, DATA, cfg, core.config_dir):
        raise PermissionError(13, "synthetic publication failure")


def _failed(source, translator=_failure):
    jobs = GuiJobService(core.default_config, translator, db_path=core.config_dir() / "agent-jobs.sqlite3")
    try:
        spec = GuiJobSpec(input_path=str(source), provider="free")
        job = jobs.run_pending(jobs.submit(spec, enqueue=False).id)
        assert job.state == JobState.FAILED
        assert "publication_failure" not in jobs.prepare(spec, retry_of=job)._resume
        return job
    finally:
        jobs.shutdown()


def _app(translator):
    return create_app(config_loader=core.default_config, translator=translator,
                      job_db_path=core.config_dir() / "agent-jobs.sqlite3")


def test_failed_receipt_survives_restart_and_copy_never_runs_provider(source):
    first = _failed(source)
    second = _failed(source)
    receipt = first.public()["publication_failure"]
    operation = receipt["recovery_operation"]
    assert operation and receipt == {
        "reason": "publication-failed", "target": "ar", "completed_cues": 1,
        "source_verified": False, "validation_passed": True, "recovery_operation": operation,
    }
    forbidden = Mock(side_effect=AssertionError("unexpected translation"))
    agent = AgentService(config_loader=core.default_config, translator=forbidden)
    status, _ = agent.execute(AgentRequest("status", {"job_id": first.id}))
    assert status.result["job"]["publication_failure"] == receipt
    assert status.usage == first.usage
    assert status.usage["provider"] == "openrouter" and status.usage["model"] == "synthetic"
    assert status.usage["request_count"] == status.usage["retry_count"] == 1
    assert status.usage["total_tokens"] == 23 and status.usage["cost"] is None

    source.write_bytes(b"changed after the failure")
    endpoint = f"/api/jobs/{first.id}/recovery"
    payload = {"operation": operation}
    with TestClient(_app(forbidden), base_url="http://127.0.0.1") as client:
        assert client.get(endpoint).status_code == 403
        assert client.post(endpoint, json=payload).status_code == 403
        client.get("/")
        listing = client.get(endpoint).json()
        assert listing["source_verified"] is False and listing["operation_recorded"] is True
        assert [row["operation"] for row in listing["records"]] == [operation]
        assert client.post(f"/api/jobs/{second.id}/recovery", json=payload).status_code == 400
        for bad in ({}, {"operation": None}, {**payload, "source": str(source)},
                    {**payload, "destination": "relative.srt"}, {**payload, "destination": str(source)}):
            assert client.post(endpoint, json=bad).status_code == 400
        expected = source.with_name("sample.ar.srt")
        for created in (True, False):
            result = client.post(endpoint, json=payload)
            assert result.json() == {"created": created, "path": str(expected), "source_verified": False}
        assert expected.read_bytes() == DATA and source.read_bytes() == b"changed after the failure"
        assert client.get(f"/api/jobs/{first.id}").json() == first.public()
    forbidden.assert_not_called()


@pytest.mark.parametrize("kind", ["failed-output", "validation", "provider", "no-index"])
def test_unrelated_completed_work_never_becomes_recovery(source, kind):
    other = _failed(source)
    operation = other.public()["publication_failure"]["recovery_operation"]

    def fail(*args, **kwargs):
        if kind == "failed-output":
            _failure(*args, **kwargs, extension=".failed.srt")
        if kind == "validation":
            raise publication.ValidationFailure("Validation failed", source.with_suffix(".failed.srt"))
        if kind == "no-index":
            exc = OSError("publication failure")
            exc.validation_passed, exc.source_verified, exc.recovery_operation = True, False, None
            raise exc
        raise ProviderError("network", f"Translation publication failed. Operation {operation}")

    job = _failed(source, fail)
    if kind in {"failed-output", "validation"}:
        assert job.public()["publication_failure"]["reason"] == "validation-failed"
    if kind == "provider":
        assert "publication_failure" not in job.public()
    with TestClient(_app(fail), base_url="http://127.0.0.1") as client:
        client.get("/")
        endpoint = f"/api/jobs/{job.id}/recovery"
        assert client.get(endpoint).json()["records"] == []
        assert client.post(endpoint, json={"operation": operation}).status_code == 400


def test_recovery_respects_stored_and_current_roots(source, monkeypatch):
    with AgentPathPolicy.from_roots([source.parent]).active():
        job = _failed(source)
    payload = {"operation": job.public()["publication_failure"]["recovery_operation"]}
    endpoint = f"/api/jobs/{job.id}/recovery"
    outside = source.parent.parent / "outside.srt"
    inside = source.with_name("copy.srt")
    with TestClient(_app(_failure), base_url="http://127.0.0.1") as client:
        client.get("/")
        denied = client.post(endpoint, json={**payload, "destination": str(outside)})
        assert denied.status_code == 400 and str(outside) not in denied.text and not outside.exists()
        assert client.post(endpoint, json={**payload, "destination": str(inside)}).json()["created"]
        assert inside.read_bytes() == DATA
        monkeypatch.setenv("NYX_AGENT_ALLOWED_ROOTS", str(source.parent.parent / "different"))
        assert client.get(endpoint).status_code == 400
        assert client.post(endpoint, json=payload).status_code == 400


def test_legacy_candidates_require_selection_and_never_attach(source, tmp_path):
    _failed(source)  # Already associated with a different job.
    for target in ("ar", "fr", "ar"):
        with pytest.raises(OSError):
            with recovery.completed(source, target, ".srt", DATA, {}, core.config_dir):
                raise OSError("legacy failure")
    app = _app(_failure)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        jobs = app.state.nyx_runtime.jobs
        job = JobRecord("legacy", GuiJobSpec(input_path=str(source), provider="free"), JobState.FAILED)
        jobs.insert(job, launch=False)
        endpoint = "/api/jobs/legacy/recovery"
        listing = client.get(endpoint).json()
        assert listing["operation_recorded"] is False
        assert [item["target"] for item in listing["records"]] == ["ar", "ar"]
        destination = tmp_path / "another-folder.srt"
        selected = {"operation": listing["records"][1]["operation"], "destination": str(destination)}
        assert client.post(endpoint, json=selected).json()["created"]
        assert destination.read_bytes() == DATA
        assert jobs.refresh(job.id).public() == job.public()
