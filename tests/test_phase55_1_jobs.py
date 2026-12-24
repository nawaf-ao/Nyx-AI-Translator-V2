"""A refused Jobs write must not become visible or join the next successful commit."""
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
import sqlite3
from unittest.mock import Mock

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService, StaleJob
from nyx_ai_translator.storage import publication


@pytest.fixture
def spec(tmp_path):
    source = tmp_path / "example.srt"
    source.write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\nOne\n")
    return GuiJobSpec(input_path=str(source), provider="free", source_language="en",
                      target_languages=("fr",), report_json=False)


def translate(path, *args, usage, **kwargs):
    usage.record("free", None, 0)
    return publication.artifact("translated-output", path.with_suffix(".fr.srt"),
                                path.read_bytes().replace(b"One", b"Un"))


@pytest.fixture
def jobs(tmp_path):
    service = GuiJobService(core.default_config, translate, db_path=tmp_path / "jobs.db")
    try:
        service._db.execute("PRAGMA busy_timeout=50")
        yield service
    finally:
        service.shutdown()


@pytest.fixture
def peer(tmp_path):
    with closing(sqlite3.connect(tmp_path / "jobs.db", timeout=.1)) as connection:
        yield connection


@contextmanager
def busy(peer, stage):
    # A RESERVED writer blocks the statement. A reader permits it but blocks COMMIT.
    assert peer.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    peer.execute("BEGIN IMMEDIATE" if stage == "execute" else "BEGIN")
    peer.execute("SELECT count(*) FROM gui_jobs").fetchone()
    try:
        with pytest.raises(sqlite3.OperationalError) as error:
            yield
        assert error.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
    finally:
        peer.rollback()


@pytest.mark.parametrize("stage", ["execute", "commit"])
def test_refused_submission_never_appears(jobs, peer, spec, stage, monkeypatch):
    launch = Mock()
    monkeypatch.setattr(jobs, "_enqueue", launch)
    with busy(peer, stage):
        jobs.submit(spec, job_id="refused")
    launch.assert_not_called()
    assert not jobs._db.in_transaction
    assert jobs.lookup("refused") is None
    assert peer.execute("SELECT id FROM gui_jobs").fetchall() == []
    accepted = jobs.submit(spec, enqueue=False)
    assert peer.execute("SELECT id FROM gui_jobs").fetchall() == [(accepted.id,)]


@pytest.mark.parametrize("stage", ["execute", "commit"])
@pytest.mark.parametrize("operation", ["pause", "archive"])
def test_refused_change_does_not_dirty_cache_or_history(jobs, peer, spec, operation, stage):
    key = jobs.submit(spec, enqueue=False).id
    if operation == "archive":
        assert jobs.run_pending(key).state == JobState.COMPLETED
    original = jobs.get(key).public()
    with busy(peer, stage):
        getattr(jobs, operation)(key)
    assert [job.public() for job in jobs.list()] == [original]
    assert jobs.get(key).public() == original
    assert not jobs._db.in_transaction
    jobs.submit(spec, enqueue=False)
    assert peer.execute("SELECT state,archived FROM gui_jobs WHERE id=?", (key,)).fetchone() == (
        original["state"], 0)


def test_failed_agent_commit_releases_reservation(tmp_path, peer, spec):
    launch = Mock(return_value=-1)
    with AgentJobManager(db_path=tmp_path / "jobs.db", config_loader=core.default_config,
                         worker_launcher=launch) as manager:
        manager._db.execute("PRAGMA busy_timeout=50")
        with busy(peer, "commit"):
            manager.start(spec.as_dict(), idempotency_key="request")
        assert not manager._db.in_transaction
        launch.assert_not_called()
        assert peer.execute("SELECT * FROM agent_idempotency").fetchall() == []
        assert peer.execute("SELECT * FROM agent_workers").fetchall() == []
        assert peer.execute("SELECT * FROM gui_jobs").fetchall() == []
        job, reused = manager.start(spec.as_dict(), idempotency_key="request")
        assert not reused
        replay, reused = manager.start(spec.as_dict(), idempotency_key="request")
        assert reused and replay.id == job.id
        launch.assert_called_once()


