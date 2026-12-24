"""Gate 3. Synthetic crash boundaries, authority, retention and shared diagnostics."""
from contextlib import closing
import io
import json
import logging
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
from unittest.mock import Mock

import pytest

from nyx_ai_translator import core, diagnostics
from nyx_ai_translator.agent.exchange import AgentTranslationExchange
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.agent.security import AgentPathPolicy, AgentUnsafePathError
from nyx_ai_translator.gui.contracts import JobState
from nyx_ai_translator.pipeline import execution
from nyx_ai_translator.storage import publication
from phase31b_gate5_support import process_volume, root as root, sample
from test_phase31d_gate1 import gui, isolated as isolated, manager, spec, translate
from test_phase31d_gate2 import BASE, run_child


def _die(directory, job_id, mode):
    core.config_dir = lambda: directory / "config"

    def dispatch(path, source, target, *args, **kw):
        if mode == "failed":
            publication.artifact("failed-output", path.with_suffix(".failed.fr.srt"), path.read_bytes())
        else:
            output = translate(path, source, target, *args, **kw)
            if mode == "folder":
                publication.artifact("review", output.with_suffix(".review.csv"), b"id,text")
        os._exit(73)

    core.translate_input_file = dispatch
    gui(directory, dispatch, recover_interrupted=False).run_pending(job_id)


@pytest.mark.parametrize("mode", ["multi", "folder", "failed"])
@pytest.mark.slow
@process_volume
def test_death_inside_translator_after_publication(root, mode, monkeypatch):
    src = sample(root / "series")
    folder = mode == "folder"
    request = (spec(src.parent, input_mode="folder", run_dir=str(root / "runs"), target_languages=["fr"])
               if folder else spec(src, target_languages=["fr", "de"]))
    jobs = gui(root)
    job = jobs.submit(request, enqueue=False)
    jobs.shutdown()
    run_child(_die, root, job.id, mode, code=73)
    send = Mock(side_effect=translate)
    monkeypatch.setattr(core, "translate_input_file", send)
    for _ in range(2):
        jobs = gui(root, send)
        try:
            saved = jobs.refresh(job.id)
            assert saved.state == JobState.STOPPED and not send.called
            if mode == "failed":
                assert not saved.output_path and saved.artifacts["failed-output-1"].is_file()
                continue
            assert saved.output_path == src.with_suffix(".fr.srt")
            assert saved.usage["request_count"] == 1 and "saved" in saved.message
            if folder:
                with closing(sqlite3.connect(root / "runs/manifest.sqlite3")) as db:
                    assert sorted(db.execute("SELECT kind FROM artifacts")) == [("review",), ("translated-output",)]
                    assert db.execute("SELECT count(*) FROM events WHERE event='pipeline-trace'").fetchone() == (1,)
        finally:
            jobs.shutdown()
    if mode == "failed":
        return
    jobs = gui(root, send)
    try:
        retry = jobs.retry(job.id)
        jobs._executor.shutdown(wait=True)
        result = jobs.refresh(retry.id)
        assert result.output_path == saved.output_path and result.state.value.startswith("completed"), result.message
        assert [call.args[2] for call in send.call_args_list] == ([] if folder else ["de"])
    finally:
        jobs.shutdown()


def test_changed_report_never_served_or_adopted(root):
    src = sample(root)
    jobs = gui(root, translate)
    try:
        job = jobs.submit(spec(src, report_json=True), enqueue=False)
        done = jobs.run_pending(job.id)
        path = done.report_path
        data = json.loads(path.read_bytes())
        data["job_id"] = "someone-else"
        path.write_text(json.dumps(data), encoding="utf8")
        with pytest.raises(ValueError):
            AgentJobManager.read_report(done)
        assert jobs.artifact(job.id, "report") is None and path.is_file()
    finally:
        jobs.shutdown()


def test_event_parent_swap_at_exclusive_create(root, monkeypatch):
    parent = root / "authorized"
    parent.mkdir()
    previous = root / "original"
    output = parent / "events.jsonl"
    policy = AgentPathPolicy.from_roots([parent])
    original = io.open
    attempted = []

    def swap(name, mode="r", *a, **kw):
        if "x" in mode and Path(name) == output and not attempted:
            attempted.append(True)
            try:
                parent.rename(previous)
            except PermissionError:
                pass  # The pinned Windows parent must deny this rename.
            else:
                parent.mkdir()
        return original(name, mode, *a, **kw)

    monkeypatch.setattr(io, "open", swap)
    try:
        with policy.open_events(str(output)) as stream:
            stream.write("synthetic")
    except AgentUnsafePathError:
        pass
    assert attempted and not (previous.is_dir() and output.exists())


