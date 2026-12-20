"""Final local qualification. No remote provider, installer or live user state."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import logging
import os
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from nyx_ai_translator import core, diagnostics
from nyx_ai_translator.data_lifecycle import CleanupError
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.ocr import components, managed
from nyx_ai_translator.pipeline import scheduler
from nyx_ai_translator.storage import abandoned, leases, ownership, publication, removal, windows
from phase31_support import estimate_guard
from phase31b_gate5_support import root as root, sample
from phase31b_support import isolated_worker
from test_phase31b_gate3_preparation import test_live_then_interrupted_worker as interrupted
from test_phase31b_gate3_resume import test_targets_restart_independently as restart
from test_phase31b_gate4_ocr_ownership import clean, pair, row


@pytest.fixture
def local(root, monkeypatch):
    for name in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        directory = root / name
        directory.mkdir(exist_ok=True)
        monkeypatch.setenv(name, str(directory))
    return root


@pytest.mark.parametrize("marker", ["", "<TAG_1>", "<ASS_BREAK_1>"])
@pytest.mark.parametrize("bad", [1, 2])
def test_malformed_reply_retry(marker, bad):
    calls = []
    text = "Hello " + marker + "world"
    unit = TranslationUnit("1", text, text)

    def answer(units, *args, **kwargs):
        calls.append(units[0].id)
        return {calls[-1]: "\ud83d" if len(calls) <= bad else "Bonjour monde"}

    def run():
        invoke = scheduler.translate_single_unit_segments if marker else scheduler._translate_chunk_adaptive
        return invoke(unit if marker else [unit], "en", "fr", "free", core.default_config(),
                      translate_chunk_func=answer)

    if bad == 2:
        with pytest.raises(scheduler.InvalidReplyUnicode):
            run()
        assert len(calls) == 2
    else:
        output = run()["1"]
        assert marker in output and output.encode("utf8")
        assert len(calls) == (3 if marker == "<TAG_1>" else 2)
    assert calls[0] == calls[1]


def test_retry_after_halving():
    calls = []

    def answer(units, *args, **kwargs):
        calls.append(len(units))
        return {u.id: "\ud800" if len(calls) < 4 else "Bonjour" for u in units}

    result = scheduler._translate_chunk_adaptive(
        [TranslationUnit(str(i), "Hello", "Hello") for i in range(2)],
        "en", "fr", "free", core.default_config(), translate_chunk_func=answer)
    assert calls == [2, 2, 1, 1, 1] and result == {"0": "Bonjour", "1": "Bonjour"}


def test_mixed_custom_cache(local, monkeypatch):
    target = local / "components"
    folder = pair(target).parent
    foreign = folder / (".nyx-" + "9" * 32 + ".part")
    foreign.write_bytes(b"unknown")
    with monkeypatch.context() as patch:
        patch.setattr(publication.Stage, "retire", lambda self: None)
        with managed.writing(folder / "missing") as (stage, stream):
            managed.authorize_write(stage, 7, sha256(b"pending").hexdigest())
            stream.write(b"pen")
    entry = row(target)
    assert entry["kept_files"] == 2
    with pytest.raises(CleanupError):
        clean(target)
    result = clean(target, revision=entry["revision"])
    assert result["status"] == "ok" and result["removed_files"] == 2 and result["kept_files"] == 2
    assert foreign.read_bytes() == b"unknown" and stage.path.read_bytes() == b"pen"


def test_restart_and_crash(local):
    interrupted(local, "ocr-stage")
    restart(local, SimpleNamespace(content=sample(local).read_bytes(), cfg=core.default_config()),
            "srt", ("ar", "fr"), True)


def test_scan_budget_orphan_and_partial(local, monkeypatch):
    state = leases.state_directory()
    for i in range(10):
        (state / f"{i}.lock").touch()
    work = ownership.Workspace(local / "work", "preparation", "run")
    for i in range(2):
        child = work.plan.root / str(i)
        with work.producing(child):
            child.write_bytes(b"test")
    work.close()
    child.unlink()
    monkeypatch.setattr(ownership, "LIMIT", 2)
    item, = abandoned.available(strict=True)
    assert abandoned.collect(item).files == 1
    work = ownership.Workspace(local / "again", "preparation", "run")
    work.close()
    work.plan.root.rmdir()
    item, = abandoned.available(strict=True)
    assert item.category == "orphan-record"
    work.plan.root.mkdir()
    assert abandoned.collect(item).status != "ok"
    work.plan.root.rmdir()
    assert abandoned.collect(item).status == "ok"
    assert not abandoned.available()
    for i in range(3):
        (state / f"{i:032d}.resource").touch()
    with pytest.raises(ownership.ScanLimit):
        abandoned.available(strict=True)


@pytest.mark.parametrize("fault", ["missing", "modified"])
@pytest.mark.parametrize("tool", ["7z.exe", "7z.dll"])
def test_helper_hash_and_runtime_leftovers(local, monkeypatch, fault, tool):
    calls = []

    def unpack(args, **kwargs):
        calls.append(args[0])
        for name in components._HELPER_SHA256:
            binary = Path(args[-1]) / name
            if name == tool and fault == "missing":
                continue
            binary.write_bytes(b"safe")
            if name == tool:
                st = binary.stat()
                binary.write_bytes(b"fake")
                os.utime(binary, ns=(st.st_atime_ns, st.st_mtime_ns))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(components.shutil, "which", lambda name: "tar")
    monkeypatch.setattr(components.subprocess, "run", unpack)
    monkeypatch.setattr(components, "_HELPER_SHA256", dict.fromkeys(("7z.exe", "7z.dll"), sha256(b"safe").hexdigest()))
    base = local / "runtime"
    base.mkdir()
    with pytest.raises(components.OcrComponentError, match="helper verification"):
        components._unpack_runtime(base / "one", base / "two", base / "output")
    assert calls == ["tar"] and not list(base.iterdir())


def test_log_bound_release_and_rotation(local, monkeypatch):
    monkeypatch.setattr(diagnostics, "_configuration_error", "")
    log = local / "events.log"
    handler = diagnostics.SharedRotatingFileHandler(log, maxBytes=100, backupCount=3, delay=True)
    monkeypatch.setattr(logging.getLogger(diagnostics.LOGGER_NAME), "handlers", [handler])
    event = logging.makeLogRecord({"msg": "x"*30})
    try:
        with leases.lease(local, exclusive=True):
            for _ in range(80):
                handler.handle(event)
            assert 100 <= log.stat().st_size <= 132
            assert diagnostics.configuration_error() == "DiagnosticRotationDeferred"
        handler.handle(event)
        assert "Omitted events:" in log.read_text()
        for _ in range(11):
            handler.handle(event)
        assert len(handler.inactive_logs()) == 3
        assert not diagnostics.configuration_error()
        foreign = Path(str(log) + ".1")
        foreign.write_bytes(b"unknown")
        for _ in range(10):
            handler.handle(event)
        assert foreign.read_bytes() == b"unknown" and log.stat().st_size <= 132
    finally:
        handler.close()


@pytest.mark.parametrize("mode", ["reader", "same-key", "collision"])
def test_interruptible_storage_wait(local, mode, monkeypatch):
    key = local / "cache"
    other = key
    if mode == "collision":
        other = next(local / str(i) for i in range(20000) if managed._key(local / str(i))[:2] == managed._key(key)[:2])
    attempted = threading.Event()
    cancel = threading.Event()

    def check():
        attempted.set()
        if cancel.is_set():
            raise InterruptedError

    def estimate():
        with leases.interruptible(check):
            with leases.lease(key) if mode == "reader" else managed.serialize(other, "cache"):
                return "entered"

    with ThreadPoolExecutor(1) as pool:
        with leases.lease(key, exclusive=True) if mode == "reader" else managed.serialize(key, "cache"):
            future = pool.submit(estimate)
            assert attempted.wait(5)
            cancel.set()
            with pytest.raises(InterruptedError):
                future.result(5)
            cancel.clear()
            monkeypatch.setattr(leases, "WAIT_SECONDS", 0)
            if mode == "reader":
                with pytest.raises(leases.Busy, match="Storage is busy"):
                    estimate()
                monkeypatch.setattr(leases, "WAIT_SECONDS", 5)
            attempted.clear()
            future = pool.submit(estimate)
            assert attempted.wait(5)
            with pytest.raises(TimeoutError):
                future.result(0.12)
            assert not future.done()
        assert future.result(5) == "entered"


@pytest.mark.skipif(os.name != "nt", reason="Windows handle semantics")
def test_delete_sharing_handle(local):
    work = ownership.Workspace(local / "work", "preparation", "run")
    child = work.plan.root / "child"
    with work.producing(child):
        child.write_bytes(b"verified")
    work.close()
    handle = windows._api().CreateFileW(str(child), 0x81, 7, None, 3, 0x00200000, None)
    try:
        assert windows.inspect(handle).size == 8
        result = removal.collect(work.id, work.plan.root, work.category, work.operation)
        print(local.drive, result, "present", list(work.plan.root.iterdir()) if work.plan.root.exists() else "parent gone")
        assert result.files == 1 and result.size == 8 and not child.exists()
        assert (result.status, result.directories) == ("ok", 1)
    finally:
        windows.close(handle)


@pytest.mark.parametrize("error,expected", [(50, [21, 4]), (5, [21]), (32, [21])])
def test_handle_fallback_only_if_unsupported(monkeypatch, error, expected):
    calls = []

    def disposition(handle, operation, *args):
        calls.append(operation)
        return operation == 4

    exc = OSError()
    exc.winerror = error
    monkeypatch.setattr(windows, "_api", lambda: SimpleNamespace(SetFileInformationByHandle=disposition))
    monkeypatch.setattr(windows, "_error", lambda: exc)
    if error == 50:
        windows.dispose(123)
    else:
        with pytest.raises(OSError):
            windows.dispose(123)
    assert calls == expected


@pytest.mark.parametrize("foreign", [False, True])
def test_interrupted_link_promotion(tmp_path, monkeypatch, foreign):
    path = tmp_path / "entry"
    payload = b"synthetic"
    with monkeypatch.context() as patch:
        patch.setattr(publication, "_publish_no_clobber", os.link)
        patch.setattr(managed, "sys", SimpleNamespace(platform="linux"))
        patch.setattr(publication.Stage, "retire", lambda self: None)
        with pytest.raises(ValueError, match="Unsafe filesystem entry"):
            managed.publish(path, payload)
    stage, = tmp_path.glob(".nyx-*.part")
    if foreign:
        stage.rename(tmp_path / "unrelated")
        stage.write_bytes(payload)
    monkeypatch.setattr(managed, "os", SimpleNamespace(name="posix", path=os.path, fstat=os.fstat, fsencode=os.fsencode))
    managed.reconcile(path)
    assert path.read_bytes() == payload
    if foreign:
        assert stage.read_bytes() == (tmp_path / "unrelated").read_bytes() == payload
    else:
        assert not stage.exists() and managed.proven(path, ownership.stamp(path.stat()), "completed")


@pytest.mark.skipif(os.name != "posix", reason="native POSIX move and umask")
@pytest.mark.parametrize("mask", [0o022, 0o077])
def test_player_access_with_no_links(tmp_path, monkeypatch, mask):
    from nyx_ai_translator.storage import recovery
    monkeypatch.setattr(os, "link", lambda *args: pytest.fail("link fallback"))
    previous = os.umask(mask)
    try:
        player = tmp_path / "test.srt"
        publication.publish(b"ok", [player], validate=lambda path: None)
        assert player.stat().st_mode & 0o777 == 0o666 & ~mask
        with pytest.raises(FileExistsError):
            publication.publish(b"other", [player])
        assert player.read_bytes() == b"ok"
        stage = publication.sibling(tmp_path, b"complete")
        assert stage.path.stat().st_mode & 0o077 == 0
        saved = recovery._retain(stage, "saved", b"complete")
        assert saved.suffix == ".recovery" and saved.stat().st_mode & 0o077 == 0
    finally:
        os.umask(previous)


def test_cli_and_menu(local, monkeypatch, capsys):
    from nyx_ai_translator import cli
    path = sample(local)
    answers = iter(["2", str(path), "en", "fr", "7"])
    monkeypatch.setattr(core, "prompt", lambda *args: next(answers))
    monkeypatch.setattr(core, "choose_provider", lambda cfg: "free")
    first = local / "episode.fr.srt"
    translate = core.translate_input_file
    subtitle = core.translate_subtitle_file
    with estimate_guard(), monkeypatch.context() as patch:
        patch.setattr(core, "load_config", core.default_config)
        patch.setattr(core, "configure_diagnostics", lambda *a, **kw: None)
        patch.setattr(core, "translate_input_file", translate)
        patch.setattr(core, "translate_subtitle_file", subtitle)
        patch.setattr(core, "translate_units", lambda units, *args, **kw: {u.id: u.text for u in units})
        core.interactive(core.default_config())
        assert str(first) in capsys.readouterr().out and first.is_file()
        report = local / "folder.json"
        assert cli.main(["--subtitle", str(path), "--from", "en", "--to", "fr", "--provider", "free",
                         "--report-json", str(report)]) == 0
        captured = capsys.readouterr()
        assert "folder runs only" in captured.err and not report.exists()
        assert str(local / "episode.fr.2.srt") in captured.out


def test_programmatic_guard(local, monkeypatch):
    from scripts import verify_phase31b_files as verify
    from phase31_support import ForbiddenAttempt
    source = sample(local / "input")
    monkeypatch.setattr(verify, "_exercise", lambda *args: core.translate_units())
    with pytest.raises(ForbiddenAttempt):
        verify.qualify(source, local / "work")


def test_parallel_estimates(local):
    sample(local)
    script = r"""
