"""Gate 2 resume tests. No live translation or real settings."""
from contextlib import closing
import json
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import JobState
from nyx_ai_translator.gui.jobs import JobRecord
from nyx_ai_translator.pipeline import execution, scheduler, source_language
from phase31b_gate5_support import process_volume, repo_work, root as root, sample
from test_phase31d_gate1 import gui, isolated as isolated, manager, spec, translate, JobStopped


def inputs(root):
    folder = root / "series"
    first = sample(folder)
    second = first.with_name("second.en.srt")
    second.write_bytes(first.read_bytes().replace(b"Beacon", b"Signal"))
    return first, second


def history(root):
    with closing(sqlite3.connect(root / "runs" / "manifest.sqlite3")) as db:
        return [db.execute("SELECT * FROM " + table).fetchall() for table in ("runs", "jobs", "artifacts")]


def folder(root, cfg, **kw):
    args = dict(folder=root / "series", source_language="en", target_language="fr", provider="free",
                cfg=cfg, run_dir=root / "runs")
    return core.translate_folder(**{**args, **kw})


@pytest.mark.parametrize("change", ["folder", "source_language", "target_language", "track_choice",
                                    "preferred_languages", "overwrite_policy", "include_paths", "input",
                                    "contract", "route"])
def test_resume_refusal_leaves_run_unchanged(tmp_path, monkeypatch, change):
    check_resume_refusal(tmp_path, monkeypatch, change)


@pytest.mark.skipif(Path(__file__).resolve().drive.upper() != "F:", reason="F: repository volume")
def test_pending_hash_on_repo_drive(monkeypatch):
    with repo_work() as work:
        check_resume_refusal(work, monkeypatch, "input")


def check_resume_refusal(root, monkeypatch, change):
    first, second = inputs(root)
    cfg = core.default_config()
    cfg["general"]["episode_workers"] = 1
    calls = []

    def dispatch(path, *args, **kw):
        calls.append(path)
        if path == second:
            raise JobStopped("interrupt")
        return translate(path, *args, **kw)

    monkeypatch.setattr(core, "translate_input_file", dispatch)
    with pytest.raises(JobStopped):
        folder(root, cfg)
    before = history(root)
    options = dict(resume_run=before[0][0][0])
    if change == "input":
        second.write_bytes(first.read_bytes())
    elif change == "contract":
        cfg["general"]["translation_style"] = "changed"
    elif change == "route":
        cfg["general"]["fallback_providers"] = ["ollama"]
    else:
        options[change] = dict(folder=root, source_language="ja", target_language="de", track_choice="3",
                               preferred_languages=["de"], overwrite_policy="always", include_paths=[second])[change]
    calls.clear()
    with pytest.raises(ValueError):
        folder(root, cfg, **options)
    assert history(root) == before and calls == []


def _hard_exit(root, job_id, mode):
    core.config_dir = lambda: root / "settings"

    def dispatch(path, *args, **kw):
        if mode == "folder":
            for i in range(510):
                if i == 509:
                    jobs._last_persisted.clear()  # deterministic end of throttle interval
                kw["progress"](f"stage {i}")
            os._exit(21)
        if args[1] == "de":
            os._exit(22)
        return translate(path, *args, **kw)

    core.translate_input_file = dispatch
    jobs = gui(root, dispatch, recover_interrupted=False)
    jobs.run_pending(job_id)


def run_child(target, *args, code=0):
    process = mp.get_context("spawn").Process(target=target, args=args)
    process.start()
    process.join(45)
    if process.is_alive():
        process.terminate()
        process.join()
    assert process.exitcode == code