def _logs(base, barrier):
    handler = diagnostics.SharedRotatingFileHandler(base, maxBytes=80, backupCount=2, encoding="utf8", delay=True)
    original = handler._remember_append

    def widen(*args):
        time.sleep(0.012)
        return original(*args)

    handler._remember_append = widen
    try:
        for i in range(10):  # Two writers still cycle through both backup slots repeatedly.
            barrier.wait(timeout=20)
            handler.handle(logging.makeLogRecord({"msg": f"synthetic-event-{i:03}"}))
    finally:
        handler.close()


@pytest.mark.slow
@process_volume
def test_shared_rotation_stays_bounded(root):
    base = root / "nyx.log"
    foreign = root / "nyx.log.2"
    foreign.write_bytes(b"not ours")
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    children = [ctx.Process(target=_logs, args=(base, barrier)) for _ in range(2)]
    for child in children:
        child.start()
    for child in children:
        child.join(45)
    for child in children:
        assert child.exitcode == 0
    assert foreign.read_bytes() == b"not ours"
    assert len(list(root.glob("nyx.log.*"))) == 3
    assert b"synthetic-event-009" in base.read_bytes()


def test_invalid_retention_and_protected_worker(tmp_path):
    src = sample(tmp_path)
    with manager(tmp_path) as client:
        for name in ("expired", "active", "unverified", "recent", "valid"):
            client.start(spec(src).as_dict(), idempotency_key=name)
        db = client._db
        ids = dict(db.execute("SELECT idempotency_key,job_id FROM agent_idempotency"))
        for key, job_id in ids.items():
            owner = execution.identity() if key == "active" else "invalid" if key == "unverified" else None
            with db:
                db.execute("UPDATE gui_jobs SET execution_owner=?,updated_at=? WHERE id=?",
                           (owner, time.time() if key == "recent" else 1, job_id))
                if key != "valid":
                    db.execute("UPDATE gui_jobs SET spec_json=? WHERE id=?",
                               (json.dumps({"input_path": str(src), "overwrite": "false"}), job_id))
                db.execute("UPDATE agent_workers SET pid=0 WHERE job_id=?", (job_id,))
        db.commit()
    with manager(tmp_path) as client:
        db = client._db
        assert {r[0] for r in db.execute("SELECT id FROM gui_jobs")} == set(ids.values()) - {ids["expired"]}
        for table in ("agent_workers", "agent_idempotency"):
            assert not db.execute("SELECT 1 FROM " + table + " WHERE job_id=?", (ids["expired"],)).fetchone()
        assert not client.get(ids["recent"]).public()["runnable"]
    assert src.is_file()


@pytest.mark.parametrize("after", [False, True])
def test_estimate_association_is_atomic(root, monkeypatch, after):
    class PowerLoss(BaseException):
        pass

    src = sample(root)
    jobs = gui(root)
    original = jobs._persist

    def interrupt(job, **kwargs):
        if job.report_path and not after:
            raise PowerLoss
        original(job, **kwargs)
        if job.report_path:
            raise PowerLoss

    monkeypatch.setattr(jobs, "_persist", interrupt)
    try:
        key = jobs.submit(spec(src, estimate_only=True), enqueue=False).id
        with pytest.raises(PowerLoss):
            jobs.run_pending(key)
    finally:
        jobs.shutdown()
    report, = root.glob("*.nyx-estimate.json")
    data = report.read_bytes()
    monkeypatch.setattr(execution, "probe", lambda pid: (False, None))
    for _ in range(2):
        jobs = gui(root)
        try:
            job = jobs.refresh(key)
            assert job.state == (JobState.COMPLETED if after else JobState.FAILED)
            assert job.report_path == (report if after else None)
            assert list(root.glob("*.nyx-estimate*.json")) == [report] and report.read_bytes() == data
        finally:
            jobs.shutdown()
    if after:
        report.write_bytes(b"{}")
        with pytest.raises(ValueError, match="changed"):
            AgentJobManager.read_report(job)


