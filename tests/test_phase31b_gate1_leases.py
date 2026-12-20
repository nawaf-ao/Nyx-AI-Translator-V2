"""Separate processes and injected resource consumers, no external services."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError
import os
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest

from nyx_ai_translator import core, data_lifecycle as lifecycle
from nyx_ai_translator.ocr import components, pipeline
from nyx_ai_translator.ocr.config import default_component_dir
from nyx_ai_translator.playback import sessions
from nyx_ai_translator.playback.proxy import MediaProbe
from nyx_ai_translator.storage import leases, removal
from nyx_ai_translator.storage.ownership import Workspace, record_path
from phase31_support import inventory, estimate_guard
from phase31b_support import isolated_worker, managed_cache, managed_download


def test_owner_age_is_irrelevant_and_termination_releases_lease(tmp_path):
    root = tmp_path / "work"
    with isolated_worker(tmp_path, """
from pathlib import Path
from nyx_ai_translator.storage.ownership import Workspace
root = Path.cwd() / "work"
work = Workspace(root, "private", "child")
item = root / "proxy"
item.write_bytes(b"generated")
work.remember(item)
import os
print(work.id, os.getpid(), flush=True)
sys.stdin.readline()
""") as process:
        identifier, pid = process.stdout.readline().split()
        assert len(identifier) == 32 and int(pid) == process.pid
        os.utime(record_path(identifier), (100000, 100000))
        before = inventory(root)
        assert removal.collect(identifier, root, "private", "child").status == "busy"
        assert inventory(root) == before and process.poll() is None
        process.kill()
        process.wait(timeout=15)
    result = removal.collect(identifier, root, "private", "child")
    assert (result.status, result.files, result.directories) == ("ok", 1, 1)
    assert not root.exists() and not record_path(identifier).exists()


def test_competing_collectors_in_separate_processes(tmp_path):
    root = tmp_path / "work"
    work = Workspace(root, "private", "probe")
    work.close()
    outcomes = []

    def race(event, path):
        if event == "pinned" and path == root:
            with isolated_worker(tmp_path, f"""
from pathlib import Path
from nyx_ai_translator.storage.removal import collect
print(collect("{work.id}", Path.cwd() / 'work', "private", "probe").status, flush=True)
""") as process:
                output, _ = process.communicate(timeout=15)
                assert process.returncode == 0
                outcomes.append(output.strip())

    assert removal.collect(work.id, root, "private", "probe", hook=race).status == "ok"
    assert outcomes == ["busy"]


@pytest.fixture
def managed(tmp_path, monkeypatch):
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "data"))
    root = default_component_dir()
    managed_cache(root)
    managed_download(root, monkeypatch)
    return root


def assert_busy(root, category):
    cfg = core.default_config()
    config = root.parents[2] / "test-config"
    before = inventory(root)
    snapshot = lifecycle.inventory(config, cfg)
    entry = next(item for item in snapshot["entries"] if item["id"] == category)
    # Listing is advisory and can coexist with a reader. Only collection
    # requires exclusivity and must immediately report contention.
    assert entry["cleanup_allowed"] and entry["cleanup_status"] == "ok"
    with pytest.raises(lifecycle.CleanupError) as error:
        lifecycle.cleanup(category, confirmed=True, config_root=config, components_root=root, cfg=cfg)
    assert error.value.status == "busy" and inventory(root) == before


def test_ocr_shared_lease_across_processes(managed, tmp_path):
    with isolated_worker(tmp_path, """
from nyx_ai_translator.storage.leases import lease
from nyx_ai_translator.ocr.config import default_component_dir
with lease(default_component_dir() / 'cache'):
    print("ready", flush=True)
    sys.stdin.readline()