@pytest.mark.parametrize("mode", ["folder", "targets"])
@pytest.mark.slow
@process_volume
def test_real_worker_death_retains_run_or_finished_target(root, mode, monkeypatch):
    src = sample(root / "series")
    req = (spec(src.parent, input_mode="folder", selected_inputs=[str(src)], run_dir=str(root / "runs"))
           if mode == "folder" else spec(src, target_languages=["fr", "de"]))
    jobs = gui(root)
    job = jobs.submit(req, enqueue=False)
    jobs.shutdown()
    run_child(_hard_exit, root, job.id, mode, code=21 if mode == "folder" else 22)
    with closing(sqlite3.connect(root / "jobs.db")) as db:
        run, events = db.execute("SELECT batch_run_id,events_json FROM gui_jobs").fetchone()
    calls = Mock(side_effect=translate)
    monkeypatch.setattr(core, "translate_input_file", calls)
    jobs = gui(root, calls)
    try:
        interrupted = jobs.refresh(job.id)
        assert interrupted.state == JobState.STOPPED and not calls.called
        if mode == "folder":
            assert run == history(root)[0][0][0]
            seq = [ev["sequence"] for ev in json.loads(events)]
            assert len(seq) == 500 and seq == sorted(set(seq)) and seq[-1] > 501
        else:
            assert interrupted.output_path == src.with_suffix(".fr.srt")
            assert interrupted.usage["request_count"] == 1
        retry = jobs.retry(job.id)
        jobs._executor.shutdown(wait=True)
        final = jobs.refresh(retry.id)
        assert final.state in {JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS}, final.message
        assert calls.call_count == 1
        if mode == "targets":
            assert calls.call_args.args[2] == "de" and final.usage["request_count"] == 2
            assert final.output_path == interrupted.output_path
            assert final.public()["includes_previous_usage"]
        else:
            assert len(history(root)[0]) == 1
    finally:
        jobs.shutdown()


def test_agent_retry_only_original_failures(tmp_path, monkeypatch):
    first, second = inputs(tmp_path)
    calls = []

    def dispatch(path, *args, **kw):
        calls.append(path)
        if path == second and len(calls) == 2:
            raise ValueError("mock failure")
        return translate(path, *args, **kw)

    monkeypatch.setattr(core, "translate_input_file", dispatch)
    with manager(tmp_path) as client:
        payload = spec(first.parent, input_mode="folder", episode_workers=1, run_dir=str(tmp_path / "runs"),
                       selected_inputs=[str(first), str(second)]).as_dict()
        job, _ = client.start(payload, idempotency_key="all")
        result = client._jobs.run_pending(job.id)
        assert calls == [first, second]
        with pytest.raises(ValueError):
            client.retry(job.id, idempotency_key="bad", selected_inputs=[str(first)])
        selected, _ = client.retry(job.id, idempotency_key="good", selected_inputs=[str(second)])
        assert selected.spec.resume_run == client._jobs._folder_run_id(result)
        done = client._jobs.run_pending(selected.id)
        assert done.state == JobState.COMPLETED, done.message
        whole, _ = client.retry(job.id, idempotency_key="again")
        client._jobs.run_pending(whole.id)
        assert len(history(tmp_path)[0]) == 1 and calls == [first, second, second]


def test_unknown_fallback_destination_never_shares_checkpoint(tmp_path, monkeypatch):
    cfg = core.default_config()
    cfg["general"].update(fallback_providers=["ollama"], default_quality="fast")
    cfg["providers"]["ollama"]["enabled"] = True
    src = sample(tmp_path)
    calls = Mock(side_effect=lambda units, *a, **kw: {u.id: u.text for u in units})
    monkeypatch.setattr(core, "translate_units", calls)
    for endpoint in ["one", "two", "two"]:
        cfg["providers"]["ollama"]["base_url"] = f"https://{endpoint}.invalid"
        core.translate_subtitle_file(src, "en", "fr", "free", cfg, resume=True, checkpoint_dir=tmp_path)
    assert calls.call_count == 2


