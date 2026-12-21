"""Immediate loss prevention, including successful use after an interrupted run."""
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core, data_lifecycle as lifecycle, diagnostics
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.ocr import pipeline
from nyx_ai_translator.playback import proxy, sessions
from nyx_ai_translator.playback.proxy import MediaProbe
from phase31_support import FIXTURES, estimate_guard, inventory
from phase31b_support import link_directory, victim_tree
from scripts import build_publish_staging as staging


def clean(root, category):
    return lifecycle.cleanup(category, confirmed=True, config_root=root,
                             components_root=root / "components")


def row(root, category):
    result = lifecycle.inventory(root, core.default_config())
    return next(item for item in result["entries"] if item["id"] == category)


def test_staging_rejects_ancestors_redirects_and_incomplete_source(tmp_path, monkeypatch):
    source = tmp_path / "parent" / "source"
    source.mkdir(parents=True)
    (source / "docs").mkdir()
    monkeypatch.setattr(staging, "ROOT_FILES", ("README.md",))
    monkeypatch.setattr(staging, "ROOT_DIRECTORIES", ("docs",))
    destination = tmp_path / "stage"
    with pytest.raises(FileNotFoundError):
        staging.build_publish_staging(source, destination, replace=True)
    assert not destination.exists()
    (source / "README.md").write_text("synthetic", encoding="utf-8")
    victim = tmp_path / "victim"
    before = victim_tree(victim)
    link_directory(victim, tmp_path / "redirect")
    original = inventory(source.parent)
    for target in (source.parent, source, source / "child", victim, tmp_path / "redirect" / "stage"):
        with pytest.raises((ValueError, FileExistsError)):
            staging.build_publish_staging(source, target, replace=True)
        assert inventory(source.parent) == original and inventory(victim) == before
    link_directory(victim, source / "docs" / "outside")
    with pytest.raises(ValueError, match="redirected"):
        staging.build_publish_staging(source, destination)
    assert not destination.exists() and inventory(victim) == before


@pytest.mark.parametrize("category,child", [
    ("central-checkpoints", "checkpoints"), ("central-run-manifests", "run-manifests"),
    ("playback-review-cache", "playback"),
])
def test_generic_cleanup_cannot_remove_recovery_data(tmp_path, monkeypatch, category, child):
    target = tmp_path / child
    victim_tree(target)
    for state in ("running", "paused", "failed", "waiting-agent", "stopped"):
        (target / state).write_bytes(b"synthetic progress")
    before = inventory(target)
    monkeypatch.setattr(lifecycle, "default_playback_cache_root", lambda: target)
    entry = row(tmp_path, category)
    assert not entry["cleanup_allowed"]
    with pytest.raises(ValueError) as exc:
        clean(tmp_path, category)
    assert str(exc.value) == entry["note"] and inventory(target) == before


@pytest.mark.parametrize("child", [".", "checkpoints", "recovery", "other"])
def test_log_override_never_authorizes_cleanup(tmp_path, monkeypatch, child):
    location = tmp_path / child
    before = victim_tree(location)
    monkeypatch.setenv("NYX_LOG_DIR", str(location))
    assert not row(tmp_path, "diagnostic-logs")["cleanup_allowed"]
    with pytest.raises(ValueError):
        clean(tmp_path, "diagnostic-logs")
    assert inventory(location) == before


