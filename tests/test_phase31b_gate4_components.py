"""Synthetic component payloads only. No executable is invoked."""
from dataclasses import replace
from hashlib import sha256
import io
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from nyx_ai_translator import data_lifecycle
from nyx_ai_translator.ocr import components as ocr, managed
from phase31_support import estimate_guard
from phase31b_support import link_directory

SETUP = b"synthetic installer"
HELPER = b"synthetic extractor"
INSTALLER = Path(ocr.WINDOWS_TESSERACT.url).name
EXTRACTOR = Path(ocr.WINDOWS_7ZIP_X64.url).name


@pytest.fixture
def setup(tmp_path, monkeypatch):
    ocr.platform.system()
    root = tmp_path / "custom"
    for name, payload in (("WINDOWS_TESSERACT", SETUP), ("WINDOWS_7ZIP_X64", HELPER)):
        monkeypatch.setattr(ocr, name, replace(getattr(ocr, name), size=len(payload), digest=sha256(payload).hexdigest()))
    monkeypatch.setattr(ocr, "find_tesseract_runtime", lambda _: None)
    monkeypatch.setattr(ocr, "_runtime_version", lambda exe: "5.5" if exe.read_bytes() == b"runtime" else None)
    transfers = []

    def download(url):
        transfers.append(url)
        return io.BytesIO({ocr.WINDOWS_TESSERACT.url: SETUP, ocr.WINDOWS_7ZIP_X64.url: HELPER}[url])

    def install(runner, allow_download=True, allow_install=True):
        return ocr.ensure_tesseract_runtime(
            root, allow_download=allow_download, allow_install=allow_install,
            installer_runner=runner, platform_name="Windows", machine_name="amd64",
        )

    def clean():
        return data_lifecycle.cleanup("ocr-downloads", confirmed=True, components_root=root,
                                      config_root=tmp_path / "cfg")

    extract_with_doubles = ocr._extract_windows_runtime
    with estimate_guard(), monkeypatch.context() as local:
        local.setitem(ocr.download_component.__kwdefaults__, "open_url", download)
        yield SimpleNamespace(root=root, transfers=transfers, install=install, clean=clean,
                              extract=extract_with_doubles,
                              runtime=root / "runtime" / ocr.WINDOWS_TESSERACT_RUNTIME_LAYOUT,
                              downloads=managed.resource(root, "downloads"))


def runner(setup, helper, staging):
    assert setup.read_bytes() == SETUP and helper.read_bytes() == HELPER
    assert staging.is_dir() and not list(staging.iterdir())
    (staging / "tesseract.exe").write_bytes(b"runtime")
    return 0