def test_uncertain_short_language_does_not_flip(tmp_path):
    units = core.parse_subtitle_text(sample(tmp_path).read_text(encoding="utf-8-sig"), ".srt").units
    outcomes = set()
    for shift in range(3):
        languages = iter(["en", "fr", "de", "pt", "es", "it", "nl", "ro", "cs", "no"][shift:] +
                         ["en", "fr", "de"][:shift])
        detector = SimpleNamespace(detect_language_of=lambda text: SimpleNamespace(
            iso_code_639_1=SimpleNamespace(name=next(languages))))
        outcomes.add(source_language.resolve_source_language("auto", units, detector=detector).provider_source)
    assert outcomes == {"auto"}


def _resume_child(root, run, entered, release):
    core.config_dir = lambda: root / "config"

    def dispatch(*args, **kw):
        entered.set()
        assert release.wait(30)
        return translate(*args, **kw)

    core.translate_input_file = dispatch
    folder(root, core.default_config(), resume_run=run)


@pytest.mark.slow
@process_volume
def test_simultaneous_resume_has_one_owner(root, monkeypatch):
    sample(root / "series")
    cfg = core.default_config()
    monkeypatch.setattr(core, "translate_input_file", Mock(side_effect=JobStopped("interrupted")))
    with pytest.raises(JobStopped):
        folder(root, cfg)
    run = history(root)[0][0][0]
    ctx = mp.get_context("spawn")
    entered, release = ctx.Event(), ctx.Event()
    child = ctx.Process(target=_resume_child, args=(root, run, entered, release))
    child.start()
    try:
        assert entered.wait(20)
        before = history(root)
        second = Mock(side_effect=translate)
        monkeypatch.setattr(core, "translate_input_file", second)
        with pytest.raises(ValueError, match="worker|active"):
            folder(root, cfg, resume_run=run)
        second.assert_not_called()
        assert history(root) == before
    finally:
        release.set()
        child.join(30)
        assert child.exitcode == 0
    assert history(root)[1][0][8] == 2


def _crash_checkpoint(root, job_id, after):
    core.config_dir = lambda: root / "config"

    def dispatch(units, *args, checkpoint_callback, **kw):
        if after:
            checkpoint_callback({u.id: u.text for u in units[:5]})
        os._exit(28)

    core.translate_units = dispatch
    gui(root, core.translate_input_file, recover_interrupted=False).run_pending(job_id)


@pytest.mark.parametrize(("enabled", "after", "remaining"), [(True, False, 10), (True, True, 5), (False, True, 10)])
@pytest.mark.slow
@process_volume
def test_crash_checkpoint_never_replays_on_inspection(root, monkeypatch, enabled, after, remaining):
    src = sample(root)
    jobs = gui(root)
    job = jobs.submit(spec(src, source_language="en", target_languages=["fr"], quality="fast",
                           resume=enabled, checkpoint_dir=str(root / "progress")), enqueue=False)
    jobs.shutdown()
    run_child(_crash_checkpoint, root, job.id, after, code=28)
    calls = Mock(side_effect=lambda units, *a, **kw: {u.id: u.text for u in units})
    monkeypatch.setattr(core, "translate_units", calls)
    jobs = gui(root, core.translate_input_file)
    try:
        original = jobs.refresh(job.id)
        assert original.state == JobState.STOPPED and not calls.called
        assert original.message == "Recovered after GUI restart."
        assert not original.public()["retry_warning"]  # Free never incurs a bill.
        retry = jobs.retry(job.id)
        jobs._executor.shutdown(wait=True)
        assert jobs.refresh(retry.id).output_path.is_file()
        assert calls.call_count == 1 and len(calls.call_args.args[0]) == remaining
    finally:
        jobs.shutdown()