def test_only_witnessed_unchanged_inactive_rotations_are_removable(tmp_path, monkeypatch):
    directory = tmp_path / "logs"
    directory.mkdir()
    active = directory / "nyx.log"
    handler = diagnostics.SharedRotatingFileHandler(active, maxBytes=12, backupCount=3, encoding="utf-8")
    logger = logging.getLogger(diagnostics.LOGGER_NAME)
    monkeypatch.setattr(logger, "handlers", [handler])
    for text in ("first", "second", "third", "fourth"):
        handler.handle(logging.makeLogRecord({"msg": text, "levelno": logging.INFO}))
    (directory / "foreign").hardlink_to(directory / "nyx.log.2")
    (directory / "nyx.log.3").write_bytes(b"hand edited")
    for name in ("nyx-events.jsonl.1", "nyx-installer-events.jsonl.1", "nyx.log.4", "nyx.log.bak"):
        (directory / name).write_bytes(b"unknown")
    expected = inventory(directory)
    size = (directory / "nyx.log.1").stat().st_size
    del expected["nyx.log.1"]
    assert row(tmp_path, "diagnostic-logs")["file_count"] == 1
    result = clean(tmp_path, "diagnostic-logs")
    assert result["removed_files"] == 1 and result["freed_bytes_approximate"] == size
    assert inventory(directory) == expected and not row(tmp_path, "diagnostic-logs")["cleanup_allowed"]


def test_rotation_of_preexisting_file_does_not_grant_ownership(tmp_path, monkeypatch):
    directory = tmp_path / "logs"
    directory.mkdir()
    active = directory / "nyx.log"
    active.write_bytes(b"unknown contents")
    handler = diagnostics.SharedRotatingFileHandler(active, maxBytes=10, backupCount=3, encoding="utf-8")
    monkeypatch.setattr(logging.getLogger(diagnostics.LOGGER_NAME), "handlers", [handler])
    handler.handle(logging.makeLogRecord({"msg": "hello", "levelno": logging.INFO}))
    assert (directory / "nyx.log.1").read_bytes() == b"unknown contents"
    before = inventory(directory)
    with pytest.raises(ValueError):
        clean(tmp_path, "diagnostic-logs")
    assert inventory(directory) == before


def test_redirected_log_and_playback_bases_are_protected(tmp_path, monkeypatch):
    victim = tmp_path / "victim"
    before = victim_tree(victim)
    for name in ("logs", "playback"):
        link_directory(victim, tmp_path / name)
    monkeypatch.setattr(lifecycle, "default_playback_cache_root", lambda: tmp_path / "playback")
    for category in ("diagnostic-logs", "playback-review-cache"):
        assert not row(tmp_path, category)["cleanup_allowed"]
        with pytest.raises(ValueError):
            clean(tmp_path, category)
    assert inventory(victim) == before


def test_settings_export_requires_fresh_destination(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path)
    source = core.config_path()
    source.write_bytes(b"private")
    alias = tmp_path / "alias.json"
    alias.hardlink_to(source)
    output = tmp_path / "export.json"
    with estimate_guard(), TestClient(create_app(config_loader=core.default_config)) as client:
        client.get("/")
        def export(path):
            return client.post("/api/settings/export", json={"path": str(path)})
        assert export(output).status_code == 200
        before = inventory(tmp_path)
        for candidate in (source, alias, output, core.config_backup_path(), output.with_suffix(".txt")):
            assert export(candidate).status_code == 400
            assert inventory(tmp_path) == before
        assert not core.config_backup_path().exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell profile guard")
@pytest.mark.parametrize("redirect", [False, True])
def test_uninstall_profile_guard_only(tmp_path, redirect):
    # The child must never receive application or shortcut removal commands.
    source = Path(__file__).parents[1] / "uninstall-windows-full.ps1"
    plan, marker, _ = source.read_text(encoding="utf-8").partition("$InstallRoot =")
    assert marker and "Remove-Item -LiteralPath $DesktopLink" not in plan
    script = tmp_path / "preferences.ps1"
    script.write_text(plan + "\nRemove-NyxSavedPreferences\n", encoding="utf-8")
    root = tmp_path / "Nyx-AI-Translator"
    victim = tmp_path / "victim"
    victim_tree(victim)
    if redirect:
        link_directory(victim, root)
    else:
        root.mkdir()
    config = root / "config.json"
    config.write_text(json.dumps(core.default_config()), encoding="utf-8")
    (root / "config.json.bak").write_bytes(b"unrecognized")
    victim_tree(root / "recovery")
    if not redirect:
        link_directory(victim, root / "other")
    expected_profile = inventory(root)
    if not redirect:
        del expected_profile["config.json"]
    before = inventory(victim)
    component = tmp_path / "local" / "Nyx-AI-Translator"
    components = victim_tree(component)
    env = dict(os.environ, APPDATA=str(tmp_path), LOCALAPPDATA=str(component.parent))
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(script)],
        env=env, capture_output=True, timeout=20, check=False,
    )
    assert result.returncode == 0
    assert inventory(root) == expected_profile
    assert config.exists() is redirect
    assert inventory(victim) == before and inventory(component) == components
    assert (root / "config.json.bak").read_bytes() == b"unrecognized"
    assert (root / "recovery" / "sentinel").read_bytes() == b"private synthetic data"