def test_second_caller_reuses_verified_runtime(setup, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from nyx_ai_translator.storage import leases
    monkeypatch.setattr(leases, "WAIT_SECONDS", 0.01)
    running = threading.Event()
    waiting = threading.Event()
    installed = []

    def find(root):
        if running.is_set() and not installed:
            waiting.set()
        return installed[0] if installed else None

    def extract(*args):
        running.set()
        assert waiting.wait(10)
        # Hold the install lock for several polls past the cleanup timeout.
        threading.Event().wait(0.2)
        return runner(*args)

    install = ocr._install_verified

    def publish(*args):
        installed.append(install(*args))
        return installed[0]

    monkeypatch.setattr(ocr, "find_tesseract_runtime", find)
    monkeypatch.setattr(ocr, "_install_verified", publish)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(setup.install, extract)
        assert running.wait(10)
        second = pool.submit(setup.install, extract)
        assert first.result(15) is second.result(15)
    assert len(installed) == 1 and len(setup.transfers) == 2


def test_blocked_registration_stops_new_runtime_downloads(setup):
    with managed.policy({"_block_enrollment": True}):
        with pytest.raises(ocr.OcrComponentError, match="dedicated, unredirected"):
            setup.install(lambda *a: pytest.fail("unexpected extraction"))
    assert not setup.transfers
    assert not setup.downloads.parent.exists() and not setup.runtime.parent.exists()


def test_download_cleanup_excludes_legacy_partials_models_and_runtime(setup):
    c = setup
    original = {}
    for relative in ("Downloads/old.txt", f"downloads/{INSTALLER}.part", "tessdata/model", "runtime/old/exe"):
        path = c.root / relative
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(relative.encode())
        original[path] = sha256(path.read_bytes()).digest()

    def observe(installer, helper, staging):
        with pytest.raises(data_lifecycle.CleanupError, match="in use"):
            c.clean()
        assert installer.parent != c.downloads and helper.parent != c.downloads
        (c.downloads / INSTALLER).read_bytes()
        return runner(installer, helper, staging)

    installed = c.install(observe)
    assert len(c.transfers) == 2 and installed.executable.parent == c.runtime
    assert c.clean()["removed_files"] == 4
    assert not list(c.downloads.iterdir())
    assert installed.executable.read_bytes() == b"runtime"
    assert original == {path: sha256(path.read_bytes()).digest() for path in original}


@pytest.mark.parametrize("name", [INSTALLER, EXTRACTOR])
@pytest.mark.parametrize("fault", ["size", "digest", "parent", "replace"])
def test_reverify_both_inputs_after_acquisition(setup, monkeypatch, name, fault):
    c = setup
    original = ocr.download_windows_extractor
    invoked = []

    def replace_input(*args, **kwargs):
        component = original(*args, **kwargs)
        path = c.downloads / name
        data = path.read_bytes()
        if fault == "parent":
            c.downloads.rename(c.root / "moved")
            c.downloads.mkdir()
            (c.downloads / INSTALLER).write_bytes(SETUP)
            (c.downloads / EXTRACTOR).write_bytes(HELPER)
        if fault == "replace":
            path.rename(c.root / "before")
        path.write_bytes(b"x" if fault == "size" else b"x" * len(data))
        return component

    monkeypatch.setattr(ocr, "download_windows_extractor", replace_input)
    with pytest.raises(ocr.OcrComponentError, match="verification"):
        c.install(lambda *a: invoked.append(a))
    assert not invoked and not c.runtime.exists()
    assert not list(c.runtime.parent.glob(".nyx-*"))
    with pytest.raises(data_lifecycle.CleanupError):
        c.clean()
    assert (c.downloads / name).read_bytes().startswith(b"x")


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 deny-write/delete sharing")
def test_pinned_working_files_cannot_change_during_runner(setup):
    c = setup

    def attempt(installer, helper, staging):
        for path in (installer, helper):
            with pytest.raises(PermissionError):
                path.write_bytes(b"changed")
            with pytest.raises(PermissionError):
                path.rename(path.with_suffix(".old"))
        with pytest.raises(PermissionError):
            installer.parent.rename(c.root / "moved")
        c.downloads.rename(c.root / "other")
        c.downloads.mkdir()
        (c.downloads / INSTALLER).write_bytes(b"substitute")
        return runner(installer, helper, staging)

    assert c.install(attempt).executable.read_bytes() == b"runtime"


def test_occupied_runtime_never_downloads_or_extracts_even_on_retry(setup, monkeypatch):
    c = setup
    c.runtime.mkdir(parents=True)
    executable = c.runtime / "tesseract.exe"
    executable.write_bytes(b"existing but detection timed out")
    (c.runtime / "user.dll").write_bytes(b"user")
    monkeypatch.setattr(ocr, "download_windows_runtime_installer",
                        lambda *a, **kw: pytest.fail("unexpected acquisition"))
    for _ in range(3):
        with pytest.raises(ocr.OcrComponentError, match="An existing OCR runtime was preserved"):
            c.install(lambda *a: pytest.fail("unexpected extraction"))
        assert list(c.runtime.parent.iterdir()) == [c.runtime]
        assert executable.read_bytes() == b"existing but detection timed out"
        assert (c.runtime / "user.dll").read_bytes() == b"user"
    assert not c.transfers and not c.downloads.exists()


@pytest.mark.parametrize("fault", ["failure", "exception", "version", "missing", "redirect", "race"])
def test_unverified_runtime_and_original_survive_every_failure(setup, tmp_path, fault):
    c = setup
    victim = tmp_path / "victim"
    victim.mkdir()
    sentinel = victim / "user.txt"
    sentinel.write_bytes(b"protected")
    calls = []

    def fail(installer, helper, staging):
        calls.append(staging)
        (staging / "data").mkdir()
        (staging / "data/model.bin").write_bytes(b"nested payload")
        if fault == "missing":
            return 0
        (staging / "tesseract.exe").write_bytes(b"runtime")
        if fault == "failure":
            return 7
        if fault == "exception":
            raise RuntimeError("synthetic runner failure")
        if fault == "version":
            (staging / "tesseract.exe").write_bytes(b"bad")
        if fault == "redirect":
            link_directory(victim, staging / "redirect")
        if fault == "race":
            c.runtime.mkdir()
            (c.runtime / "tesseract.exe").write_bytes(b"previous working installation")
            (c.runtime / "user.dll").write_bytes(b"user")
        return 0

    messages = {"exception": "synthetic runner failure", "failure": "exited with code 7",
                "version": "validation failed", "missing": "Missing staged",
                "race": "existing OCR runtime", "redirect": "Cannot verify"}
    for attempt in range(1 if fault in {"redirect", "race"} else 2):
        with pytest.raises(RuntimeError, match=messages[fault]):
            c.install(fail)
        assert len(calls) == attempt + 1
        if fault == "redirect":
            assert (calls[-1] / "redirect").samefile(victim)
        else:
            assert not list(c.runtime.parent.glob(".nyx-*"))
        if fault == "race":
            assert (c.runtime / "user.dll").read_bytes() == b"user"
            assert (c.runtime / "tesseract.exe").read_bytes() == b"previous working installation"
        else:
            assert not c.runtime.exists()
        assert sentinel.read_bytes() == b"protected"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows cleanup retry")
def test_partial_runtime_cleanup_retries_remaining_snapshot(setup, monkeypatch):
    dispose = ocr.removal._dispose
    retired = []

    def interrupt(path, *args):
        if path.parent.name == setup.runtime.name:
            retired.append(path)
            if len(retired) == 2:
                error = PermissionError("synthetic sharing violation")
                error.winerror = 32
                raise error
        dispose(path, *args)

    def fail(installer, helper, staging):
        runner(installer, helper, staging)
        (staging / "test.dll").write_bytes(b"library")
        return 7

    monkeypatch.setattr(ocr.removal, "_dispose", interrupt)
    with pytest.raises(ocr.OcrComponentError, match="exited with code 7"):
        setup.install(fail)
    assert len(retired) == 3 and retired[0] != retired[1] == retired[2]
    assert not list(setup.runtime.parent.iterdir())


def test_unverifiable_output_preserves_runner_failure_and_redirect(setup, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "user.txt"
    sentinel.write_bytes(b"keep")

    def fail(installer, helper, staging):
        link_directory(outside, staging / "redirect")
        raise RuntimeError("original failure")

    with pytest.raises(RuntimeError, match="original failure"):
        setup.install(fail)
    leftover, = setup.runtime.parent.glob(".nyx-*")
    assert (leftover / setup.runtime.name / "redirect").samefile(outside)
    assert sentinel.read_bytes() == b"keep"


def test_validation_failure_never_enrolls_late_files(setup, monkeypatch):
    def fail(executable):
        (executable.parent / "user.txt").write_bytes(b"keep")
        return None

    monkeypatch.setattr(ocr, "_runtime_version", fail)
    with pytest.raises(ocr.OcrComponentError, match="validation failed"):
        setup.install(runner)
    leftover, = setup.runtime.parent.glob(".nyx-*")
    staging = leftover / setup.runtime.name
    assert (staging / "user.txt").read_bytes() == b"keep"
    assert not (staging / "tesseract.exe").exists()


def test_failed_promotion_preserves_other_layout(setup, monkeypatch):
    c = setup
    old = c.root / "runtime/previous/tesseract.exe"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"previous")
    rename = os.rename

    def fail(source, target, *args, **kwargs):
        if target == c.runtime:
            raise OSError("injected promotion failure")
        return rename(source, target, *args, **kwargs)

    monkeypatch.setattr(os, "rename", fail)
    with pytest.raises(ocr.OcrComponentError, match="promote"):
        c.install(runner)
    assert old.read_bytes() == b"previous" and not c.runtime.exists()
    assert not list(c.runtime.parent.glob(".nyx-*"))


@pytest.mark.parametrize("payload", [b"short", b"x" * len(SETUP), SETUP+b"x"])
def test_invalid_response_keeps_same_name_partial(setup, payload):
    root = managed.location(setup.root, "downloads", create=True)
    path = root / INSTALLER
    partial = root / (INSTALLER + ".part")
    partial.write_bytes(b"user")
    with pytest.raises(ocr.OcrComponentError):
        ocr.download_component(ocr.WINDOWS_TESSERACT, path, allow_download=True,
                               open_url=lambda _: io.BytesIO(payload))
    assert list(root.iterdir()) == [partial] and partial.read_bytes() == b"user"


@pytest.mark.parametrize("step", ["bootstrap", "payload"])
@pytest.mark.parametrize("mode", ["exit", "exception"])
def test_archive_failure_releases_partial_tools_and_payload(setup, monkeypatch, step, mode):
    calls = []

    def run(args, **kwargs):
        bootstrap = args[0] == "tar.exe"
        current = "bootstrap" if bootstrap else "payload"
        calls.append(current)
        folder = Path(args[-1] if bootstrap else args[-2][2:])
        (folder / ("7z.exe" if bootstrap else "tesseract.exe")).write_bytes(b"synthetic")
        if bootstrap:
            (folder / "7z.dll").write_bytes(b"synthetic")
            monkeypatch.setattr(ocr, "_HELPER_SHA256", {k: sha256(b"synthetic").hexdigest()
                                                        for k in ("7z.exe", "7z.dll")})
        if step == current and mode == "exception":
            raise RuntimeError("synthetic archive failure")
        return SimpleNamespace(returncode=8 if current == step else 0)

    monkeypatch.setattr(ocr.shutil, "which", lambda _: "tar.exe")
    monkeypatch.setattr(ocr.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="synthetic archive failure|exited with code 8"):
        setup.install(setup.extract)
    assert calls == (["bootstrap"] if step == "bootstrap" else ["bootstrap", "payload"])
    assert not list(setup.runtime.parent.iterdir())


@pytest.mark.parametrize("redirect", ["bootstrap", "payload", "none"])
def test_injected_archive_tools_reject_redirects_before_executing(setup, tmp_path, monkeypatch, redirect):
    calls = []
    victim = tmp_path / "other"
    victim.mkdir()
    sentinel = victim / "file"
    sentinel.write_bytes(b"keep")

    def run(args, **kwargs):
        if args[0] == "tar.exe":
            assert Path(args[2]).read_bytes() == HELPER
            out = Path(args[-1])
            (out / "7z.exe").write_bytes(b"seven")
            (out / "7z.dll").write_bytes(b"seven")
            monkeypatch.setattr(ocr, "_HELPER_SHA256", {k: sha256(b"seven").hexdigest()
                                                        for k in ("7z.exe", "7z.dll")})
            if redirect == "bootstrap":
                link_directory(victim, out / "bad")
            calls.append("tar")
        else:
            assert Path(args[0]).read_bytes() == b"seven" and Path(args[-1]).read_bytes() == SETUP
            if sys.platform == "win32":
                with pytest.raises(PermissionError):
                    Path(args[0]).write_bytes(b"modified")
            out = Path(args[-2][2:])
            (out / "tesseract.exe").write_bytes(b"runtime")
            if redirect == "payload":
                link_directory(victim, out / "bad")
            calls.append("7z")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(ocr.shutil, "which", lambda _: "tar.exe")
    monkeypatch.setattr(ocr.subprocess, "run", run)
    if redirect != "none":
        with pytest.raises(ocr.OcrComponentError):
            setup.install(setup.extract)
        assert not setup.runtime.exists()
    else:
        assert setup.install(setup.extract).executable.read_bytes() == b"runtime"
    assert calls == (["tar"] if redirect == "bootstrap" else ["tar", "7z"])
    assert sentinel.read_bytes() == b"keep"


@pytest.mark.parametrize("invalid", [1, "true", "false", None, [], {}])
def test_permissions_reject_non_boolean_grants(setup, invalid):
    with pytest.raises(ocr.OcrComponentConsentRequired, match="explicit"):
        setup.install(runner, allow_install=invalid)
    with pytest.raises(ocr.OcrComponentConsentRequired, match="downloads are disabled"):
        setup.install(runner, allow_download=invalid)
    assert setup.transfers == []
