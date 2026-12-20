"""Gate 1 ownership races. Disposable local and real repository-drive histories only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import multiprocessing as mp
import os
import sqlite3
from threading import Barrier, Event
from unittest.mock import Mock
from urllib.error import URLError

import pytest

from nyx_ai_translator import core, credentials
from nyx_ai_translator.agent.exchange import AgentExchangePending, AgentTranslationExchange
from nyx_ai_translator.agent.jobs import AgentJobManager
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GuiJobService, JobStopped
from nyx_ai_translator.models import ProviderError
from nyx_ai_translator.pipeline import control, execution, scheduler
from nyx_ai_translator.providers import http
from nyx_ai_translator.providers.fallback import route_with_fallback
from nyx_ai_translator.storage import publication
from phase31b_gate5_support import process_volume, root as root, sample
from test_phase14_gate1_credentials import FakeStore
from test_phase31d_gate0 import folder_translate


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(core, "load_config", core.default_config)
    monkeypatch.setattr(credentials, "default_store", FakeStore)
    monkeypatch.setattr(credentials, "_SESSION_CREDENTIALS", {})
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: pytest.fail("unexpected transport"))


def spec(src, **options):
    return GuiJobSpec.from_mapping(dict({"input_path": str(src), "provider": "free",
                                         "target_languages": ["ar"], "report_json": False}, **options))


def manager(directory, launch=lambda *_: -1):
    return AgentJobManager(db_path=directory / "jobs.db", config_loader=core.default_config,
                           agent_exchange_db_path=directory / "exchange.db", worker_launcher=launch)


def gui(directory, translator=None, **options):
    return GuiJobService(core.default_config, db_path=directory / "jobs.db",
                         agent_exchange_db_path=directory / "exchange.db",
                         translator=translator or Mock(side_effect=AssertionError("unexpected dispatch")), **options)


def translate(path, source, target, *args, usage, **kw):
    usage.record("free", None, 0)
    return publication.artifact("translated-output", path.with_suffix(f".{target}.srt"), path.read_bytes())


def _child(pipe):
    core.load_config = core.default_config

    def dispatch(*args, **kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            pipe.send(("entered", calls))
            assert pipe.poll(30) and pipe.recv() == "release"
        return translate(*args, **kw)

    # Reuse interpreter startup only. Every case has its own worker service and database.
    while pipe.poll(30):
        directory, job_id = pipe.recv()
        core.config_dir = lambda: directory / "config"
        calls = 0
        jobs = gui(directory, dispatch, recover_interrupted=False)
        try:
            jobs.run_pending(job_id)
        finally:
            jobs.shutdown()
        pipe.send(("finished", calls))


@pytest.mark.slow
@process_volume
def test_process_ownership(root):
    ctx = mp.get_context("spawn")
    parent, worker = ctx.Pipe()
    child = ctx.Process(target=_child, args=(worker,))
    child.start()
    worker.close()
    try:
        for mode in ("startup", "duplicate", "stop", "death"):
            directory = root / mode
            src = sample(directory)
            db = gui(directory)
            try:
                job = db.submit(spec(src, target_languages=["ar", "fr"]), enqueue=False)
            finally:
                db.shutdown()
            parent.send((directory, job.id))
            assert parent.poll(20) and parent.recv() == ("entered", 1), mode
            if mode == "death":
                child.terminate()
                child.join(10)
                assert not child.is_alive()
            observer = gui(directory, recover_interrupted=mode in {"startup", "death"})
            try:
                if mode == "startup":
                    assert observer.refresh(job.id).state == JobState.TRANSLATING
                    with pytest.raises(ValueError):
                        observer.retry(job.id)
                elif mode == "duplicate":
                    with observer._db:
                        observer._db.execute("UPDATE gui_jobs SET state='queued' WHERE id=?", (job.id,))
                    with pytest.raises(ValueError):
                        observer.run_pending(job.id)
                    with observer._db:
                        observer._db.execute("UPDATE gui_jobs SET state='translating' WHERE id=?", (job.id,))
                elif mode == "stop":
                    observer.stop(job.id)
                else:
                    assert observer.refresh(job.id).state == JobState.STOPPED
                    observer._translator.assert_not_called()
                    return
                parent.send("release")
                assert parent.poll(20) and parent.recv() == ("finished", 1 if mode == "stop" else 2), mode
                final = observer.refresh(job.id)
                if mode == "stop":
                    assert final.state == JobState.STOPPED
                    assert final.output_path.read_bytes() == src.read_bytes()
                    assert "already saved" in final.message and not list(directory.glob("*.fr.srt"))
                else:
                    assert final.state == JobState.COMPLETED
            finally:
                observer.shutdown()
    finally:
        parent.close()
        if child.is_alive():
            child.terminate()
        child.join(10)


def _race_start(directory, payload, gate, results):
    core.config_dir = lambda: directory / "config"
    with manager(directory) as jobs:
        gate.wait(15)
        job, reused = jobs.start(payload, idempotency_key="race")
        results.put((job.id, reused))


@pytest.mark.slow
@process_volume
def test_two_processes_start_one_job(root):
    request = spec(sample(root)).as_dict()
    ctx = mp.get_context("spawn")
    gate, results = ctx.Barrier(2), ctx.Queue()
    children = [ctx.Process(target=_race_start, args=(root, request, gate, results)) for _ in range(2)]
    for child in children:
        child.start()
    for child in children:
        child.join(25)
        assert child.exitcode == 0
    rows = sorted(results.get(timeout=3) for _ in children)
    assert rows == [(rows[0][0], False), (rows[0][0], True)]
    with manager(root) as jobs:
        assert jobs._db.execute("SELECT count(*) FROM gui_jobs").fetchone() == (1,)


def _crash_before_insert(directory, payload):
    core.config_dir = lambda: directory / "config"
    with manager(directory) as jobs:
        jobs._jobs._persist = lambda *a, **kw: os._exit(23)
        jobs.start(payload, idempotency_key="crash")


@pytest.mark.slow
@process_volume
def test_reservation_rolls_back_on_process_death(root):
    payload = spec(sample(root)).as_dict()
    child = mp.get_context("spawn").Process(target=_crash_before_insert, args=(root, payload))
    child.start()
    child.join(20)
    assert child.exitcode == 23
    with manager(root) as jobs:
        assert jobs._db.execute("SELECT * FROM agent_idempotency").fetchall() == []
        assert not jobs.start(payload, idempotency_key="crash")[1]


def test_retry_key_binds_operation_and_parent(tmp_path):
    request = spec(sample(tmp_path), resume=True).as_dict()
    with manager(tmp_path) as jobs:
        first, _ = jobs.start(request, idempotency_key="start")
        second, _ = jobs.start(request, idempotency_key=None)
        with jobs._db:
            jobs._db.execute("UPDATE gui_jobs SET state='failed'")
        retry, reused = jobs.retry(first.id, idempotency_key="retry")
        assert not reused and jobs.retry(first.id, idempotency_key="retry")[0].id == retry.id
        with pytest.raises(ValueError, match="idempotency"):
            jobs.retry(second.id, idempotency_key="retry")
        with pytest.raises(ValueError, match="idempotency"):
            jobs.retry(first.id, idempotency_key="start")


def test_age_never_overrides_live_process(tmp_path):
    with manager(tmp_path, lambda *_: os.getpid()) as jobs:
        job, _ = jobs.start(spec(sample(tmp_path)).as_dict(), idempotency_key=None)
        with jobs._db:
            jobs._db.execute("UPDATE agent_workers SET launched_at=0")
            jobs._db.execute("UPDATE gui_jobs SET created_at=0")
        assert jobs.get(job.id).state == JobState.QUEUED


@pytest.mark.parametrize("estimate", [True, False])
def test_launch_failure_recorded(tmp_path, estimate):
    with manager(tmp_path, Mock(side_effect=OSError("launch refused"))) as jobs:
        request = spec(sample(tmp_path), estimate_only=estimate, estimate_cost=estimate)
        with pytest.raises(OSError):
            jobs.start(request.as_dict(), idempotency_key="launch")
        original, reused = jobs.start(request.as_dict(), idempotency_key="launch")
        assert reused and original.state == JobState.FAILED and "launch" in original.error


def test_stale_writer_cannot_restore_terminal_job(tmp_path):
    first, second = gui(tmp_path), gui(tmp_path, recover_interrupted=False)
    try:
        job = first.submit(spec(sample(tmp_path)), enqueue=False)
        stale = second.refresh(job.id)
        first._update(job, JobState.STOPPED, "cancelled")
        with pytest.raises(ValueError):
            second._update(stale, JobState.COMPLETED, "late")
        assert first.refresh(job.id).state == JobState.STOPPED
    finally:
        first.shutdown()
        second.shutdown()


def test_active_exchange_retains_submitted_and_consumed(tmp_path):
    units = core.parse_subtitle_text(sample(tmp_path).read_text(encoding="utf-8-sig"), ".srt").units
    with AgentTranslationExchange(tmp_path / "exchange.db") as ex:
        ex.register_job("job")
        for attempt in range(1, 4):
            b = ex.create_batch(job_id="job", units=units, source_language="en", target_language="ar", attempt=attempt)
            if attempt < 3:
                ex.submit(job_id="job", batch_id=b.batch_id, translations=dict(b.units))
            if attempt == 1:
                ex.wait_for_submission(b.batch_id)
        ex._db.execute("UPDATE agent_translation_batches SET updated_at=0")
        assert ex.cleanup_stale() == 0


@pytest.mark.parametrize("signal", [JobStopped, AgentExchangePending])
def test_optional_shortening_propagates_controls(tmp_path, monkeypatch, signal):
    doc = core.parse_subtitle_text(sample(tmp_path).read_text(encoding="utf-8-sig"), ".srt")
    monkeypatch.setattr("nyx_ai_translator.pipeline.style_profile.needs_shortening", lambda *a: True)
    monkeypatch.setattr(core, "translate_chunk", Mock(side_effect=signal("control")))
    with pytest.raises(signal):
        core.shorten_long_dialogue(doc, {u.id: "long draft" for u in doc.units}, "en", "ar",
                                   "agent:codex", core.default_config())


def test_no_agent_backup_before_primary(tmp_path):
    primary = Mock(return_value={})
    with pytest.raises(ValueError, match="backup"):
        route_with_fallback("free", ["agent:codex"], {"free": primary})
    primary.assert_not_called()
    jobs = gui(tmp_path)
    try:
        with pytest.raises(ValueError, match="backup"):
            jobs.submit(spec(sample(tmp_path), fallback_providers=["agent:claude"]), enqueue=False)
    finally:
        jobs.shutdown()


@pytest.mark.parametrize("failure", ["read", "write", "stop", "provider"])
def test_accounting_failure_does_not_replace_outcome(root, monkeypatch, failure):
    src = sample(root / "in")
    jobs = gui(root)
    original = core.BatchManifest.add_event
    connect = sqlite3.connect

    def event(self, job_id, level, name, *args, **kw):
        if name == "pipeline-trace" and failure != "read":
            raise sqlite3.OperationalError("trace unavailable")
        return original(self, job_id, level, name, *args, **kw)

    def open_readonly(path, *args, **kw):
        if failure == "read" and str(path).endswith("manifest.sqlite3?mode=ro"):
            raise sqlite3.OperationalError("manifest unavailable")
        return connect(path, *args, **kw)

    def dispatch(*args, **kw):
        if failure in {"stop", "provider"}:
            kw["usage"].record("free", None, 0)
            raise JobStopped("stop") if failure == "stop" else ProviderError("authentication", "refused")
        return folder_translate(*args, **kw)

    monkeypatch.setattr(core.BatchManifest, "add_event", event)
    monkeypatch.setattr(sqlite3, "connect", open_readonly)
    monkeypatch.setattr(core, "translate_input_file", dispatch)
    try:
        job = jobs.run_pending(jobs.submit(spec(src.parent, input_mode="folder", selected_inputs=[str(src)]),
                                           enqueue=False).id)
        if failure == "stop":
            assert job.state == JobState.STOPPED
        elif failure == "provider":
            assert job.events[-1].get("error_category") == "authentication"
        else:
            assert job.state == JobState.COMPLETED_WITH_WARNINGS and job.output_path.is_file()
            assert "usage" in job.message.lower()
    finally:
        jobs.shutdown()


def test_launch_before_pid_binding_and_wrong_token(root):
    payload = spec(sample(root)).as_dict()
    calls = Mock(side_effect=translate)

    def delayed(db, job_id):
        with manager(root) as observer:
            with observer._db:
                observer._db.execute("UPDATE gui_jobs SET created_at=0")
            pending, reused = observer.start(payload, idempotency_key="delay")
            assert reused and pending.state == JobState.QUEUED
            worker = gui(root, calls, recover_interrupted=False)
            try:
                with pytest.raises(ValueError, match="claim"):
                    worker.run_pending(job_id, token="stale")
                worker.run_pending(job_id, token=json.loads(pending._owner)["token"])
            finally:
                worker.shutdown()
        return os.getpid()

    with manager(root, delayed) as jobs:
        job, _ = jobs.start(payload, idempotency_key="delay")
        done = jobs.get(job.id)
        assert done.state == JobState.COMPLETED and not done._owner
        assert calls.call_count == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows process inspection")
def test_denied_openprocess_does_not_prove_exit(monkeypatch):
    import ctypes

    kernel = Mock()
    kernel.OpenProcess.return_value = 0
    kernel.K32EnumProcesses.return_value = 0
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: kernel)
    assert execution.probe(os.getpid()) == (None, None)


def test_denied_inspection_revoke_and_recover_on_pid_reuse(root, monkeypatch):
    with manager(root, lambda *_: os.getpid()) as jobs:
        original, _ = jobs.start(spec(sample(root)).as_dict(), idempotency_key="unknown")
        owner = json.loads(jobs.get(original.id)._owner)
        monkeypatch.setattr(execution, "probe", lambda pid: (None, None))
        assert "Cannot verify" in jobs.get(original.id).message
        stopped = jobs.cancel(original.id)
        assert stopped.state == JobState.STOPPED and "already sent" in stopped.message
        with pytest.raises(ValueError, match="restart"):
            jobs.retry(original.id, idempotency_key="later")
        if owner["birth"] is not None:
            monkeypatch.setattr(execution, "probe", lambda pid: (True, owner["birth"] + 1))
        else:
            monkeypatch.setattr(execution, "probe", lambda pid: (False, None))
        retried, reused = jobs.retry(original.id, idempotency_key="later")
        assert not reused and retried.id != original.id


@pytest.mark.parametrize("moment", ["paused", "revoked", "saved", "retry"])
def test_stop_at_request_boundaries(root, monkeypatch, moment):
    source = sample(root)
    first = gui(root, recover_interrupted=False)
    transport = Mock(side_effect=URLError(TimeoutError()))  # Connection setup, eligible for retry.
    monkeypatch.setattr(http, "open_provider_request", transport)

    def dispatch(*args, **kw):
        if moment == "retry":
            http.json_http("https://invalid.invalid", {}, sleeper=lambda _: first.stop(job.id))
        if moment == "saved":
            path = translate(*args, **kw)
            first.stop(job.id)
            return path
        if moment == "paused":
            first.pause(job.id)
        else:
            monkeypatch.setattr(execution, "probe", lambda pid: (None, None))
        first.stop(job.id)
        return translate(*args, **kw)

    calls = Mock(side_effect=dispatch)
    worker = gui(root, calls, recover_interrupted=False)
    try:
        job = first.submit(spec(source, target_languages=["ar", "fr"]), enqueue=False)
        final = worker.run_pending(job.id)
        assert final.state == JobState.STOPPED and calls.call_count == 1
        assert not final._owner
        assert transport.call_count == int(moment == "retry")
        if moment in {"saved", "paused"}:
            assert final.output_path.read_bytes() == source.read_bytes()
            assert "already saved" in final.message and final.usage["request_count"] == 1
        else:
            assert not source.with_suffix(".ar.srt").exists()
    finally:
        worker.shutdown()
        first.shutdown()


def test_accepted_wave_checkpoint_precedes_stopping_progress(tmp_path, monkeypatch):
    units = core.parse_subtitle_text(sample(tmp_path).read_text(encoding="utf-8-sig"), ".srt").units
    monkeypatch.setattr(scheduler, "request_batches", lambda *a, **kw: [units[:5], units[5:]])
    saved = []
    entered = Barrier(2)
    checks = Mock()

    def dispatch(chunk, *args, **kwargs):
        control.checkpoint()
        entered.wait(5)
        return {u.id: u.text for u in chunk}

    def progress(message):
        if "completed chunk" in message:
            raise JobStopped("stopped")

    with control.controlled(checks), pytest.raises(JobStopped):
        scheduler.translate_units(units, "en", "ar", "free", core.default_config(), parallel=2, context_mode="none",
                                  translate_adaptive=dispatch, progress=progress, checkpoint_callback=saved.append)
    assert checks.call_count >= 2 and set(saved[-1]) == {u.id for u in units}


@pytest.mark.parametrize("early", [True, False])
def test_submission_and_parking_have_one_winner(root, early):
    source = sample(root)
    units = core.parse_subtitle_text(source.read_text(encoding="utf-8-sig"), ".srt").units
    launch = Mock(return_value=-1)
    gate = Barrier(2)

    def respond(batch):
        with manager(root, launch) as jobs, AgentTranslationExchange(root / "exchange.db") as exchange:
            gate.wait(10)
            exchange.submit(job_id=batch.job_id, batch_id=batch.batch_id, translations=dict(batch.units))
            return jobs.wake_agent_assisted(batch.job_id)

    def race(batch):
        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(respond, [batch, batch]))

    def dispatch(*args, **kw):
        with AgentTranslationExchange(root / "exchange.db") as exchange:
            batch = exchange.create_batch(job_id=job.id, units=units, source_language="en",
                                          target_language="ar", attempt=1)
            if batch.status == "pending":
                if early:
                    assert race(batch) == [False, False]
                raise AgentExchangePending("next")
            assert exchange.wait_for_submission(batch.batch_id) == dict(batch.units)
        return translate(*args, **kw)

    calls = Mock(side_effect=dispatch)
    worker = gui(root, calls, recover_interrupted=False)
    try:
        job = worker.submit(spec(source, provider="agent:codex"), enqueue=False)
        result = worker.run_pending(job.id)
        if not early:
            assert result.state == JobState.WAITING_AGENT
            with AgentTranslationExchange(root / "exchange.db") as exchange:
                assert sorted(race(exchange.next_batch(job.id))) == [False, True]
            result = worker.run_pending(job.id)
        assert launch.call_count == int(not early) and calls.call_count == 2
        assert result.state == JobState.COMPLETED and result.output_path.read_bytes() == source.read_bytes()
    finally:
        worker.shutdown()


def test_auto_agent_registration_and_cancel(tmp_path):
    cfg = core.default_config()
    cfg["general"]["default_provider"] = "agent:codex"
    jobs = gui(tmp_path)
    jobs._config_loader = lambda: cfg
    try:
        job = jobs.prepare(spec(sample(tmp_path), provider="auto"))
        jobs.insert(job, launch=True)
        jobs.register(job)
        assert job.public()["summary"]["resolved_provider"] == "agent_assisted"
        jobs.stop(job.id)
        with AgentTranslationExchange(tmp_path / "exchange.db") as exchange:
            exchange.register_job(job.id)
            assert exchange.job_summary(job.id)["state"] == "cancelled"
    finally:
        jobs.shutdown()


def test_legacy_migration_preserves_results_and_ambiguous_key(root):
    source = sample(root)
    request = spec(source).as_dict()
    with manager(root) as jobs:
        finished, _ = jobs.start(request, idempotency_key="done")
        orphan, _ = jobs.start(request, idempotency_key="orphan")
        with jobs._db:
            jobs._db.execute("UPDATE gui_jobs SET state='completed',usage_json=?,output_path=? WHERE id=?",
                             (json.dumps({"request_count": 1}), str(source), finished.id))
            jobs._db.execute("DELETE FROM gui_jobs WHERE id=?", (orphan.id,))
            jobs._db.execute("DELETE FROM agent_workers WHERE job_id=?", (orphan.id,))
            jobs._db.execute("ALTER TABLE gui_jobs DROP COLUMN execution_owner")
    with closing(sqlite3.connect(root / "jobs.db")) as db:
        query = "SELECT spec_json,events_json,output_path,usage_json FROM gui_jobs"
        before = db.execute(query).fetchall()
    launch = Mock()
    with manager(root, launch) as jobs:
        assert jobs.get(finished.id).usage["request_count"] == 1
        assert jobs.start(request, idempotency_key="done")[1]
        with pytest.raises(ValueError, match="prior outputs"):
            jobs.start(request, idempotency_key="orphan")
        assert jobs._db.execute(query).fetchall() == before
        launch.assert_not_called()


def test_recover_interrupted_gui_handoff_without_dispatch_on_startup(root):
    source = sample(root)
    first = gui(root)
    try:
        job = first.submit(spec(source, provider="agent:claude"), enqueue=False)
        with AgentTranslationExchange(root / "exchange.db") as exchange:
            units = core.parse_subtitle_text(source.read_text(encoding="utf-8-sig"), ".srt").units
            batch = exchange.create_batch(job_id=job.id, units=units, source_language="en",
                                          target_language="ar", attempt=1)
        with first._db:
            first._db.execute("UPDATE gui_jobs SET execution_owner=?,state='translating'",
                              (execution.identity(pid=2147483000),))
    finally:
        first.shutdown()

    def consume(*args, **kw):
        with AgentTranslationExchange(root / "exchange.db") as exchange:
            assert exchange.wait_for_submission(batch.batch_id) == dict(batch.units)
        return translate(*args, **kw)

    calls = Mock(side_effect=consume)
    restarted = gui(root, calls)
    try:
        assert restarted.get(job.id).state == JobState.WAITING_AGENT
        with pytest.raises(ValueError, match="Submit"):
            restarted.continue_job(job.id)
        calls.assert_not_called()
        with AgentTranslationExchange(root / "exchange.db") as exchange:
            exchange.submit(job_id=job.id, batch_id=batch.batch_id, translations=dict(batch.units))
        restarted.continue_job(job.id)
        restarted._executor.shutdown(wait=True)
        assert restarted.refresh(job.id).state == JobState.COMPLETED and calls.call_count == 1
    finally:
        restarted.shutdown()


def test_pause_racing_with_worker_write_does_not_lose_the_worker(root, monkeypatch):
    controller = gui(root, recover_interrupted=False)
    calls = Mock(side_effect=translate)
    worker = gui(root, calls, recover_interrupted=False)
    original = worker._persist
    paused = Event()

    def intercept(job, **kwargs):
        if job.state == JobState.COMPLETED and not paused.is_set():
            controller.pause(job.id)
            paused.set()
        original(job, **kwargs)

    monkeypatch.setattr(worker, "_persist", intercept)
    try:
        job = controller.submit(spec(sample(root)), enqueue=False)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(worker.run_pending, job.id)
            assert paused.wait(10)
            controller.continue_job(job.id)
            assert future.result(timeout=10).state == JobState.COMPLETED
        assert calls.call_count == 1
    finally:
        worker.shutdown()
        controller.shutdown()


@pytest.mark.parametrize("when", ["before_publish", "published"])
def test_folder_stop_during_publication(root, monkeypatch, when):
    source = sample(root / "in")
    jobs = gui(root)
    controller = gui(root, recover_interrupted=False)
    output = source.with_suffix(".out.srt")

    def hook(event, path):
        if event == when and path == output:
            controller.stop(job.id)

    def dispatch(*args, **kwargs):
        saved = folder_translate(*args, **kwargs)
        kwargs["progress"]("Saved subtitle")
        return saved

    calls = Mock(side_effect=dispatch)
    monkeypatch.setattr(publication, "_hook", hook)
    monkeypatch.setattr(core, "translate_input_file", calls)
    try:
        job = jobs.submit(spec(source.parent, input_mode="folder", selected_inputs=[str(source)]), enqueue=False)
        result = jobs.run_pending(job.id)
        assert result.state == JobState.STOPPED and calls.call_count == 1
        assert output.read_bytes() == source.read_bytes()
        assert result.output_path == output and "already saved" in result.message
    finally:
        controller.shutdown()
        jobs.shutdown()


def test_direct_deepl_stop_before_second_group(tmp_path, monkeypatch):
    from nyx_ai_translator.providers import backends

    units = core.parse_subtitle_text(sample(tmp_path).read_text(encoding="utf-8-sig"), ".srt").units
    cfg = core.default_config()
    cfg["providers"]["deepl"]["api_key"] = "synthetic"
    units[0].tags["__deepl_context__"] = "Distinct source neighbor"
    response = Mock()
    response.read.return_value = b'{"translations":[{"text":"translated"}]}'
    transport = Mock(side_effect=lambda *a, **kw: closing(response))
    monkeypatch.setattr(http, "open_provider_request", transport)

    def stop():
        if transport.called:
            raise JobStopped("stop")

    with control.controlled(stop), pytest.raises(JobStopped):
        backends.translate_deepl(units, "en", "fr", cfg, normalize_language=core.normalize_language)
    assert transport.call_count == 1


def test_legacy_inaccessible_pid_blocks_retry_until_exit(tmp_path, monkeypatch):
    with manager(tmp_path, lambda *_: os.getpid()) as jobs:
        job, _ = jobs.start(spec(sample(tmp_path)).as_dict(), idempotency_key=None)
        with jobs._db:
            jobs._db.execute("UPDATE gui_jobs SET execution_owner=NULL, state='translating'")
        monkeypatch.setattr(execution, "probe", lambda pid: (None, None))
        assert jobs.cancel(job.id).state == JobState.STOPPED
        with pytest.raises(ValueError, match="restart"):
            jobs.retry(job.id, idempotency_key="retry")
        monkeypatch.setattr(execution, "probe", lambda pid: (False, None))
        assert not jobs.retry(job.id, idempotency_key="retry")[1]


@pytest.mark.parametrize("mode", ["single", "folder", "lease", "collision", "revoked"])
def test_stop_in_real_subtitle_save(root, monkeypatch, mode):
    source = sample(root / "in")
    original = source.read_bytes()
    output = source.with_name("episode.fr.srt")
    if mode == "collision":
        source = source.rename(output)
        output = source.with_name("episode.fr.2.srt")
    monkeypatch.setattr(core, "config_dir", lambda: root / "config")
    controller = gui(root, recover_interrupted=False)
    worker = gui(root, core.translate_input_file, recover_interrupted=False)
    calls = []
    events = []

    def dispatch(units, *args, usage, **kwargs):
        assert len(units) == 10
        calls.append(args[1])
        usage.record("free", None, 0, {"usage": {"cost": 0.25, "total_tokens": 15}})
        return {unit.id: unit.text for unit in units}

    def hook(event, path):
        if event == "opened" and path.suffix == ".json" and path.parent.name == "recovery" and mode == "lease":
            events.append(event)
            controller.stop(job.id)
        if event == "synchronized":
            events.append(event)
        if event == "before_publish" and path == output and mode != "lease":
            events.append(event)
            controller.stop(job.id)
            if mode == "revoked":
                controller.stop(job.id)

    monkeypatch.setattr(core, "translate_units", dispatch)
    monkeypatch.setattr(core, "translate_chunk", lambda *a, **kw: pytest.fail("unexpected additional request"))
    monkeypatch.setattr(publication, "_hook", hook)
    options = dict(source_language="en", target_languages=["fr"], quality="fast")
    if mode == "folder":
        options.update(input_mode="folder", selected_inputs=[str(source)])
    else:
        options.update(target_languages=["fr", "ar"])
    try:
        request = spec(source.parent if mode == "folder" else source, **options)
        job = controller.submit(request, enqueue=False)
        result = worker.run_pending(job.id)
        expected = ["opened", "synchronized"] if mode == "lease" else ["synchronized", "before_publish"]
        assert events == expected, (result.error, events)
        assert result.state == JobState.STOPPED, result.error
        assert calls == ["fr"] and source.read_bytes() == original
        if mode == "revoked":
            assert not output.exists() and not result.output_path
            assert len(list(source.parent.glob("*.recovery"))) == 1
            assert ".recovery files beside the output." in result.message
            return
        assert result.output_path == output and "already saved" in result.message
        assert (result.usage["request_count"], result.usage["cost"], result.usage["total_tokens"]) == (1, 0.25, 15)
        assert output.read_bytes().startswith(b"\xef\xbb\xbf")
        saved_text = output.read_text(encoding="utf-8-sig")
        assert "Beacon-SRT-10" in saved_text
        for line in original.decode("utf-8-sig").splitlines():
            if line.isdigit() or "-->" in line:
                assert line in saved_text.splitlines()
        assert not list(source.parent.glob("*.recovery")) and not list(source.parent.glob("*.pending"))
        assert not list((root / "config" / "recovery").glob("*.json"))
        if mode == "folder":
            assert result.batch_results[0]["status"] == "completed-with-warnings"
            assert result.batch_results[0]["output_path"] == str(output)
            saved = output.read_bytes()
            retry = worker.retry(job.id)
            worker._executor.shutdown(wait=True)
            resumed = worker.refresh(retry.id)
            assert resumed.state in {JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS}, resumed.error
            assert resumed.output_path == output and output.read_bytes() == saved and calls == ["fr"]
    finally:
        controller.shutdown()
        worker.shutdown()


def test_missing_worker_start_time_never_authorizes_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(execution, "probe", lambda pid: (True, None))
    with manager(tmp_path, lambda *_: os.getpid()) as jobs:
        job, _ = jobs.start(spec(sample(tmp_path)).as_dict(), idempotency_key=None)
        with jobs._db:
            jobs._db.execute("UPDATE gui_jobs SET state='translating'")
        assert jobs.cancel(job.id).state == JobState.STOPPING
        assert jobs.cancel(job.id).state == JobState.STOPPED
        monkeypatch.setattr(execution, "probe", lambda pid: (True, 12345))
        with pytest.raises(ValueError, match="restart the computer"):
            jobs.retry(job.id, idempotency_key="next")
        monkeypatch.setattr(execution, "probe", lambda pid: (False, None))
        assert not jobs.retry(job.id, idempotency_key="next")[1]