def test_folder_report_persisted_before_manifest_registration(root, monkeypatch):
    class PowerLoss(BaseException):
        pass

    src = sample(root / "series")
    monkeypatch.setattr(core, "translate_input_file", translate)
    monkeypatch.setattr(core.BatchManifest, "add_run_artifact", Mock(side_effect=PowerLoss))
    jobs = gui(root)
    try:
        key = jobs.submit(spec(src.parent, input_mode="folder", report_json=True,
                               run_dir=str(root / "runs")), enqueue=False).id
        with pytest.raises(PowerLoss):
            jobs.run_pending(key)
    finally:
        jobs.shutdown()
    monkeypatch.setattr(execution, "probe", lambda pid: (False, None))
    report, = (root / "runs").glob("*.report.json")
    for _ in range(2):
        jobs = gui(root)
        try:
            job = jobs.refresh(key)
            assert job.state == JobState.STOPPED and job.output_path.is_file()
            assert jobs.artifact(key, "report") == report
            assert job.artifacts["batch-report"] == report
            assert list(report.parent.glob("*.report*.json")) == [report]
        finally:
            jobs.shutdown()


def test_read_only_repair_requires_intact_receipt(root):
    src = sample(root)
    jobs = gui(root, translate)
    try:
        job = jobs.submit(spec(src, report_json=True), enqueue=False)
        report = jobs.run_pending(job.id).report_path
        with jobs._db as db:
            db.execute("UPDATE gui_jobs SET artifacts_json='{',report_path=NULL WHERE id=?", (job.id,))
        damaged = jobs.lookup(job.id, refresh=True)
        assert not damaged.runnable and damaged.report_path == report
        assert jobs.artifact(job.id, "report") == report
        report.write_bytes(b"{}")
        assert jobs.artifact(job.id, "report") is None
        assert db.execute("SELECT artifacts_json,report_path FROM gui_jobs WHERE id=?", (job.id,)).fetchone() == ("{", None)
    finally:
        jobs.shutdown()


def test_optional_failure_after_saved_target_is_warning(root):
    src = sample(root)

    def optional_failure(*args, **kwargs):
        output = translate(*args, **kwargs)
        publication.artifact("review", output.with_suffix(".review.csv"), b"id,text")
        raise OSError("optional review unavailable")

    jobs = gui(root, optional_failure)
    try:
        job = jobs.submit(spec(src, review_csv=True), enqueue=False)
        result = jobs.run_pending(job.id)
        assert result.state == JobState.COMPLETED_WITH_WARNINGS
        assert result.output_path.is_file() and result.artifacts["review-ar"].is_file()
        assert "optional" in result.message.lower() and result.usage["request_count"] == 1
    finally:
        jobs.shutdown()