BASE = Path(__file__).resolve().parents[1] / ".orchestrator/2026-12-16-phase31d/baseline-cb95b3f"
OLD = r"""
from pathlib import Path
import json, sys
from nyx_ai_translator import core
from nyx_ai_translator.gui.jobs import GuiJobService, JobStopped
from nyx_ai_translator.gui.contracts import GuiJobSpec
assert Path(core.__file__).resolve().is_relative_to(Path.cwd())
root = Path(sys.argv[1])
core.config_dir = lambda: root / 'settings'
source = root / 'series/episode.en.srt'
def translate(units, *args, **kw):
    assert len(units) == 10
    kw["usage"].record("free", None, 0)
    return {u.id: u.text for u in units}
core.translate_units = translate
core.translate_chunk = lambda *a, **kw: sys.exit(44)
core.json_http = lambda *a, **kw: sys.exit(45)
cfg = core.default_config()
cfg['general']['default_quality'] = 'fast'
core.translate_subtitle_file(root/'episode.en.srt', 'en','fr','free',cfg, resume=True, checkpoint_dir=root)
slot = next(root.glob('*.translate_state.json'))
state = json.loads(slot.read_text(encoding='utf8'))
state.pop('source_resolution')
slot.write_text(json.dumps(state), encoding='utf8')
real = core.translate_input_file
def partial(path, *args, **kwargs):
    if path.name.startswith('second'):
        raise JobStopped("interrupt")
    return real(path,*args,**kwargs)
core.translate_input_file = partial
jobs = GuiJobService(core.default_config, db_path=root/'jobs.db')
try:
    single = GuiJobSpec(input_mode='subtitle', input_path=str(root/'episode.en.srt'), provider='free',
                        target_languages=('de',), source_language='en', quality='fast', report_json=False)
    jobs.submit(single, job_id='unrelated', enqueue=False)
    result = jobs.run_pending('unrelated')
    assert result.output_path and result.usage['request_count'] == 1
    spec=GuiJobSpec(input_mode='folder', input_path=str(source.parent), provider='free',
                    target_languages=('fr',), source_language='en', quality='fast', report_json=False,
                    run_dir=str(root/'runs'), episode_workers=1)
    job = jobs.submit(spec,job_id='legacy',enqueue=False)
    result = jobs.run_pending(job.id)
    assert result.state == 'stopped', result.message
    with jobs._db:
        jobs._db.execute('UPDATE gui_jobs SET batch_run_id=NULL WHERE id=?',(job.id,))
finally:
    jobs.shutdown()
"""


