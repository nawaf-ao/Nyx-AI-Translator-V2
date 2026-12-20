"""Synthetic Windows publication on NTFS and a linkless repository volume."""
import codecs
from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
from dataclasses import replace
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
import sys

import pytest

from phase31b_gate5_support import repo_work

from nyx_ai_translator import core
from nyx_ai_translator.ocr import components, managed
from nyx_ai_translator.playback.discovery import manual_candidate
from nyx_ai_translator.playback.tracks import TrackDocument
from nyx_ai_translator.reports.editing import publish_estimate_report
from nyx_ai_translator.storage import ownership, publication, windows
from phase31_support import FIXTURES, cue_signature, estimate_guard
from phase31b_support import translate_ten

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows no-replace moves")


def exercise_outputs(root, monkeypatch):
    source = root / "episode.en.srt"
    original = (FIXTURES / "ten.srt").read_bytes()
    source.write_bytes(original)
    output = translate_ten(source)
    assert output == root / "episode.fr.srt"
    assert output.read_bytes().startswith(codecs.BOM_UTF8)
    assert cue_signature(output) == cue_signature(source)
    completed = output.read_bytes()
    output.write_bytes(b"previous")
    assert translate_ten(source) == root / "episode.fr.2.srt"
    assert output.read_bytes() == b"previous"
    assert translate_ten(source, overwrite=True) == output
    assert output.read_bytes() == completed

    media = root / "episode.mkv"
    media.write_bytes(b"synthetic")
    doc = TrackDocument(manual_candidate(media, source, ["en"]), source, media, root / "drafts")
    doc.patch("1", "تجربة", 0)
    doc.patch("1", "تعديل؟", 1)
    reviewed = doc.save()
    assert cue_signature(reviewed) == cue_signature(source)
    assert "تعديل؟" in reviewed.read_text(encoding="utf-8-sig") and not doc.dirty

    private = root / "private"
    private.mkdir()
    working = private / "episode.ocr.en.srt"
    working.write_bytes(original)
    retained = core._retain_ocr_source(working, media, False)
    assert retained == root / working.name and retained.read_bytes() == original
    assert core._retain_ocr_source(working, media, False) == retained
    report = root / "estimate.json"
    report.write_bytes(b"unchanged")
    actual = publish_estimate_report(report, {"cues": 10})
    assert actual.name == "estimate.2.json" and json.loads(actual.read_bytes()) == {"cues": 10}
    assert report.read_bytes() == b"unchanged"
    assert not list(root.rglob("*.recovery")) and not list(root.rglob("*.pending"))
    assert not list((root / "config/recovery").iterdir())

    # A genuine move failure must retain the exact completed bytes once,
    # beside the source if possible. Never turn a collision into an overwrite.
    move = os.rename

    def denied(stage, target):
        if target.name == "episode.fr.3.srt":
            raise PermissionError("injected move failure")
        return move(stage, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", denied)
        with pytest.raises(PermissionError, match="saved for recovery") as error:
            translate_ten(source)
    recovery, = root.rglob("*.recovery")
    assert recovery.parent == root and str(recovery) in str(error.value)
    assert recovery.read_bytes() == completed and not (root / "episode.fr.3.srt").exists()
    assert not list(root.rglob("*.pending")) and not list(root.rglob("*.tmp"))
    assert source.read_bytes() == original


@pytest.mark.parametrize("error", ["winerror50", "eopnotsupp"])
def test_linkless_outputs(tmp_path, monkeypatch, error):
    links = []

    def unsupported(stage, final):
        links.append(final.name)
        assert stage.stat().st_size and stage.parent == final.parent
        if error == "winerror50":
            raise OSError(errno.EINVAL, "unsupported", None, 50)
        raise OSError(errno.EOPNOTSUPP, "unsupported")

    monkeypatch.setattr(os, "link", unsupported)
    exercise_outputs(tmp_path, monkeypatch)
    assert {"episode.fr.srt", "episode.en.reviewed.srt", "episode.ocr.en.srt", "estimate.2.json"} <= set(links)


def test_same_bytes_at_substituted_destination_are_not_identity_proof(tmp_path, monkeypatch):
    destination = tmp_path / "report.json"

    def switch(stage, target):
        stage.rename(tmp_path / "original")
        target.write_bytes(b"identical")

    monkeypatch.setattr(publication, "_publish_no_clobber", switch)
    with pytest.raises(OSError, match="changed"):
        publication.publish(b"identical", [destination])
    assert destination.read_bytes() == (tmp_path / "original").read_bytes() == b"identical"


def test_moved_stage_name_is_never_reclaimed(tmp_path, monkeypatch):
    consumed = []

    def no_links(source, destination):
        consumed.append(source)
        raise OSError(errno.EOPNOTSUPP, "unsupported")

    def reuse(event, path):
        if event == "published":
            consumed[0].write_bytes(b"user")

    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(publication, "_hook", reuse)
    assert publication.publish(b"complete", [tmp_path / "result"]).read_bytes() == b"complete"
    assert consumed[0].read_bytes() == b"user"


def exercise_cli(root, monkeypatch, capsys):
    source = root / "cli.en.srt"
    source.write_bytes((FIXTURES / "ten.srt").read_bytes())
    translate_input = core.translate_input_file
    translate_file = core.translate_subtitle_file
    calls = []

    def fake(units, *args, **kwargs):
        calls.extend(u.id for u in units)
        return {u.id: "تجربة " + u.text for u in units}

    platform.system()
    with estimate_guard(), monkeypatch.context() as patch:
        patch.setattr(core, "translate_input_file", translate_input)
        patch.setattr(core, "translate_subtitle_file", translate_file)
        patch.setattr(core, "translate_units", fake)
        patch.setattr(core, "load_config", core.default_config)
        patch.setattr(core, "config_dir", lambda: root / "config")
        patch.setattr(core, "configure_diagnostics", lambda *a, **kw: None)
        code = core.main(["--subtitle", str(source), "--from", "en", "--to", "ar",
                          "--provider", "free", "--quality", "fast", "--report-json", str(root / "report.json")])
    logs = capsys.readouterr()
    assert code == 0 and len(calls) == 10, logs.err
    final = root / "cli.ar.srt"
    assert str(final) in logs.out and "publication failed" not in logs.err
    assert final.read_bytes().startswith(codecs.BOM_UTF8) and b"Beacon-SRT-10" in final.read_bytes()
    assert final.read_text(encoding="utf-8-sig").count("تجربة") == 10
    assert not list(root.rglob("*.recovery")) and not list(root.rglob("*.pending"))


def exercise_managed_ocr(root, monkeypatch):
    cached = managed.cache_folder(root / "custom", "a" * 64) / ("a" * 64 + ".srt")
    data = (FIXTURES / "ten.srt").read_bytes()
    managed.publish(cached, data)
    assert cached.read_bytes() == data
    assert managed.proven(cached, ownership.stamp(cached.lstat()), "completed")
    inputs = []
    for name in ("WINDOWS_TESSERACT", "WINDOWS_7ZIP_X64"):
        blob = name.encode("ascii")
        path = root / name
        path.write_bytes(blob)
        inputs.append(path)
        spec = replace(getattr(components, name), digest=sha256(blob).hexdigest(), size=len(blob))
        monkeypatch.setattr(components, name, spec)

    def unpack(setup, helper, folder):
        assert [setup.read_bytes(), helper.read_bytes()] == [p.read_bytes() for p in inputs]
        (folder / "tesseract.exe").write_bytes(b"runtime")
        return 0

    monkeypatch.setattr(components, "_runtime_version", lambda _: "5")
    runtime = components._install_verified(*inputs, root / "runtime" / "layout", unpack)
    assert runtime.executable.read_bytes() == b"runtime"


def test_repo_drive_without_hard_links(monkeypatch, capsys):
    with repo_work() as root:
        probe = root / "probe"
        probe.write_bytes(b"synthetic")
        try:
            os.link(probe, root / "second")
        except OSError as exc:
            if exc.winerror not in {1, 50, 120} and exc.errno not in {errno.ENOTSUP, errno.EOPNOTSUPP}:
                pytest.skip("cannot establish lack of hard-link support")
        else:
            pytest.skip("repository volume supports hard links")
        exercise_cli(root, monkeypatch, capsys)
        exercise_outputs(root, monkeypatch)
        exercise_managed_ocr(root, monkeypatch)


@pytest.mark.skipif(sys.version_info < (3, 12), reason="CPython 3.12+ Windows stat metadata")
def test_legacy_time_disagrees_with_file_basic_info(tmp_path, monkeypatch):
    # A pool can expose two persistent times on one handle. Reproduce it
    # without a special volume, changing only the legacy API's last write.
    api = windows._api()
    query = api.GetFileInformationByHandle
    calls = []

    def shifted(handle, buffer):
        result = query(handle, buffer)
        if result:
            modified = ct.cast(buffer, ct.POINTER(windows._FileInfo)).contents.modified
            modified.dwLowDateTime ^= 0x2000
            calls.append(handle)
        return result

    monkeypatch.setattr(api, "GetFileInformationByHandle", shifted)
    target = tmp_path / "report.json"
    assert publication.publish(b"{}", [target]) == target
    with managed.pinned(tmp_path, entries={target: ownership.stamp(target.lstat())}):
        assert target.read_bytes() == b"{}"
    assert calls


def test_simulated_move_reassigns_id_for_handle_and_path(tmp_path, monkeypatch):
    # Project a new ID for every move through all three identity readers.
    # Keep the real handles, data, timestamps, permissions and rename semantics.
    ids = {}
    moved = []
    inspect = windows.inspect
    path_stat, fstat = Path.stat, os.fstat

    def project(info):
        inode = ids.get((info.st_dev, info.st_ino))
        if inode is None:
            return info
        # Preserve ns precision and Windows attributes outside the tuple.
        fields, extra = info.__reduce__()[1]
        return os.stat_result((fields[0], inode, *fields[2:]), extra)

    def read_handle(*args, **kwargs):
        info = inspect(*args, **kwargs)
        return info._replace(inode=ids.get((info.device, info.inode), info.inode))

    def moving(operation):
        def move(src, dst):
            operation(src, dst)
            info = path_stat(dst)
            moved.append((operation.__name__, dst.name))
            ids[info.st_dev, info.st_ino] = (1 << 96) + len(moved)
        return move

    def unsupported(*args):
        raise OSError(errno.EOPNOTSUPP, "unsupported")

    monkeypatch.setattr(os, "link", unsupported)
    monkeypatch.setattr(os, "rename", moving(os.rename))
    monkeypatch.setattr(os, "replace", moving(os.replace))
    monkeypatch.setattr(Path, "stat", lambda *a, **kw: project(path_stat(*a, **kw)))
    monkeypatch.setattr(os, "fstat", lambda fd: project(fstat(fd)))
    monkeypatch.setattr(windows, "inspect", read_handle)
    exercise_outputs(tmp_path, monkeypatch)
    exercise_managed_ocr(tmp_path, monkeypatch)
    assert ("rename", "episode.fr.srt") in moved and ("replace", "episode.fr.srt") in moved
    assert ("rename", "layout") in moved and ("rename", "a" * 64 + ".srt") in moved
    assert any(name.endswith(".recovery") for _, name in moved)


def test_copy_then_delete_cannot_impersonate_move(tmp_path, monkeypatch):
    source = tmp_path / "episode.en.srt"
    source.write_bytes((FIXTURES / "ten.srt").read_bytes())

    def substitute(stage, target):
        shutil.copy2(stage, target)
        stage.unlink()

    monkeypatch.setattr(publication, "_publish_no_clobber", substitute)
    with pytest.raises(OSError, match="saved for recovery"):
        translate_ten(source)
    saved, = (tmp_path / "config/recovery").glob("*.srt.recovery")
    assert saved.read_bytes() == (tmp_path / "episode.fr.srt").read_bytes()
    assert b"Beacon-SRT-10" in saved.read_bytes()


@pytest.mark.skipif(Path(__file__).resolve().drive.upper() != "F:", reason="F: repository volume stress")
def test_parallel_repo_publication_stress():
    data = (FIXTURES / "ten.srt").read_bytes()
    with repo_work() as root:

        def publish(worker):
            for index in range(24):
                expected = data.replace(b"Beacon", f"Sample-{worker}-{index}".encode("ascii"))
                # Alternate new names with overwriting an explicitly bound output.
                target = root / f"worker-{worker}-{index // 2}.srt"
                version = publication.Destination.capture(target) if index % 2 else None
                assert publication.publish(expected, [target], replacement=version) == target
                assert target.read_bytes() == expected

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(publish, range(4)))
        assert len(list(root.iterdir())) == 48