def test_busy_checkpoint_after_dispatch_still_honors_stop(jobs, peer, spec, monkeypatch):
    key = jobs.submit(spec, enqueue=False).id
    pending = []

    def dispatch(*args, **kwargs):
        with busy(peer, "commit"):
            translate(*args, **kwargs)
        pending.append(jobs._db.in_transaction)
        jobs.stop(key)
        return publication.result().paths["translated-output"]

    translator = Mock(side_effect=dispatch)
    monkeypatch.setattr(jobs, "_translator", translator)
    final = jobs.run_pending(key)
    translator.assert_called_once()
    assert final.state == JobState.STOPPED and not final._owner
    assert final.usage["request_count"] == 1 and final.output_path.read_bytes().endswith(b"Un\n")
    assert pending == [False]


@pytest.mark.parametrize("pause", [False, True])
def test_list_tracks_worker_after_failed_checkpoint(jobs, peer, spec, monkeypatch, pause):
    key = jobs.submit(replace(spec, target_languages=("fr", "de")), enqueue=False).id
    calls, observed = [], []

    def dispatch(path, source, target, *args, usage, **kwargs):
        calls.append(target)
        if target == "de":
            usage.record("free", None, 0)
            return publication.artifact("translated-output", path.with_suffix(".de.srt"),
                                        path.read_bytes().replace(b"One", b"Eins"))
        peer.execute("BEGIN")
        peer.execute("SELECT id FROM gui_jobs").fetchall()
        try:
            return translate(path, usage=usage)
        except sqlite3.OperationalError as error:
            peer.rollback()
            observed.extend((error.sqlite_errorcode, jobs.list()[0].state))
            if pause:
                observed.extend((jobs.pause(key).state, jobs.continue_job(key).state))
            raise

    monkeypatch.setattr(jobs, "_translator", dispatch)
    # run_pending() would refresh the cache before the first post-completion list().
    jobs._run(key, Path(spec.input_path))
    current, = jobs.list()
    assert observed == [sqlite3.SQLITE_BUSY, JobState.TRANSLATING] + (
        [JobState.PAUSED, JobState.TRANSLATING] if pause else [])
    assert calls == ["fr", "de"]
    assert peer.execute("SELECT state, execution_owner FROM gui_jobs").fetchall() == [
        (JobState.COMPLETED_WITH_WARNINGS, None)]
    assert current.state == JobState.COMPLETED_WITH_WARNINGS and not current._owner
    assert current.usage["request_count"] == 2
    assert current.output_path.read_bytes().endswith(b"Un\n")
    assert Path(spec.input_path).with_suffix(".de.srt").read_bytes().endswith(b"Eins\n")


def test_failed_launch_and_failed_status_write_allow_explicit_stop(jobs, peer, spec, monkeypatch):
    # The queue entry was already committed. The launch and subsequent status write both fail.
    def refuse(job):
        peer.execute("BEGIN")
        peer.execute("SELECT id FROM gui_jobs").fetchall()
        raise RuntimeError("worker unavailable")

    monkeypatch.setattr(jobs, "_enqueue", refuse)
    with pytest.raises(sqlite3.OperationalError) as error:
        jobs.submit(spec, job_id="unlaunched")
    peer.rollback()
    assert error.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
    assert not jobs._db.in_transaction
    stale = jobs.get("unlaunched")
    assert stale.state == JobState.QUEUED
    stopped = jobs.stop(stale.id)
    assert stopped.state == JobState.STOPPED
    assert stale is not stopped and stale.state == JobState.QUEUED
    with pytest.raises(StaleJob):
        jobs._persist(stale)
    assert jobs.get(stale.id).state == JobState.STOPPED
