from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService

# Allow for slow worker scheduling and SQLite writes on shared CI runners.
WAIT_TIMEOUT = 15


def fixture(tmp_path: Path) -> Path:
    path = tmp_path / "durable.en.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    return path


def config() -> dict:
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(enabled=True, api_key="durable-secret", model="test-model")
    return cfg


def spec(path: Path, **changes) -> GuiJobSpec:
    values = {"input_path": str(path), "provider": "openrouter", "target_languages": ("ar",)}
    values.update(changes)
    return GuiJobSpec(**values)


def wait_state(service: GuiJobService, job_id: str, states: set[str], timeout: float = WAIT_TIMEOUT) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        job = service.get(job_id)
        current = job.public() if job else None
        if current and current["state"] in states:
            return current
        if time.monotonic() >= deadline:
            raise AssertionError(f"job {job_id} did not reach {states}: {current}")
        time.sleep(0.01)


def output_translator(path, _source, target, provider, cfg, **kwargs):
    kwargs["usage"].record(provider, cfg["providers"][provider]["model"], 0.01, {"usage": {"total_tokens": 11}})
    output = path.with_name(f"durable.{target}.srt")
    output.write_text("\ufeff1\n00:00:01,000 --> 00:00:02,000\nمرحبًا\n", encoding="utf-8")
    return output


def test_completed_job_history_events_usage_and_artifacts_survive_service_restart(tmp_path):
    db = tmp_path / "jobs.sqlite3"
    service = GuiJobService(config, output_translator, db_path=db)
    try:
        job = service.submit(spec(fixture(tmp_path), report_json=True))
        completed = wait_state(service, job.id, {"completed"})
        assert completed["usage"]["total_tokens"] == 11
    finally:
        service.shutdown()
    restored = GuiJobService(config, output_translator, db_path=db)
    try:
        job = restored.get(completed["id"]).public()
        assert job["state"] == "completed"
        assert Path(job["output_path"]).is_file()
        assert Path(job["report_path"]).is_file()
        assert job["events"][-1]["state"] == "completed"
        assert restored.list()[0].id == completed["id"]
        raw = db.read_bytes()
        assert b"durable-secret" not in raw
    finally:
        restored.shutdown()


def test_pause_waits_at_safe_boundary_then_continue_has_no_duplicate_usage(tmp_path):
    reached_provider = threading.Event()
    allow_boundary = threading.Event()
    entering_boundary = threading.Event()
    passed_boundary = threading.Event()

    def pausable(path, _source, target, provider, cfg, **kwargs):
        reached_provider.set()
        assert allow_boundary.wait(WAIT_TIMEOUT)
        entering_boundary.set()
        kwargs["progress"]("provider request 1 finished")
        passed_boundary.set()
        kwargs["usage"].record(provider, "test-model", 0.01, {"usage": {"total_tokens": 7}})
        return output_translator(path, _source, target, provider, cfg, **kwargs)

    service = GuiJobService(config, pausable, db_path=tmp_path / "pause.sqlite3")
    try:
        job = service.submit(spec(fixture(tmp_path)))
        assert reached_provider.wait(WAIT_TIMEOUT)
        paused = service.pause(job.id).public()
        assert paused["state"] == "paused"
        assert "current provider request" in paused["message"]
        allow_boundary.set()
        assert entering_boundary.wait(WAIT_TIMEOUT)
        assert not passed_boundary.wait(0.05)
        assert service.get(job.id).state.value == "paused"
        service.continue_job(job.id)
        completed = wait_state(service, job.id, {"completed"})
        assert completed["usage"]["request_count"] == 2
        assert completed["usage"]["total_tokens"] == 18
        assert [event["state"] for event in completed["events"]].count("completed") == 1
    finally:
        allow_boundary.set()
        service.shutdown()


def test_stop_after_current_request_is_terminal_without_output_promotion(tmp_path):
    reached = threading.Event()
    boundary = threading.Event()

    def stoppable(path, *_args, **kwargs):
        reached.set()
        assert boundary.wait(WAIT_TIMEOUT)
        kwargs["usage"].record("openrouter", "test-model", 0.01, {"usage": {"total_tokens": 7}})
        kwargs["progress"]("provider request finished")
        raise AssertionError("stop boundary should abort before output")

    service = GuiJobService(config, stoppable, db_path=tmp_path / "stop.sqlite3")
    try:
        job = service.submit(spec(fixture(tmp_path)))
        assert reached.wait(WAIT_TIMEOUT)
        stopping = service.stop(job.id).public()
        assert stopping["state"] == "stopping"
        assert "current provider request" in stopping["message"]
        boundary.set()
        stopped = wait_state(service, job.id, {"stopped"})
        assert stopped["output_path"] is None
        assert stopped["usage"]["request_count"] == 1
        assert stopped["usage"]["total_tokens"] == 7
        assert not (tmp_path / "durable.ar.srt").exists()
    finally:
        boundary.set()
        service.shutdown()


