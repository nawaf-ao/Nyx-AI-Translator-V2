"""Synthetic SMB identity responses on real Windows handles."""
import ctypes as ct
import os
from pathlib import Path
import sys

import pytest

from nyx_ai_translator.storage import publication, windows

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or sys.version_info < (3, 12), reason="Windows 3.12+ file identity",
)


def fail_query(monkeypatch, kind=18, code=87):
    api = windows._api()
    query = api.GetFileInformationByHandleEx
    calls = []

    def unsupported(handle, level, buffer, size):
        calls.append(level)
        if level == kind:
            ct.set_last_error(code)
            return 0
        return query(handle, level, buffer, size)

    monkeypatch.setattr(api, "GetFileInformationByHandleEx", unsupported)
    return calls


def legacy_id(fd):
    import msvcrt
    info = windows._FileInfo()
    assert windows._api().GetFileInformationByHandle(msvcrt.get_osfhandle(fd), ct.byref(info))
    return info.volume, info.index_high << 32 | info.index_low


@pytest.mark.parametrize("operation", [publication._publish_no_clobber, os.rename])
def test_legacy_publication(tmp_path, monkeypatch, operation):
    # NTFS can report a wider volume serial through stat. Simulate a share
    # where fstat and lstat both expose the stage's actual legacy identity.
    fstat, path_stat = os.fstat, Path.stat
    identities = {}

    def project(info):
        identity = identities.get((info.st_dev, info.st_ino))
        if identity is None:
            return info
        device, inode = identity
        fields, extra = info.__reduce__()[1]
        return os.stat_result((fields[0], inode, device, *fields[3:]), extra)

    def stage_stat(fd):
        info = fstat(fd)
        identities[info.st_dev, info.st_ino] = legacy_id(fd)
        return project(info)

    monkeypatch.setattr(os, "fstat", stage_stat)
    monkeypatch.setattr(Path, "stat", lambda *a, **kw: project(path_stat(*a, **kw)))
    calls = fail_query(monkeypatch)
    target = tmp_path / "نتيجة.srt"
    stage = publication.sibling(tmp_path, b"complete")
    stage.commit(target, operation)
    stage.verify(b"complete", target)
    assert calls == [0, 18, 0, 18]
    stage.retire()
    assert not stage.path.exists() and target.read_bytes() == b"complete"


@pytest.mark.parametrize("swap", [None, "stage", "target"])
def test_link_reporting_one_name(tmp_path, monkeypatch, swap):
    stage = publication.sibling(tmp_path, b"complete")
    target = tmp_path / "result"
    path_stat = Path.stat

    def one_link(path, **kwargs):
        info = path_stat(path, **kwargs)
        if path not in (stage.path, target):
            return info
        fields, extra = info.__reduce__()[1]
        return os.stat_result((*fields[:3], 1, *fields[4:]), extra)

    monkeypatch.setattr(Path, "stat", one_link)
    stage.commit(target, publication._publish_no_clobber)
    assert stage.path.samefile(target) and stage.published.st_nlink == 1
    if swap:
        name = stage.path if swap == "stage" else target
        name.rename(tmp_path / "original")
        name.write_bytes(b"user")
    stage.retire()
    assert target.read_bytes() == (b"user" if swap == "target" else b"complete")
    if swap:
        assert stage.path.read_bytes() == (b"user" if swap == "stage" else b"complete")
    else:
        assert not stage.path.exists()


def test_link_cannot_reassign_id_like_a_move(tmp_path, monkeypatch):
    stage = publication.sibling(tmp_path, b"complete")
    target = tmp_path / "result"
    inspect, path_stat = windows.inspect, Path.stat
    changed = stage.identity.st_ino + 1

    def read_handle(handle, *, stage=False):
        info = inspect(handle, stage=stage)
        return info._replace(inode=changed) if stage else info

    def read_path(path, **kwargs):
        info = path_stat(path, **kwargs)
        if path != target:
            return info
        fields, extra = info.__reduce__()[1]
        return os.stat_result((fields[0], changed, *fields[2:]), extra)

    monkeypatch.setattr(windows, "inspect", read_handle)
    monkeypatch.setattr(Path, "stat", read_path)
    with pytest.raises(OSError, match="destination changed"):
        stage.commit(target, publication._publish_no_clobber)


def test_legacy_volume_mismatch_blocks_publication(tmp_path, monkeypatch):
    stage, target = tmp_path / "stage", tmp_path / "result"
    with stage.open("xb") as stream:
        volume, inode = legacy_id(stream.fileno())
    fail_query(monkeypatch)
    with pytest.raises(OSError, match="stage changed"):
        windows.track_publication(stage, target, (volume | 1 << 32, inode), os.rename)
    assert stage.exists() and not target.exists()


@pytest.fixture
def pinned(tmp_path):
    path = tmp_path / "stage"
    path.write_bytes(b"complete")
    handle = windows.pin(path, deleting=False, directory=False)
    try:
        yield handle, path.stat()
    finally:
        windows.close(handle)


def test_basic_time_survives_fallback_and_next_query_is_advanced(pinned, monkeypatch):
    handle, expected = pinned
    api = windows._api()
    query = api.GetFileInformationByHandle

    def shifted(handle, buffer):
        result = query(handle, buffer)
        ct.cast(buffer, ct.POINTER(windows._FileInfo)).contents.modified.dwLowDateTime ^= 0x2000
        return result

    monkeypatch.setattr(api, "GetFileInformationByHandle", shifted)
    with monkeypatch.context() as patch:
        calls = fail_query(patch)
        assert windows.inspect(handle).modified_ns == expected.st_mtime_ns
        assert calls == [0, 18]
    calls = fail_query(monkeypatch, kind=None)
    current = windows.inspect(handle)
    assert calls == [0, 18]
    assert current[:2] == (expected.st_dev, expected.st_ino)


@pytest.mark.parametrize("kind,code", [(0, 87), (18, 5), (18, 50)])
def test_other_query_failures_propagate(pinned, monkeypatch, kind, code):
    calls = fail_query(monkeypatch, kind, code)
    with pytest.raises(OSError) as error:
        windows.inspect(pinned[0])
    assert error.value.winerror == code
    assert calls == ([0] if kind == 0 else [0, 18])


@pytest.mark.parametrize("word,exc", [(0, ValueError), (0xFFFFFFFF, OSError)])
def test_invalid_legacy_index_is_refused(pinned, monkeypatch, word, exc):
    api = windows._api()
    query = api.GetFileInformationByHandle

    def invalid(handle, buffer):
        result = query(handle, buffer)
        info = ct.cast(buffer, ct.POINTER(windows._FileInfo)).contents
        info.index_high = info.index_low = word
        return result

    monkeypatch.setattr(api, "GetFileInformationByHandle", invalid)
    fail_query(monkeypatch)
    with pytest.raises(exc):
        windows.inspect(pinned[0])


def test_zero_advanced_id_does_not_select_legacy(pinned, monkeypatch):
    api = windows._api()
    query = api.GetFileInformationByHandleEx

    def empty(handle, level, buffer, size):
        if level == 18:
            ct.memset(buffer, 0, size)
            return 1
        return query(handle, level, buffer, size)

    monkeypatch.setattr(api, "GetFileInformationByHandleEx", empty)
    with pytest.raises(ValueError, match="Unsafe"):
        windows.inspect(pinned[0])