@pytest.fixture
def playback(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    media = tmp_path / "episode.mkv"
    media.write_bytes(b"synthetic")
    monkeypatch.setattr(sessions, "probe_media", lambda _: MediaProbe("mkv", 1, 1, "h264", "aac", 16, 16))
    monkeypatch.setattr(sessions, "discover_subtitles", lambda *_: SimpleNamespace(
        candidates=[], recommended_id=None, confidence="low", explanation=""))
    registry = sessions.PlaybackRegistry(maximum=2, ttl_seconds=60)
    yield registry, media
    registry.shutdown()


def test_relocated_user_prefix_opens_playback_via_gui(playback, monkeypatch, tmp_path):
    _, media = playback
    real = tmp_path / "relocated"
    real.mkdir()
    prefix = tmp_path / "profile"
    link_directory(real, prefix)
    for name in ("LOCALAPPDATA", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(prefix))
    root = sessions.default_playback_cache_root()
    assert root.parent.parent == real.resolve()
    with estimate_guard(), TestClient(create_app(config_loader=core.default_config)) as client:
        client.get("/")
        response = client.post("/api/playback/open", json={"media_path": str(media)})
        assert response.status_code == 200
        session_id = response.json()["session_id"]
        assert (root / session_id / "media").is_dir()
        assert client.delete(f"/api/playback/{session_id}").status_code == 200
        assert not (root / session_id).exists()


@pytest.mark.parametrize("component", ["app", "playback", "session"])
def test_managed_redirect_is_refused_without_touching_target(playback, tmp_path, monkeypatch, component):
    registry, media = playback
    root = sessions.default_playback_cache_root()
    victim = tmp_path / "victim"
    before = victim_tree(victim)
    link = {"app": root.parent, "playback": root, "session": root / "collision"}[component]
    link.parent.mkdir(parents=True, exist_ok=True)
    link_directory(victim, link)
    monkeypatch.setattr(sessions.secrets, "token_urlsafe", lambda _: "collision")
    with pytest.raises(ValueError, match=sessions.UNSAFE_CACHE):
        registry.create(media)
    assert registry.active_count == 0
    if component != "session":
        assert lifecycle._playback_usage(root) == (None, None, False)
    assert inventory(victim) == before


# Synthetic binary SIDs. The group values are S-1-5-32-544 and S-1-5-32-545.
ADMINISTRATORS = bytes.fromhex("01 02 000000000005 20000000 20020000")
UNRELATED = bytes.fromhex("01 02 000000000005 20000000 21020000")
TEST_USER = bytes.fromhex("01 05 000000000005 15000000 01000000 02000000 03000000 e9030000")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows token queries")
def test_local_playback_token_sids(tmp_path):
    from nyx_ai_translator.playback import _windows_owner as win

    user = win._token_sid(win.TOKEN_USER)
    owner = win._token_sid(win.TOKEN_OWNER)
    assert user and owner
    assert isinstance(win._group_attributes(ADMINISTRATORS), int)
    fresh = tmp_path / "created"
    fresh.mkdir()
    assert win._directory_owner_sid(fresh) in (user, owner)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows owner SID check")
@pytest.mark.parametrize("case", ["user", "elevated", "after-install", "filtered"])
def test_playback_accepts_windows_owners(playback, monkeypatch, case):
    from nyx_ai_translator.playback import _windows_owner as win

    registry, media = playback
    root = sessions.default_playback_cache_root()
    tokens = {1: TEST_USER, 4: ADMINISTRATORS if case == "elevated" else TEST_USER}
    if case in ("after-install", "filtered"):
        root.mkdir(parents=True)

    def owner(path):
        if case == "elevated" or (case in ("after-install", "filtered") and path in (root.parent, root)):
            return ADMINISTRATORS
        return TEST_USER

    import ctypes

    # Exercise the native variable-length group layout, including pointer alignment.
    flags = win.SE_GROUP_USE_FOR_DENY_ONLY if case == "filtered" else win.SE_GROUP_ENABLED
    sids = [ctypes.create_string_buffer(value) for value in (UNRELATED, ADMINISTRATORS)]
    offset = win._TokenGroups.groups.offset
    data = ctypes.create_string_buffer(offset + 2 * ctypes.sizeof(win._SidAndAttributes))
    win.wintypes.DWORD.from_buffer(data).value = 2
    groups = (win._SidAndAttributes * 2).from_buffer(data, offset)
    for index, sid in enumerate(sids):
        groups[index].sid = ctypes.addressof(sid)
        groups[index].attributes = flags if index else 0
    monkeypatch.setattr(win, "_token_buffer", lambda kind: data if kind == win.TOKEN_GROUPS else None)
    monkeypatch.setattr(win, "_token_sid", tokens.__getitem__)
    monkeypatch.setattr(win, "_directory_owner_sid", owner)
    session = registry.create(media)
    assert session.cache_root.is_dir()
    assert lifecycle._playback_usage(root) == (0, 0, False)
    assert registry.delete(session.id)
    assert not session.cache_root.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows owner SID check")
@pytest.mark.parametrize("component", ["app", "playback", "session"])
@pytest.mark.parametrize("untrusted", [UNRELATED, None], ids=["unrelated", "unknown"])
def test_unverified_playback_owner_refused(playback, monkeypatch, component, untrusted):
    from nyx_ai_translator.playback import _windows_owner as win

    registry, media = playback
    root = sessions.default_playback_cache_root()
    unverified = {"app": root.parent, "playback": root, "session": root / "probe"}[component]
    checked = []

    def owner(path):
        checked.append(path)
        return untrusted if path == unverified else TEST_USER

    monkeypatch.setattr(sessions.secrets, "token_urlsafe", lambda _: "probe")
    monkeypatch.setattr(win, "_directory_owner_sid", owner)
    monkeypatch.setattr(win, "_token_sid", {1: TEST_USER, 4: ADMINISTRATORS}.__getitem__)
    with pytest.raises(ValueError, match=sessions.UNSAFE_CACHE):
        registry.create(media)
    assert checked[-1] == unverified
    assert not (root / "probe" / "media").exists()
    assert registry.active_count == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows owner SID check")
@pytest.mark.parametrize("case", [
    "session", "custom", "foreign-profile", "non-member", "disabled-group", "disabled-owner",
])
def test_installer_owner_exception_is_limited_to_default_parents(playback, monkeypatch, case):
    from nyx_ai_translator.playback import _windows_owner as win

    registry, media = playback
    root = sessions.default_playback_cache_root()
    if case == "custom":
        registry.cache_root = media.parent / "custom"

    def owner(path):
        if path == root.parent.parent:
            return UNRELATED if case == "foreign-profile" else TEST_USER
        return ADMINISTRATORS

    monkeypatch.setattr(win, "_directory_owner_sid", owner)
    flags = {"non-member": 0, "disabled-group": 1, "disabled-owner": 1}
    monkeypatch.setattr(win, "_group_attributes", lambda sid: flags.get(case, win.SE_GROUP_USE_FOR_DENY_ONLY))
    monkeypatch.setattr(win, "_token_sid", lambda kind: (
        ADMINISTRATORS if kind == win.TOKEN_OWNER and case == "disabled-owner" else TEST_USER
    ))
    if case in ("foreign-profile", "non-member", "disabled-group", "disabled-owner"):
        assert not win.has_playback_owner(root.parent, lambda: root)
        assert not win.has_playback_owner(root, lambda: root)
    with pytest.raises(ValueError, match=sessions.UNSAFE_CACHE):
        registry.create(media)
    assert registry.active_count == 0


def test_playback_inventory_counts_files_without_following_junctions(playback, monkeypatch, tmp_path):
    root = sessions.default_playback_cache_root()
    directory = root / "old" / "media"
    directory.mkdir(parents=True)
    (directory / "proxy.mp4").write_bytes(b"proxy")
    victim = tmp_path / "victim"
    before = victim_tree(victim)
    link_directory(victim, root / "redirect")
    entry = row(tmp_path, "playback-review-cache")
    assert (entry["size_bytes"], entry["file_count"]) == (5, 1)
    assert not entry["size_truncated"] and not entry["cleanup_allowed"]
    with pytest.raises(ValueError, match="Unsaved drafts"):
        clean(tmp_path, "playback-review-cache")
    assert inventory(victim) == before and (directory / "proxy.mp4").read_bytes() == b"proxy"
    monkeypatch.setattr(lifecycle, "MAX_INVENTORY_FILES", 2)
    limited = row(tmp_path, "playback-review-cache")
    assert limited["size_truncated"] and limited["file_count"] == 0


def test_playback_safety_guidance_is_localized():
    locales = Path(core.__file__).parent / "gui" / "static" / "locales"
    for lang in ("en", "ar"):
        strings = json.loads((locales / f"{lang}.json").read_bytes())["strings"]
        for key in (sessions.UNSAFE_CACHE, sessions.SESSIONS_FULL, "Partial size estimate"):
            assert strings[key] and (strings[key] == key) is (lang == "en")


def dirty_document(session, media):
    source = media.with_suffix(".srt")
    source.write_bytes((FIXTURES / "ten.srt").read_bytes())
    document = session.document(session.add_subtitle(source).id)
    document.patch("1", "Unsaved draft", 0)
    return document


def test_dirty_playback_capacity_ttl_shutdown_and_clean_eviction(playback):
    registry, media = playback
    dirty = registry.create(media)
    assert dirty.cache_root.is_relative_to(media.parent)
    document = dirty_document(dirty, media)
    draft = document._draft_path
    before = draft.read_bytes()
    dirty.last_accessed = 0
    registry.prune()
    assert registry.active_count == 1
    clean_session = registry.create(media)
    proxy = clean_session.preparation.output_path
    assert proxy != media
    with clean_session._workspace.producing(proxy):
        proxy.write_bytes(b"generated")
    third = registry.create(media)
    assert not clean_session.cache_root.exists()
    assert registry.get(dirty.id) is dirty
    dirty_document(third, media)
    with pytest.raises(ValueError, match="restart SubNyx") as error:
        registry.create(media)
    assert str(error.value) == sessions.SESSIONS_FULL
    assert registry.active_count == 2
    assert registry.delete(dirty.id)
    registry.shutdown()
    assert draft.read_bytes() == before and not third.cache_root.exists()
    assert media.read_bytes() == b"synthetic"


@pytest.mark.parametrize("relocated", [True, False])
def test_proxy_worker_publishes_and_releases_only_its_own_output(playback, monkeypatch, tmp_path, relocated):
    registry, media = playback
    if relocated:
        real = tmp_path / "real"
        real.mkdir()
        prefix = tmp_path / "relocated"
        link_directory(real, prefix)
        for name in ("LOCALAPPDATA", "XDG_CACHE_HOME"):
            monkeypatch.setenv(name, str(prefix))
    session = registry.create(media)
    worker = session.preparation
    assert worker.output_path.is_relative_to(session.cache_root)
    monkeypatch.setattr(proxy, "find_executable", lambda _: "injected")
    monkeypatch.setattr(proxy, "probe_media", lambda _: session.probe)

    def launch(command, **kwargs):
        Path(command[-1]).write_bytes(b"generated proxy")
        return SimpleNamespace(stdout=[], wait=lambda: 0, poll=lambda: 0)

    monkeypatch.setattr(proxy.subprocess, "Popen", launch)
    worker.start()
    worker.join()
    assert worker.ready_path == worker.output_path and worker.output_path.read_bytes() == b"generated proxy"
    assert registry.delete(session.id)
    assert not session.cache_root.exists() and media.read_bytes() == b"synthetic"


def test_unknown_files_in_private_storage_survive_close(playback):
    registry, media = playback
    session = registry.create(media)
    victim = session.cache_root / "media"
    before = victim_tree(victim)
    registry.delete(session.id)
    assert inventory(victim) == before

    with core._private_workspace("translation") as workspace:
        file = workspace / "episode.ocr.en.srt"
        core.ownership.write_output(file, b"generated")
        file.write_bytes(b"corrected by hand")
        expected = victim_tree(workspace)
    assert inventory(workspace) == expected


def test_replaced_session_workspace_survives_close(playback):
    registry, media = playback
    session = registry.create(media)
    session.cache_root.rename(media.parent / "original")
    before = victim_tree(session.cache_root)
    registry.delete(session.id)
    assert inventory(session.cache_root) == before


def test_child_environment_is_isolated(tmp_path):
    code = """import os, pathlib
for key in ('APPDATA','LOCALAPPDATA','HOME','USERPROFILE','XDG_DATA_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME'):
    assert pathlib.Path(os.environ[key]).resolve().is_relative_to(pathlib.Path.cwd().parent)
assert os.environ['PYTHON_KEYRING_BACKEND'] == 'keyring.backends.fail.Keyring'
assert not os.environ.get('NYX_OCR_COMPONENTS_DIR')
"""
    subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, check=True, timeout=15)