""") as worker:
        assert worker.stdout.readline().strip() == "ready"
        with leases.lease(managed / "cache"):
            assert_busy(managed, "ocr-cache")
        assert_busy(managed, "ocr-cache")
    with leases.lease(managed / "cache", exclusive=True):
        with pytest.raises(leases.Busy):
            with leases.lease(managed / "cache", wait=False):
                pytest.fail("nonblocking inventory overlapped cleanup")
        snapshot = lifecycle.inventory(tmp_path, core.default_config())
        row = next(item for item in snapshot["entries"] if item["id"] == "ocr-cache")
        assert row["cleanup_status"] == "busy" and not row["cleanup_allowed"]


def test_inventory_allows_work_and_never_requests_delete_access(managed, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("inventory attempted to acquire a deletion handle")

    def check(event, path):
        if event == "inventory":
            with leases.lease(path, wait=False):
                with pytest.raises(leases.Busy):
                    with leases.lease(path, exclusive=True):
                        pytest.fail("cleanup overlapped listing")

    monkeypatch.setattr(removal, "_open", forbidden)
    for category in ("ocr-cache", "ocr-downloads"):
        row = lifecycle._managed_action(category, tmp_path, managed, core.default_config(),
                                        tmp_path / "db", hook=check)
        assert row["cleanup_allowed"] and row["file_count"]


@pytest.mark.parametrize("consumer", ["ocr", "component", "support"])
def test_starting_work_waits_for_cleanup(managed, tmp_path, monkeypatch, consumer):
    from nyx_ai_translator import diagnostics

    started = threading.Event()
    native_lock = leases._lock

    def observe(fd, exclusive, wait):
        if not exclusive and not wait:
            started.set()
        native_lock(fd, exclusive, wait)

    result = SimpleNamespace(request=SimpleNamespace(language="en"), cues=[], warnings=[])
    monkeypatch.setattr(leases, "_lock", observe)
    logs = tmp_path / "logs"
    logs.mkdir()
    with estimate_guard(), ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(pipeline, "_run_native_pgs_ocr_impl", lambda *args, **kwargs: result)
        monkeypatch.setattr(components, "download_component", lambda *args, **kwargs: result)
        monkeypatch.setattr(diagnostics, "_read_event_files", lambda *args: [])

        def submit():
            if consumer == "ocr":
                return pool.submit(pipeline.run_native_pgs_ocr, tmp_path / "test.sup",
                                   tmp_path / "test.srt", None, {"components_dir": str(managed)})
            if consumer == "component":
                return pool.submit(components.download_windows_runtime_installer,
                                   managed, allow_download=False)
            return pool.submit(diagnostics.support_bundle_preview, logs)

        pending = []

        def check(event, path):
            if event == "inventory":
                pending.append(submit())
                assert started.wait(timeout=5)
                with pytest.raises(TimeoutError):
                    pending[0].result(timeout=0.15)

        if consumer == "support":
            with leases.lease(logs, exclusive=True):
                check("inventory", logs)
        else:
            category = "ocr-cache" if consumer == "ocr" else "ocr-downloads"
            outcome = lifecycle.cleanup(category, confirmed=True, config_root=tmp_path,
                                        components_root=managed, cfg=core.default_config(), _hook=check)
            assert outcome["status"] == "ok" and outcome["removed_files"] > 0
        completed = pending[0].result(timeout=5)
        if consumer == "support":
            assert completed["application_events"] == 0
        else:
            assert completed is result


def test_rotation_defers_while_cleanup_holds_log_directory(tmp_path):
    from nyx_ai_translator import diagnostics

    path = tmp_path / "events.log"
    path.write_bytes(b"original")
    handler = diagnostics.SharedRotatingFileHandler(path, backupCount=2, delay=True)
    try:
        with leases.lease(tmp_path, exclusive=True):
            handler.doRollover()
            assert path.read_bytes() == b"original"
        handler.doRollover()
        assert path.with_suffix(".log.1").read_bytes() == b"original"
    finally:
        handler.close()


def test_leases_cover_recognition_and_extraction(managed, monkeypatch):
    def recognize(*args, **kwargs):
        assert_busy(managed, "ocr-cache")
        raise RuntimeError("injected recognition failure")

    def extract(*args):
        assert_busy(managed, "ocr-downloads")
        raise RuntimeError("injected extraction failure")

    monkeypatch.setattr(pipeline, "_run_native_pgs_ocr_impl", recognize)
    monkeypatch.setattr(components, "find_tesseract_runtime", lambda _: None)
    from dataclasses import replace
    from hashlib import sha256
    path = managed / "test"
    path.write_bytes(b"synthetic")
    for name, symbol in (("download_windows_runtime_installer", "WINDOWS_TESSERACT"),
                         ("download_windows_extractor", "WINDOWS_7ZIP_X64")):
        monkeypatch.setattr(components, symbol, replace(
            getattr(components, symbol), size=9, digest=sha256(b"synthetic").hexdigest()))
        monkeypatch.setattr(components, name, lambda *a, **kw: SimpleNamespace(path=path))
    with estimate_guard():
        with pytest.raises(RuntimeError, match="recognition failure"):
            pipeline.run_native_pgs_ocr(Path("x.sup"), Path("x.srt"), None, {"components_dir": str(managed)})
        with pytest.raises(RuntimeError, match="extraction failure"):
            components.ensure_tesseract_runtime(managed, allow_download=False, allow_install=True,
                                                installer_runner=extract, platform_name="windows",
                                                machine_name="amd64")
    for child in ("cache", "downloads"):
        with leases.lease(managed / child, exclusive=True):
            pass


@pytest.mark.parametrize("user", ["ocr", "stream"])
def test_playback_lease_outlives_close_until_worker_finishes(tmp_path, monkeypatch, user):
    media = tmp_path / "episode.mkv"
    media.write_bytes(b"synthetic")
    monkeypatch.setattr(sessions, "probe_media", lambda _: MediaProbe("mkv", 1, 1, "h264", "aac", 16, 16))
    monkeypatch.setattr(sessions, "discover_subtitles", lambda *_: SimpleNamespace(
        candidates=[], recommended_id=None, confidence="low", explanation=""))
    session = sessions.PlaybackRegistry(cache_root=tmp_path / "playback").create(media)
    gate = threading.Event()
    complete = threading.Event()
    release = session._release_generated_files

    def finish():
        result = release()
        complete.set()
        return result

    monkeypatch.setattr(session, "_release_generated_files", finish)
    if user == "ocr":
        session.ocr_tasks["test"] = SimpleNamespace(close=lambda: None, is_alive=lambda: True,
                                                    join=lambda: gate.wait(timeout=15))
    else:
        assert session.begin_stream()
    try:
        session.close()
        outcome = removal.collect(session._workspace.id, session.cache_root, "playback", session.id)
        assert outcome.status == "busy" and session.cache_root.exists()
    finally:
        gate.set()
        if user == "stream":
            session.end_stream()
    assert complete.wait(15) and not session.cache_root.exists()


def test_log_cleanup_waits_for_support_reader(tmp_path, monkeypatch):
    from nyx_ai_translator import diagnostics

    directory = tmp_path / "logs"
    directory.mkdir()
    seen = []

    def reader(folder, name):
        with pytest.raises(lifecycle.CleanupError) as error:
            lifecycle.cleanup("diagnostic-logs", confirmed=True,
                              config_root=tmp_path, components_root=tmp_path / "components")
        seen.append(error.value.status)
        return []

    monkeypatch.setattr(diagnostics, "_read_event_files", reader)
    diagnostics.support_bundle_preview(directory)
    assert seen == ["busy", "busy"]