def test_second_gui_preserves_a_live_database_job(tmp_path):
    db = tmp_path / "recovery.sqlite3"
    reached = threading.Event()
    release = threading.Event()

    def blocked(path, _source, target, provider, cfg, **kwargs):
        reached.set()
        assert release.wait(WAIT_TIMEOUT)
        return output_translator(path, _source, target, provider, cfg, **kwargs)

    first = GuiJobService(config, blocked, db_path=db)
    second = None
    try:
        job = first.submit(spec(fixture(tmp_path), resume=True, checkpoint_dir=str(tmp_path / "checkpoints")))
        assert reached.wait(WAIT_TIMEOUT)
        second = GuiJobService(config, output_translator, db_path=db)
        recovered = second.get(job.id).public()
        assert recovered["state"] == "translating"
        with pytest.raises(ValueError):
            second.retry(job.id)
        release.set()
        completed = wait_state(second, job.id, {"completed"})
        assert completed["output_path"] == first.refresh(job.id).public()["output_path"]
    finally:
        release.set()
        first.shutdown()
        if second is not None:
            second.shutdown()


def test_corrupt_database_job_is_reported_without_hiding_valid_history(tmp_path):
    db = tmp_path / "corrupt-recovery.sqlite3"
    first = GuiJobService(config, output_translator, db_path=db)
    try:
        valid = first.submit(spec(fixture(tmp_path)))
        wait_state(first, valid.id, {"completed"})
        corrupt = first.submit(spec(fixture(tmp_path)))
        wait_state(first, corrupt.id, {"completed"})
    finally:
        first.shutdown()

    with sqlite3.connect(db) as connection:
        connection.execute(
            "UPDATE gui_jobs SET spec_json=? WHERE id=?",
            ("{not valid json", corrupt.id),
        )

    restored = GuiJobService(config, output_translator, db_path=db)
    try:
        assert restored.get(valid.id) is not None
        assert restored.get(corrupt.id) is None
        assert restored.recovery_warnings == [
            f"Skipped corrupt job record {corrupt.id}: JSONDecodeError"
        ]
    finally:
        restored.shutdown()


def test_schema_one_job_is_migrated_without_a_false_corruption_warning(tmp_path):
    db = tmp_path / "schema-one.sqlite3"
    first = GuiJobService(config, output_translator, db_path=db)
    try:
        job = first.submit(spec(fixture(tmp_path)))
        wait_state(first, job.id, {"completed"})
    finally:
        first.shutdown()

    with sqlite3.connect(db) as connection:
        payload = json.loads(connection.execute(
            "SELECT spec_json FROM gui_jobs WHERE id=?", (job.id,),
        ).fetchone()[0])
        payload["schema_version"] = 1
        payload.pop("selected_inputs")
        connection.execute(
            "UPDATE gui_jobs SET spec_json=? WHERE id=?",
            (json.dumps(payload), job.id),
        )

    restored = GuiJobService(config, output_translator, db_path=db)
    try:
        migrated = restored.get(job.id)
        assert migrated is not None
        assert migrated.spec.schema_version == 2
        assert migrated.spec.selected_inputs == ()
        assert restored.recovery_warnings == []
        with sqlite3.connect(db) as connection:
            saved = json.loads(connection.execute(
                "SELECT spec_json FROM gui_jobs WHERE id=?", (job.id,),
            ).fetchone()[0])
        assert saved["schema_version"] == 2
        assert saved["selected_inputs"] == []
    finally:
        restored.shutdown()


def test_illegal_control_transitions_are_rejected(tmp_path):
    service = GuiJobService(config, output_translator)
    try:
        job = service.submit(spec(fixture(tmp_path)))
        wait_state(service, job.id, {"completed"})
        with pytest.raises(ValueError, match="cannot pause"):
            service.pause(job.id)
        with pytest.raises(ValueError, match="cannot stop"):
            service.stop(job.id)
        with pytest.raises(ValueError, match="not paused"):
            service.continue_job(job.id)
    finally:
        service.shutdown()


def test_jobs_api_lists_and_controls_durable_records(tmp_path):
    db = tmp_path / "api.sqlite3"
    app = create_app(
        session_token="gate6", config_loader=config, translator=output_translator,
        job_db_path=db,
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/jobs").status_code == 403
        client.get("/")
        created = client.post("/api/jobs", json=spec(fixture(tmp_path)).as_dict()).json()
        deadline = time.monotonic() + WAIT_TIMEOUT
        while True:
            result = client.get(f"/api/jobs/{created['id']}").json()
            if result["state"] == "completed" or time.monotonic() >= deadline:
                break
            time.sleep(0.01)
        assert result["state"] == "completed", result
        listed = client.get("/api/jobs").json()["jobs"]
        assert listed[0]["id"] == created["id"]
        retried = client.post(f"/api/jobs/{created['id']}/retry", json={})
        assert retried.status_code == 200 and retried.json()["id"] != created["id"]
        assert client.post(f"/api/jobs/{created['id']}/pause", json={}).status_code == 400


def test_gate6_shell_exposes_jobs_and_safe_controls():
    app = create_app(session_token="gate6", config_loader=config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        text = client.get("/").text
    # Phase 26: Jobs is a table; row actions come from the script (one state action per row, the rest in Details).
    for label in ("Jobs", "Every translation you started", "jobStateFilter", "jobArchiveFilter", "Stop after this request"):
        assert label in text
    script = (Path(__file__).parents[1] / "nyx_ai_translator" / "gui" / "static" / "nyx.js").read_text(encoding="utf-8")
    assert "Stopping after the current provider request" not in script
    for action in ('jobButton(job, "retry"', 'jobButton(job, "pause"', 'jobButton(job, "continue"', 'jobButton(job, "stop"'):
        assert action in script
    assert 'data-job-action="${action}"' in script