@pytest.fixture
def derived(tmp_path, monkeypatch):
    from nyx_ai_translator.ocr.models import OcrCue
    from nyx_ai_translator.ocr.reconstruct import serialize_ocr_srt

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(core.tempfile, "tempdir", str(scratch))
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False, context_memory="none")
    cfg["ocr"].update(enabled=True, language="English", allow_download=False, install_confirmed=False,
                      keep_intermediate=True, components_dir=str(tmp_path / "components"))
    fixture = core.parse_subtitle_text((FIXTURES / "ten.srt").read_text(encoding="utf-8"), ".srt")
    cues = [OcrCue(i, i*2000, i*2000+1000, f"Where is train {i}?") for i in range(1, len(fixture.units)+1)]
    assert len(cues) == 10
    recognized = []
    monkeypatch.setattr(pipeline, "ensure_tesseract_runtime", lambda *a, **kw: SimpleNamespace(version="5.5"))
    model = SimpleNamespace(sha256="mock", spec=SimpleNamespace(name="English"), path=tmp_path / "fixture")
    monkeypatch.setattr(pipeline, "resolve_language_model", lambda *a, **kw: model)
    monkeypatch.setattr(pipeline, "ocr_timeline", lambda *_: ([], None))
    monkeypatch.setattr(pipeline, "recognize_rendered_cues", lambda *a, **kw: recognized.append(1))
    monkeypatch.setattr(pipeline, "ocr_results_to_cues", lambda *a: (cues, {}))
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kw: None)
    text = serialize_ocr_srt(cues).encode("utf-8")

    def extract(video, track, folder):
        path = folder / ("episode.track0.sup" if track.kind == "image" else "episode.track0.srt")
        core.ownership.write_output(path, b"PG" if track.kind == "image" else text)
        return path

    monkeypatch.setattr(core, "extract_embedded_subtitle", extract)
    def run(kind, dispatch, target="ar", **options):
        path = tmp_path / ("episode.sup" if kind == "sup" else "episode.mkv")
        if not path.exists():
            path.write_bytes(b"PG")
        codec = "subrip" if kind == "text" else "hdmv_pgs_subtitle"
        track = SubtitleTrack(2, 0, None, codec, "eng")
        monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [track])
        local = core.translate_external_image_subtitle if kind == "sup" else core.translate_video_file
        if kind != "sup":
            options["track_choice"] = "0"
        translator = core.translate_subtitle_file
        def check_working(working, *args, **kwargs):
            assert working.is_relative_to(scratch) and working.read_bytes() == text
            assert working.name == ("episode.track0.srt" if kind == "text" else "episode.ocr.en.srt")
            return translator(working, *args, **kwargs)
        try:
            with estimate_guard(), pytest.MonkeyPatch.context() as patch:
                patch.setattr(core, "translate_subtitle_file", check_working)
                patch.setattr(core, "translate_units", dispatch)
                return local(path, "en", target, "free", cfg, **options)
        finally:
            assert not list(scratch.iterdir())
            assert path.read_bytes() == b"PG"
    return SimpleNamespace(run=run, cfg=cfg, recognized=recognized, content=text)