from pathlib import Path
import io
from contextlib import redirect_stdout
sys.path.insert(0, str(Path(sys.path[0]) / 'tests'))
from scripts.verify_phase31_estimates import _agent, cli, AgentService, create_app, TestClient, core
from phase31_support import estimate_guard
import platform
platform.system()
path = str(Path.cwd() / 'episode.en.srt')
with estimate_guard():
    print("ready", flush=True)
    sys.stdin.readline()
    if ROLE == 'cli':
        with redirect_stdout(io.StringIO()) as out:
            assert cli.main(['--subtitle',path,'--to','ar','--estimate-only']) == 0
        assert out.getvalue().startswith('estimate: ')
    elif ROLE == 'gui':
        app = create_app(config_loader=core.default_config,job_db_path=Path.cwd()/'gui.sqlite3')
        with TestClient(app,base_url='http://127.0.0.1') as client:
            client.get('/').raise_for_status()
            assert client.post('/api/estimate',json=dict(input_path=path,input_mode='subtitle',
                               target_languages=['ar'])).json()['cues'] == 10
    else:
        service = AgentService(config_loader=core.default_config,allowed_roots=[Path.cwd()])
        assert _agent(service,['estimate','--input',path,'--to','ar'])['result']['units']==10
print("passed", flush=True)
"""
    with ExitStack() as stack:
        jobs = [stack.enter_context(isolated_worker(local, script.replace("ROLE", repr(role))))
                for role in ("cli", "gui", "agent")]
        for job in jobs:
            assert job.stdout.readline().strip() == "ready"
        for job in jobs:
            job.stdin.write("\n")
            job.stdin.flush()
        for job in jobs:
            stdout, stderr = job.communicate(timeout=45)
            assert job.returncode == 0 and "passed" in stdout, stderr


@pytest.mark.parametrize("waiting", ["component", "cache"])
def test_stop_pending_job_during_exclusion(local, waiting, monkeypatch):
    from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
    from nyx_ai_translator.gui.jobs import GuiJobService

    key = local / waiting
    reached = threading.Event()
    lock = leases._lock

    def observed(*args, **kwargs):
        try:
            return lock(*args, **kwargs)
        except leases.Busy:
            reached.set()
            raise

    def translate(*args, **kwargs):
        with leases.lease(key) if waiting == "component" else managed.serialize(key, "cache"):
            pytest.fail("work entered after stop")

    with estimate_guard() as guard:
        jobs = guard.manage_jobs(GuiJobService(core.default_config, translator=translate, db_path=local / "gui.db"))
        job = jobs.submit(GuiJobSpec(input_path=str(sample(local)), provider="free"), enqueue=False)
        monkeypatch.setattr(leases, "_lock", observed)
        with ThreadPoolExecutor(1) as pool:
            with leases.lease(key, exclusive=True) if waiting == "component" else managed.serialize(key, "cache"):
                result = pool.submit(jobs.run_pending, job.id)
                assert reached.wait(8)
                jobs.stop(job.id)
                assert result.result(5).state == JobState.STOPPED


def test_orphan_ocr_record(local, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(publication.Stage, "retire", lambda self: None)
        with abandoned.ocr_stage(local, b"temporary") as stage:
            stage.path.unlink()
            assert not abandoned.available()
    item, = abandoned.available(strict=True)
    assert item.category == "orphan-stage"
    assert abandoned.collect(item).status == "ok"
    assert not abandoned.available(strict=True)


@pytest.mark.skipif(os.name != "nt", reason="real Windows token and owner")
def test_current_playback_token(local):
    import ctypes
    from nyx_ai_translator.playback import _windows_owner as win
    from nyx_ai_translator.playback.sessions import default_playback_cache_root

    root = default_playback_cache_root()
    root.mkdir(parents=True, exist_ok=True)
    for directory in (root.parent, root):
        owner = win._directory_owner_sid(directory)
        assert owner and win.has_playback_owner(directory, lambda: root)
    print("elevated:", bool(ctypes.windll.shell32.IsUserAnAdmin()),
          "default owner:", owner == win._token_sid(win.TOKEN_OWNER))


@pytest.mark.parametrize("foreign", [False, True])
def test_rotation_survives_restart(local, foreign):
    log = local / "nyx.log"

    def write(start, stop):
        handler = diagnostics.SharedRotatingFileHandler(log, maxBytes=24, backupCount=3, encoding="utf8")
        try:
            for i in range(start, stop):
                handler.handle(logging.makeLogRecord({"msg": f"record-{i:04}"}))
                assert not handler.rotation_deferred
            return handler.inactive_logs()
        finally:
            handler.close()

    backups = write(0, 5)
    assert len(backups) == 3
    if foreign:
        for path in backups:
            path.write_bytes(b"unverified")
    later = write(5, 20)
    assert len(later) == 3
    if foreign:
        assert not later.keys() & backups.keys()
        assert all(path.read_bytes() == b"unverified" for path in backups)
    else:
        assert b"record-0018" in (local / "nyx.log.1").read_bytes()
    assert b"record-0019" in log.read_bytes()
    assert len(write(20, 25)) == 3
    assert len(list(local.glob("nyx.log.*"))) == (6 if foreign else 3)


def test_rotation_healthy_sibling_does_not_clear_warning(local, monkeypatch):
    monkeypatch.setattr(diagnostics, "_configuration_error", "")
    handlers = [diagnostics.SharedRotatingFileHandler(local / name, maxBytes=8, backupCount=2)
                for name in ("nyx.log", "nyx-events.jsonl")]
    monkeypatch.setattr(logging.getLogger(diagnostics.LOGGER_NAME), "handlers", handlers)
    event = logging.makeLogRecord({"msg": "long record"})
    try:
        with leases.lease(local, exclusive=True):
            handlers[0].handle(event)
            handlers[0].handle(event)
        handlers[1].handle(event)
        assert diagnostics.configuration_error() == "DiagnosticRotationDeferred"
        other = diagnostics.SharedRotatingFileHandler(local / "nyx.log", maxBytes=8, backupCount=2)
        other.doRollover()
        other.close()
        handlers[0].handle(logging.makeLogRecord({"msg": "ok"}))
        assert diagnostics.configuration_error() == ""
        assert "Omitted events: 1" in (local / "nyx.log").read_text()
    finally:
        for handler in handlers:
            handler.close()


def test_rotation_restarts_in_new_process_and_keeps_unwitnessed_files(local):
    script = """