@pytest.mark.skipif(not BASE.is_dir(), reason="requires the orchestrator's exact cb95b3f export")
@pytest.mark.slow
def test_cb95b3f_workers_reservation_and_exchange(tmp_path):
    src = sample(tmp_path)
    work = tmp_path / "old"
    shutil.copytree(BASE / "nyx_ai_translator", work / "nyx_ai_translator", ignore=shutil.ignore_patterns("__pycache__"))
    old = """
import json, sys
from pathlib import Path
from nyx_ai_translator import core
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.agent.exchange import AgentTranslationExchange
from nyx_ai_translator.gui.contracts import GuiJobSpec
assert Path(core.__file__).resolve().is_relative_to(Path.cwd())
root = Path.cwd().parent
core.config_dir = lambda: root / "old-settings"
core.json_http = lambda *args, **kwargs: sys.exit(45)
spec = GuiJobSpec.from_mapping(json.loads(sys.argv[1]))
units = core.parse_subtitle_text(Path(spec.input_path).read_text(encoding="utf-8-sig"), ".srt").units
with AgentJobManager(db_path=root/"jobs.db", agent_exchange_db_path=root/"exchange.db",
                     config_loader=core.default_config, worker_launcher=lambda *_: int(sys.argv[2])) as manager:
    manager._reserve(spec, "uncertain")
    manager._jobs.submit(spec, job_id="gui", enqueue=False)
    manager.start(spec.as_dict(), idempotency_key="detached")
    with manager._db as db:
        db.execute("UPDATE gui_jobs SET state='translating'")
        db.execute("UPDATE gui_jobs SET spec_json=json_remove(spec_json,'$.rtl_inline_style_cleanup')")
    for name in ("pending", "submitted"):
        payload = dict(spec.as_dict(), provider="agent:claude")
        job = manager._jobs.submit(GuiJobSpec.from_mapping(payload), job_id=name, enqueue=False)
        with AgentTranslationExchange(root/"exchange.db") as exchange:
            batch = exchange.create_batch(job_id=name, units=units, source_language="en", target_language="ar", attempt=1)
            if name == "submitted":
                exchange.submit(job_id=name, batch_id=batch.batch_id, translations=dict(batch.units))
        with manager._db as db:
            db.execute("UPDATE gui_jobs SET state='waiting-agent' WHERE id=?", (name,))
"""
    payload = spec(src).durable_dict()
    assert "contributor_opt_in" not in payload
    # The old client omitted this option. Its stored job materialized off,
    # and replay must find that reservation even after the default changed.
    payload.pop("rtl_inline_style_cleanup")
    env = dict(os.environ, APPDATA=str(tmp_path / "old-settings"), PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring")
    subprocess.run([sys.executable, "-B", "-c", old, json.dumps(payload), str(os.getpid())],
                   cwd=work, env=env, check=True, timeout=45)
    jobs = gui(tmp_path)
    try:
        assert jobs.get("gui").state == JobState.STOPPED
    finally:
        jobs.shutdown()
    launched = []
    with manager(tmp_path, lambda _, key: launched.append(key) or -1) as client:
        detached, reused = client.start(payload, idempotency_key="detached")
        assert reused and detached.state == JobState.TRANSLATING
        assert detached.spec.rtl_inline_style_cleanup == "off"
        kept, reused = client.start(dict(payload, rtl_inline_style_cleanup="keep"), idempotency_key="detached")
        assert reused and kept.id == detached.id
        with pytest.raises(ValueError, match="prior outputs"):
            client.start(payload, idempotency_key="uncertain")
        assert not launched
        with AgentTranslationExchange(tmp_path / "exchange.db") as exchange:
            batch = exchange.next_batch("pending")
            assert len(batch.units) == 10
            exchange.submit(job_id="pending", batch_id=batch.batch_id, translations=dict(batch.units))
        for key in ("pending", "submitted"):
            assert client.get(key).state == JobState.WAITING_AGENT
            assert client.wake_agent_assisted(key)
            assert not client.wake_agent_assisted(key)
        assert launched == ["pending", "submitted"]


def test_history_limit_probes_only_eviction_candidates(tmp_path, monkeypatch):
    payload = json.dumps(spec(sample(tmp_path)).as_dict())
    now = time.time()
    with manager(tmp_path) as client:
        with client._db as db:
            db.executemany(
                "INSERT INTO gui_jobs(id,spec_json,state,message,error,usage_json,artifacts_json,events_json,"
                "created_at,updated_at) VALUES(?,?,'completed','','','{}','{}','[]',?,?)",
                ((str(i), payload, now, now + i) for i in range(1, 2004)),
            )
            db.executemany("INSERT INTO agent_workers VALUES (?,?,?)",
                           ((str(i), i, now) for i in range(1, 2004)))
        probe = Mock(side_effect=lambda pid: ({3: True, 2: None}.get(pid, False), None))
        monkeypatch.setattr(execution, "probe", probe)
        assert client._jobs.enforce_history_limit() == 1
        assert probe.call_count == 3
        assert [call.args[0] for call in probe.call_args_list] == [3, 2, 1]
        assert db.execute("SELECT count(*) FROM gui_jobs").fetchone() == (2002,)
        assert not db.execute("SELECT 1 FROM agent_workers WHERE pid=1").fetchone()


def test_rotation_lock_timeout_still_appends(root):
    base = root / "shared.log"
    handler = diagnostics.SharedRotatingFileHandler(base, maxBytes=12, backupCount=2, encoding="utf8", delay=True)
    try:
        handler.handle(logging.makeLogRecord({"msg": "first"}))
        with diagnostics.log_rotations.evidence(base, update=True) as book:
            prior = book.copy()
            handler.handle(logging.makeLogRecord({"msg": "during contention"}))
            assert base.read_text("utf8").splitlines() == ["first", "during contention"]
            assert not list(root.glob("shared.log.*"))
        with diagnostics.log_rotations.evidence(base) as book:
            assert book == prior
        handler.handle(logging.makeLogRecord({"msg": "after"}))
        assert base.read_text("utf8").splitlines() == ["after"]
        assert (root / "shared.log.1").read_text("utf8").splitlines() == ["first", "during contention"]
    finally:
        handler.close()