def translated(units, _source, target, *args, **kwargs):
    return {unit.id: (f"أين القطار {unit.id}؟" if target == "ar" else f"Où est le train {unit.id} ?")
            for unit in units}


@pytest.mark.parametrize("kind", ["sup", "pgs", "text"])
@pytest.mark.parametrize("explicit", [True, False])
def test_interrupted_work_reuses_only_pending_units(derived, tmp_path, kind, explicit):
    sentinel = tmp_path / "episode.ocr.en.srt"
    sentinel.write_bytes(b"corrected by hand")
    directory = tmp_path / ("override" if explicit else ".nyx-progress")
    options = {"resume": True, "checkpoint_dir": directory if explicit else None}
    def interrupt(units, *args, checkpoint_callback, **kwargs):
        assert len(units) == 10
        checkpoint_callback(translated(units[:3], *args))
        raise RuntimeError("interrupted after three")
    with pytest.raises(RuntimeError, match="interrupted after three"):
        derived.run(kind, interrupt, **options)
    checkpoint, = directory.glob("*.translate_state.json")
    state = core.load_checkpoint(checkpoint)
    assert set(state["translations"]) == {"1", "2", "3"}
    assert not Path(state["input_path"]).exists()
    pending = []
    def resume(units, *args, **kwargs):
        pending.extend(unit.id for unit in units)
        return translated(units, *args)
    result = derived.run(kind, resume, **options)
    assert pending == [str(i) for i in range(4, 11)]
    assert len(core.load_checkpoint(checkpoint)["translations"]) == 10
    assert result.is_file() and sentinel.read_bytes() == b"corrected by hand"
    if kind != "text":
        assert derived.recognized == [1]
        assert (tmp_path / "episode.ocr.en.2.srt").read_bytes() == derived.content
        assert not (tmp_path / "episode.ocr.en.3.srt").exists()
    if explicit:
        assert not (tmp_path / ".nyx-progress").exists()