import logging
from pathlib import Path
from nyx_ai_translator.diagnostics import SharedRotatingFileHandler
log = Path.cwd() / "nyx.log"
handler = SharedRotatingFileHandler(log, maxBytes=24, backupCount=3, encoding="utf8")
for i in range(8):
    handler.handle(logging.makeLogRecord({"msg": f"record-{i:04}"}))
    assert not handler.rotation_deferred
assert len(handler.inactive_logs()) == 3
handler.close()
"""
    for turn in range(3):
        if turn == 2:
            # Incomplete update after interruption. No backup may be adopted.
            backup = {path: path.read_bytes() for path in local.glob("nyx.log.*")}
            proof, = leases.state_directory().glob("*.rotations")
            proof.write_bytes(proof.read_bytes().partition(b"\n")[0] + b"\n{")
        with isolated_worker(local, script) as process:
            _, stderr = process.communicate(timeout=30)
            assert process.returncode == 0, stderr
        assert b"record-0007" in (local / "nyx.log").read_bytes()
        if turn < 2:
            assert len(list(local.glob("nyx.log.*"))) == 3
        else:
            assert all(path.read_bytes() == data for path, data in backup.items())


def test_posix_rotation_link_fallback_preserves_conflict(tmp_path, monkeypatch):
    import errno

    def unsupported(*args):
        raise OSError(errno.ENOSYS, "no native exclusive rename")

    monkeypatch.setattr(publication, "exclusive_move", unsupported)
    monkeypatch.setattr(publication, "sys", SimpleNamespace(platform="linux"))
    source, target = tmp_path / "active", tmp_path / "backup"
    source.write_bytes(b"verified")
    target.write_bytes(b"foreign")
    move = diagnostics.SharedRotatingFileHandler._move_posix
    with pytest.raises(FileExistsError):
        move(source, target, source.stat())
    assert target.read_bytes() == b"foreign" and source.read_bytes() == b"verified"
    free = tmp_path / "free"
    after = move(source, free, source.stat())
    assert not source.exists() and free.read_bytes() == b"verified" and after.st_nlink == 1