@pytest.mark.skipif(not BASE.is_dir(), reason="requires the orchestrator's exact cb95b3f export")
@pytest.mark.slow
def test_cb95b3f_compatibility(root, tmp_path, monkeypatch):
    """Requires the gitignored cb95b3f export. Clean checkouts skip this compatibility case."""
    work = tmp_path / "old"
    shutil.copytree(BASE / "nyx_ai_translator", work / "nyx_ai_translator", ignore=shutil.ignore_patterns("__pycache__"))
    first, second = inputs(root)
    src = sample(root)
    env = dict(os.environ, APPDATA=str(tmp_path / "old-settings"), PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring")
    subprocess.run([sys.executable, "-B", "-c", OLD, str(root)], cwd=work, env=env, check=True, timeout=45)
    def unrelated():
        with closing(sqlite3.connect(root / "jobs.db")) as db:
            return db.execute("SELECT spec_json,state,usage_json,output_path,events_json FROM gui_jobs "
                              "WHERE id='unrelated'").fetchone()

    completed = unrelated()
    prior_bytes = Path(completed[3]).read_bytes()
    before = history(root)
    assert before[1][0][4].startswith("completed")
    output = Path(before[1][0][5])
    saved = output.read_bytes()
    cfg = core.default_config()
    cfg["general"]["default_quality"] = "fast"
    calls = Mock(side_effect=lambda units, *a, **kw: {u.id: u.text for u in units})
    monkeypatch.setattr(core, "translate_units", calls)
    from nyx_ai_translator.pipeline.checkpoint import RetiredCheckpoint
    slot, = root.glob("*.translate_state.json")
    original_slot = slot.read_bytes()
    with pytest.raises(RetiredCheckpoint, match="charges"):
        core.preflight_resume_targets(src, cfg, "free", "en", ("de", "fr"), checkpoint_dir=root)
    with pytest.raises(RetiredCheckpoint, match="charges"):
        core.translate_subtitle_file(src, "en", "fr", "free", cfg, resume=True, checkpoint_dir=root)
    assert slot.read_bytes() == original_slot
    for mode in ("keep", "off"):
        cfg["general"]["rtl_inline_style_cleanup"] = mode
        estimate = core.estimate_file(src, cfg=cfg, provider="free", source_language="en",
                                      targets=("fr",), resume=True, checkpoint_dir=root)
        assert estimate["privacy_receipt"]["checkpoint_hits"] == 10
        core.translate_subtitle_file(src, "en", "fr", "free", cfg, resume=True, checkpoint_dir=root)
    calls.assert_not_called()
    dispatch = Mock(side_effect=translate)
    monkeypatch.setattr(core, "translate_input_file", dispatch)
    jobs = gui(root)
    try:
        historical = jobs.refresh("unrelated")
        assert historical.usage["request_count"] == 1 and historical.output_path == Path(completed[3])
        with pytest.raises(ValueError, match="verify the previous subtitle"):
            jobs.retry(historical.id)
        prior = jobs.refresh("legacy")
        assert prior.spec.rtl_inline_style_cleanup == "off"
        assert jobs._folder_run_id(prior) == before[0][0][0]
        with core.BatchManifest(root / "runs") as manifest, monkeypatch.context() as scoped:
            scoped.setattr(execution, "probe", lambda pid: (True, None))
            options = json.loads(before[0][0][2])
            with pytest.raises(ValueError, match="restart the computer"):
                manifest.start_run(options, resume_run=before[0][0][0])
            assert history(root)[1:] == before[1:]
        retry = jobs.retry("legacy")
        jobs._executor.shutdown(wait=True)
        final = jobs.refresh(retry.id)
        assert final.state in {JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS}, final.message
        assert dispatch.call_count == 1 and dispatch.call_args.args[0] == second
        assert output.read_bytes() == saved and history(root)[1][0] == before[1][0]
        assert history(root)[2][0] == before[2][0]
        assert unrelated() == completed and historical.output_path.read_bytes() == prior_bytes
    finally:
        jobs.shutdown()


@pytest.mark.parametrize("bad_ids", [False, True])
def test_sibling_failure_preserves_valid_work_and_whole_wave_usage(tmp_path, monkeypatch, bad_ids):
    units = core.parse_subtitle_text(sample(tmp_path).read_text(encoding="utf-8-sig"), ".srt").units
    monkeypatch.setattr(scheduler, "request_batches", lambda *a, **kw: [units[:5], units[5:]])
    saved = []
    usage = scheduler.ProviderUsage()

    def send(chunk, *args, **kw):
        kw["usage"].record("free", None, 0)
        if chunk[0] == units[0]:
            if bad_ids:
                return {"unknown": "wrong"}
            raise JobStopped("stopped")
        return {u.id: u.text for u in chunk}

    with pytest.raises((JobStopped, scheduler.ProviderValidationError)):
        scheduler.translate_units(units, "en", "ar", "free", core.default_config(), parallel=2, context_mode="none",
                                  translate_adaptive=send, usage=usage,
                                  checkpoint_callback=lambda data: saved.append((set(data), usage.request_count)))
    assert saved == [({u.id for u in units[5:]}, 2)]


@pytest.mark.parametrize("changed", ["input", "output", "contract"])
def test_refuse_changed_target_before_any_dispatch(tmp_path, changed):
    src = sample(tmp_path)
    calls = []

    def dispatch(path, source, target, *args, **kw):
        calls.append(target)
        if target == "de":
            raise JobStopped("stopped")
        return translate(path, source, target, *args, **kw)

    jobs = gui(tmp_path, dispatch)
    try:
        original = jobs.submit(spec(src, target_languages=["fr", "de"]), enqueue=False)
        jobs.run_pending(original.id)
        assert calls == ["fr", "de"]
        calls.clear()
        if changed == "contract":
            cfg = core.default_config()
            cfg["general"]["character_name_style"] = "off"
            jobs._config_loader = lambda: cfg
        else:
            (src if changed == "input" else src.with_suffix(".fr.srt")).write_bytes(b"changed")
        child = jobs.retry(original.id)
        jobs._executor.shutdown(wait=True)
        refused = jobs.refresh(child.id)
        assert not calls and refused.state == JobState.FAILED and "new job" in refused.message
    finally:
        jobs.shutdown()


def test_run_again_is_fresh_and_retry_keeps_verified_output(tmp_path, monkeypatch):
    src = sample(tmp_path)
    dispatch = Mock(side_effect=lambda units, *a, **kw: {u.id: u.text for u in units})
    monkeypatch.setattr(core, "translate_units", dispatch)
    jobs = gui(tmp_path, core.translate_input_file)
    try:
        original = jobs.submit(spec(src, source_language="en", target_languages=["fr"], quality="fast",
                                    resume=True, checkpoint_dir=str(tmp_path / "progress")), enqueue=False)
        done = jobs.run_pending(original.id)
        assert done.output_path.is_file() and dispatch.call_count == 1
        saved = done.output_path.read_bytes()
        monkeypatch.setattr(jobs, "_enqueue", lambda job: jobs.run_pending(job.id))
        retry = jobs.refresh(jobs.retry(done.id).id)
        assert retry.output_path == done.output_path and dispatch.call_count == 1
        fresh = jobs.refresh(jobs.run_again(done.id).id)
        assert fresh.output_path and dispatch.call_count == 2, fresh.message
        assert done.output_path.read_bytes() == saved
        assert "_resume" not in json.dumps(fresh.public())
    finally:
        jobs.shutdown()


@pytest.mark.slow
def test_short_auto_across_fresh_processes(tmp_path):
    fixture = Path(__file__).parent / "fixtures/phase31/ten.srt"
    script = """
from pathlib import Path
import sys
from nyx_ai_translator import core
from nyx_ai_translator.pipeline.source_language import resolve_source_language
units = core.parse_subtitle_text(Path(sys.argv[1]).read_text(encoding="utf-8-sig"), ".srt").units
assert len(units) == 10
print(resolve_source_language("auto", units).provider_source)
"""
    env = dict(os.environ, APPDATA=str(tmp_path), PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring")
    for _ in range(3):
        assert subprocess.check_output([sys.executable, "-B", "-c", script, str(fixture)], env=env,
                                       text=True, timeout=30).strip() == "auto"


def test_selected_retry_survives_another_interruption(tmp_path, monkeypatch):
    first, second = inputs(tmp_path)
    calls = []

    def dispatch(path, *args, **kw):
        calls.append(path)
        if path == second:
            if len(calls) == 2:
                raise ValueError("mock failure")
            if len(calls) == 3:
                raise JobStopped("stopped again")
        return translate(path, *args, **kw)

    monkeypatch.setattr(core, "translate_input_file", dispatch)
    with manager(tmp_path) as client:
        payload = spec(first.parent, input_mode="folder", episode_workers=1, run_dir=str(tmp_path / "runs")).as_dict()
        job, _ = client.start(payload, idempotency_key="initial")
        client._jobs.run_pending(job.id)
        child, _ = client.retry(job.id, idempotency_key="selected", selected_inputs=[str(second)])
        assert client._jobs.run_pending(child.id).state == JobState.STOPPED
        final, _ = client.retry(child.id, idempotency_key="continue")
        done = client._jobs.run_pending(final.id)
        assert done.state == JobState.COMPLETED, done.message
        assert calls == [first, second, second, second]


def test_unknown_route_never_resumes_even_for_fixed_provider(tmp_path, monkeypatch):
    inputs(tmp_path)
    cfg = core.default_config()
    with core.BatchManifest(tmp_path / "runs") as db:
        run = db.start_run({"provider": "free"})
        db.seed_jobs(run, list((tmp_path / "series").glob("*.srt")))
    before = history(tmp_path)
    send = Mock(side_effect=AssertionError("unknown route"))
    monkeypatch.setattr(core, "translate_input_file", send)
    with pytest.raises(ValueError, match="producing route"):
        folder(tmp_path, cfg, resume_run=run)
    assert not send.called and history(tmp_path) == before


@pytest.mark.parametrize("persistent", [False, True])
def test_startup_schema_io_error_only_reopens_once(tmp_path, monkeypatch, persistent):
    # Simulate an ambiguous schema commit. Never retry user work or job writes.
    real = sqlite3.connect
    attempts = []

    class StartupConnection(sqlite3.Connection):
        def commit(self):
            super().commit()
            if persistent or len(attempts) == 1:
                error = sqlite3.OperationalError("disk I/O error")
                error.sqlite_errorcode = sqlite3.SQLITE_IOERR
                raise error

    def connect(name, *args, **kw):
        if str(name) == str(tmp_path / "jobs.db"):
            attempts.append(name)
            kw["factory"] = StartupConnection
        return real(name, *args, **kw)

    monkeypatch.setattr(sqlite3, "connect", connect)
    if persistent:
        with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
            gui(tmp_path)
    else:
        jobs = gui(tmp_path)
        try:
            assert jobs._db.execute("SELECT count(*) FROM gui_schema").fetchone() == (1,)
            assert any("I/O" in warning for warning in jobs.recovery_warnings)
        finally:
            jobs.shutdown()
    assert len(attempts) == 2


@pytest.mark.skipif(Path(__file__).resolve().drive.upper() != "F:", reason="F: repository volume")
def test_repo_fixture_retries_cleanup_after_test_failure(monkeypatch):
    repo = Path(__file__).resolve().parents[1]
    remove = shutil.rmtree
    attempts = []

    def busy_once(path):
        attempts.append(path)
        if len(attempts) == 1:
            raise PermissionError("lingering handle")
        remove(path)

    with pytest.raises(RuntimeError, match="test failure"), monkeypatch.context() as patch:
        with repo_work() as work:
            assert work.parent == repo / ".orchestrator" / "pytest"
            sample(work)
            patch.setattr(shutil, "rmtree", busy_once)
            raise RuntimeError("test failure")
    assert attempts == [work, work] and not work.exists()


@pytest.mark.parametrize("change", ["edited-output", "deleted-input", "moved-output"])
def test_folder_retry_skips_changed_finished_files(tmp_path, monkeypatch, change):
    check_finished_file(tmp_path, monkeypatch, change)


@pytest.mark.skipif(Path(__file__).resolve().drive.upper() != "F:", reason="F: repository volume")
def test_finished_output_move_on_repo_drive(monkeypatch):
    with repo_work() as work:
        check_finished_file(work, monkeypatch, "moved-output")


def check_finished_file(tmp_path, monkeypatch, change):
    first, second = inputs(tmp_path)
    requests = []

    def dispatch(path, *args, **kw):
        requests.append(path)
        if len(requests) == 2:
            raise JobStopped("interrupted")
        kw["usage"].cost = 0.25
        return translate(path, *args, **kw)

    monkeypatch.setattr(core, "translate_input_file", dispatch)
    with manager(tmp_path) as client:
        payload = spec(first.parent, input_mode="folder", episode_workers=1, run_dir=str(tmp_path / "runs"),
                       selected_inputs=[str(first), str(second)]).as_dict()
        job, _ = client.start(payload, idempotency_key="original")
        stopped = client._jobs.run_pending(job.id)
        assert stopped.state == JobState.STOPPED and requests == [first, second]
        before = history(tmp_path)
        saved = stopped.output_path
        if change == "edited-output":
            saved.write_bytes(b"edited")
        elif change == "deleted-input":
            first.unlink()
        else:
            saved = saved.rename(tmp_path / "moved.srt")
        keep = saved.read_bytes()
        retry, _ = client.retry(job.id, idempotency_key="resume")
        final = client._jobs.run_pending(retry.id)
        assert final.state == JobState.COMPLETED, final.message
        assert final.output_path.is_file()
        if change in {"moved-output", "edited-output"}:
            assert final.batch_results[0]["output_path"] is None
            assert final.output_path == second.with_suffix(".ar.srt")
        assert requests == [first, second, second] and saved.read_bytes() == keep
        assert history(tmp_path)[1][0] == before[1][0]
        assert final.public()["includes_previous_usage"]
        assert stopped.usage["cost"] == 0.25 and final.usage["cost"] == 0.50


@pytest.mark.parametrize("early", ["queued", "scanning"])
def test_retry_before_folder_run_is_safe(tmp_path, monkeypatch, early):
    src = sample(tmp_path / "series")
    calls = Mock(side_effect=translate)
    monkeypatch.setattr(core, "translate_input_file", calls)
    with manager(tmp_path) as client:
        job, _ = client.start(spec(src.parent, input_mode="folder").as_dict(), idempotency_key="original")
        if early == "queued":
            client.cancel(job.id)
        else:
            with monkeypatch.context() as scoped:
                scoped.setattr(client._jobs, "_config_loader", Mock(side_effect=ValueError("setup error")))
                assert client._jobs.run_pending(job.id).state == JobState.FAILED
        retry, _ = client.retry(job.id, idempotency_key="safe")
        assert not retry.spec.resume_run
        assert client._jobs.run_pending(retry.id).state == JobState.COMPLETED
        assert calls.call_count == 1


@pytest.mark.parametrize("event", [
    {"state": "translating", "sequence": 1}, {"state": "stopped", "sequence": 1},
    {"state": "queued", "sequence": 501},
])
def test_no_rediscovery_for_unknown_legacy_run(tmp_path, event):
    jobs = gui(tmp_path)
    try:
        old = JobRecord("old", spec(tmp_path, input_mode="folder"), state=JobState.STOPPED, events=[event])
        with pytest.raises(ValueError, match="verify the original folder"):
            jobs.retry_payload(old)
    finally:
        jobs.shutdown()


def test_short_auto_respects_language_tag(tmp_path):
    units = core.parse_subtitle_text(sample(tmp_path).read_text(encoding="utf-8-sig"), ".srt").units
    codes = iter(["de", "fr", "it", "th", "nl", "el", "et", "pt", "ro", "vi"])
    detector = SimpleNamespace(detect_language_of=lambda text: SimpleNamespace(
        iso_code_639_1=SimpleNamespace(name=next(codes))))
    resolution = source_language.resolve_source_language("auto", units, metadata_language="en", detector=detector)
    assert resolution.provider_source == "en" and resolution.method == "metadata"


@pytest.mark.parametrize("provider,stage", [
    ("openrouter", "queued"), ("openrouter", "scanning"), ("free", "translating"),
    ("ollama", "translating"), ("argos", "translating"),
])
def test_no_unnecessary_billing_warning(tmp_path, provider, stage):
    job = JobRecord("id", spec(sample(tmp_path), provider=provider), state=JobState.STOPPED,
                    events=[{"state": stage, "sequence": 1}])
    assert job.public()["retry_warning"] == ""


@pytest.mark.parametrize("overrides", [
    {"provider": "openrouter"}, {"fallback_providers": ["openrouter"]},
    {"provider": "ollama", "review_provider": "openrouter", "reviewer_consent": True}, {"quality": "best"},
])
@pytest.mark.parametrize("enabled", [True, False])
def test_paid_routes_keep_retry_warning(tmp_path, overrides, enabled):
    job = JobRecord("id", spec(sample(tmp_path), resume=enabled, **overrides), state=JobState.STOPPED,
                    events=[{"state": "translating", "sequence": 1}])
    warning = job.public()["retry_warning"]
    assert "billed again" in warning and ("disabled" in warning) != enabled