@pytest.mark.parametrize("fail", [True, False])
def test_retained_ocr_stage_location_and_cleanup(tmp_path, monkeypatch, fail):
    from nyx_ai_translator.reports import editing

    private = tmp_path / "private"
    private.mkdir()
    working = private / "episode.ocr.en.srt"
    working.write_bytes((FIXTURES / "ten.srt").read_bytes())
    base = tmp_path / "episode.sup"
    base.write_bytes(b"PG")
    expected = inventory(tmp_path)
    publish = editing.publish_translation_no_clobber

    def check_stage(stage, destination):
        assert stage.parent == destination.parent == tmp_path
        assert stage.name.startswith(".nyx-ocr-") and stage.name.endswith(".srt.tmp")
        assert stage.read_bytes() == working.read_bytes()
        if fail:
            raise OSError("injected publication failure")
        publish(stage, destination)

    monkeypatch.setattr(editing, "publish_translation_no_clobber", check_stage)
    if fail:
        with pytest.raises(OSError, match="injected publication failure"):
            core._retain_ocr_source(working, base, False)
    else:
        assert core._retain_ocr_source(working, base, False) == tmp_path / working.name
        expected[working.name] = expected[f"private/{working.name}"]
    assert inventory(tmp_path) == expected


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DACL inheritance")
def test_retained_ocr_inherits_media_folder_permissions(tmp_path):
    # Give only the new test folder a distinct inheritable rule for the
    # current user. Compare DACLs locally without printing SIDs or paths.
    media = tmp_path / "media"
    media.mkdir()
    working = tmp_path / "episode.ocr.en.srt"
    working.write_bytes((FIXTURES / "ten.srt").read_bytes())

    def powershell(script):
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "$ErrorActionPreference = 'Stop'; " + script],
            cwd=tmp_path, capture_output=True, timeout=20, check=False,
        )
        assert result.returncode == 0

    powershell("""
        $acl = Get-Acl -LiteralPath media
        $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
        $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
            $user, 'ReadAttributes', 'ObjectInherit', 'InheritOnly', 'Allow')
        $acl.AddAccessRule($rule)
        Set-Acl -LiteralPath media -AclObject $acl
    """)
    base = media / "episode.sup"
    base.write_bytes(b"PG")
    retained = core._retain_ocr_source(working, base, False)
    assert retained.read_bytes() == working.read_bytes()
    powershell("""
        function Get-TestDacl($name) {
            (Get-Acl -LiteralPath $name).GetSecurityDescriptorSddlForm('Access')
        }
        $control = Get-TestDacl 'media/episode.sup'
        if ($control -eq (Get-TestDacl 'episode.ocr.en.srt')) { exit 2 }
        if ($control -ne (Get-TestDacl 'media/episode.ocr.en.srt')) { exit 3 }
    """)


@pytest.mark.parametrize("kind", ["sup", "pgs"])
@pytest.mark.parametrize("existing", ["edited", "identical", "absent", "hardlink"])
def test_repeated_ocr_target_reuses_exact_safe_bytes(derived, tmp_path, kind, existing):
    first = tmp_path / "episode.ocr.en.srt"
    if existing != "absent":
        first.write_bytes(b"manual" if existing == "edited" else derived.content)
    if existing == "hardlink":
        (tmp_path / "unrelated").hardlink_to(first)
    retained = first if existing in {"absent", "identical"} else tmp_path / "episode.ocr.en.2.srt"
    for target in ("ar", "fr"):
        trace = {}
        output = derived.run(kind, translated, target, trace=trace)
        assert output == tmp_path / f"episode.{target}.srt" and output.is_file()
        assert trace["ocr"]["artifacts"]["source_srt"] == str(retained)
        assert retained.read_bytes() == derived.content
        assert trace["ocr"]["cache_hit"] is (target == "fr")
    assert first.read_bytes() == (b"manual" if existing == "edited" else derived.content)
    assert set(tmp_path.glob("episode.ocr.*.srt")) == {first, retained}
    assert derived.recognized == [1]


@pytest.mark.parametrize("kind", ["sup", "pgs"])
def test_disabled_retention_failure_and_success(derived, tmp_path, kind):
    derived.cfg["ocr"]["keep_intermediate"] = False
    sentinel = tmp_path / "episode.ocr.en.srt"
    sentinel.write_bytes(b"hand edited")
    def fail(*args, **kwargs):
        raise RuntimeError("synthetic failure")
    with pytest.raises(RuntimeError, match="synthetic failure"):
        derived.run(kind, fail)
    trace = {}
    assert derived.run(kind, translated, trace=trace).is_file()
    assert "source_srt" not in trace["ocr"]["artifacts"]
    assert sentinel.read_bytes() == b"hand edited"
    assert list(tmp_path.glob("episode.ocr.*.srt")) == [sentinel]
