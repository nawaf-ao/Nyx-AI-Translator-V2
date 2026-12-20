import errno
import sys
from unittest.mock import Mock

import pytest

from nyx_ai_translator.reports import editing
from nyx_ai_translator.storage import publication


def unsupported_link(winerror=50, error_number=errno.EINVAL):
    error = OSError(error_number, "hard links are not supported")
    error.winerror = winerror
    return error


@pytest.mark.parametrize("error", [
    unsupported_link(), unsupported_link(1), unsupported_link(120),
    unsupported_link(None, errno.ENOTSUP),
    unsupported_link(None, errno.ENOSYS),
])
def test_windows_unsupported_link_uses_no_replace_rename(tmp_path, monkeypatch, error):
    source, target = tmp_path / "staged.tmp", tmp_path / "reviewed.ass"
    source.write_bytes(b"complete subtitle")
    calls = []
    monkeypatch.setattr(publication.sys, "platform", "win32")
    def link(*args):
        raise error
    def rename(a, b):
        calls.append((a, b))
        assert a.read_bytes() == b"complete subtitle"
    def forbidden(*args):
        raise AssertionError("replace must never publish a reviewed output")
    monkeypatch.setattr(publication.os, "link", link)
    monkeypatch.setattr(publication.os, "rename", rename)
    monkeypatch.setattr(publication.os, "replace", forbidden)
    publication._publish_no_clobber(source, target)
    assert calls == [(source, target)]


def test_destination_created_during_fallback_is_preserved(tmp_path, monkeypatch):
    source, target = tmp_path / "staged.tmp", tmp_path / "reviewed.ass"
    source.write_bytes(b"new subtitle")
    monkeypatch.setattr(publication.sys, "platform", "win32")
    def link(*args):
        target.write_bytes(b"concurrent creator")
        raise unsupported_link()
    def rename(a, b):
        assert b.read_bytes() == b"concurrent creator"
        raise FileExistsError(errno.EEXIST, "already exists", str(b))
    monkeypatch.setattr(publication.os, "link", link)
    monkeypatch.setattr(publication.os, "rename", rename)
    with pytest.raises(FileExistsError):
        publication._publish_no_clobber(source, target)
    assert target.read_bytes() == b"concurrent creator"
    assert source.read_bytes() == b"new subtitle"


@pytest.mark.parametrize("platform,error", [
    ("linux", unsupported_link()),
    ("darwin", unsupported_link(None, errno.ENOTSUP)),
    ("win32", PermissionError(errno.EACCES, "denied")),
    ("win32", FileExistsError(errno.EEXIST, "already exists")),
])
def test_unrelated_error_or_posix_never_renames(tmp_path, monkeypatch, platform, error):
    monkeypatch.setattr(publication.sys, "platform", platform)
    monkeypatch.setattr(publication, "exclusive_move", Mock(side_effect=OSError(errno.ENOSYS, "unsupported")))
    def link(*args):
        raise error
    def forbidden(*args):
        raise AssertionError("unsafe rename fallback")
    monkeypatch.setattr(publication.os, "link", link)
    monkeypatch.setattr(publication.os, "rename", forbidden)
    with pytest.raises(type(error)) as caught:
        publication._publish_no_clobber(tmp_path / "a", tmp_path / "b")
    assert caught.value is error


def test_successful_hard_link_never_renames(tmp_path, monkeypatch):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(b"complete subtitle")
    move = Mock(side_effect=OSError(errno.ENOSYS, "unsupported"))
    # A Windows share can disallow hard links. Force a successful link there
    # and exercise that volume's actual publication strategy independently.
    link = Mock(return_value=None) if sys.platform == "win32" else Mock(wraps=publication.os.link)
    monkeypatch.setattr(publication, "exclusive_move", move)
    monkeypatch.setattr(publication.os, "link", link)

    def forbidden(*args):
        raise AssertionError("successful hard link needs no fallback")
    monkeypatch.setattr(publication.os, "rename", forbidden)
    assert publication._publish_no_clobber(source, target) is True
    link.assert_called_once_with(source, target)
    if sys.platform != "win32":
        move.assert_called_once_with(source, target)
        assert source.samefile(target) and target.read_bytes() == b"complete subtitle"
    else:
        move.assert_not_called()


def test_native_publication_preserves_concurrent_destination(tmp_path, monkeypatch):
    move = Mock(wraps=publication.exclusive_move)
    monkeypatch.setattr(publication, "exclusive_move", move)
    source, target = tmp_path / "staged.tmp", tmp_path / "reviewed.ass"
    source.write_bytes(b"complete subtitle")
    target.write_bytes(b"concurrent creator")
    with pytest.raises(FileExistsError):
        publication._publish_no_clobber(source, target)
    if sys.platform != "win32":
        move.assert_called_once_with(source, target)
        move.reset_mock()
    assert source.read_bytes() == b"complete subtitle"
    assert target.read_bytes() == b"concurrent creator"
    target.unlink()
    linked = publication._publish_no_clobber(source, target)
    assert target.read_bytes() == b"complete subtitle"
    if sys.platform != "win32":
        move.assert_called_once_with(source, target)
    if linked is True:
        assert source.samefile(target)
    else:
        assert linked is None and not source.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="real Windows rename semantics")
@pytest.mark.parametrize("racing_destination", [False, True])
def test_real_windows_rename_is_no_clobber(tmp_path, monkeypatch, racing_destination):
    source, target = tmp_path / "staged.tmp", tmp_path / "reviewed.ass"
    source.write_bytes(b"complete subtitle")
    def link(*args):
        if racing_destination:
            target.write_bytes(b"concurrent creator")
        raise unsupported_link()
    monkeypatch.setattr(publication.os, "link", link)
    if racing_destination:
        with pytest.raises(FileExistsError):
            publication._publish_no_clobber(source, target)
        assert source.exists()
        assert target.read_bytes() == b"concurrent creator"
    else:
        publication._publish_no_clobber(source, target)
        assert not source.exists()
        assert target.read_bytes() == b"complete subtitle"


@pytest.mark.skipif(sys.platform != "win32", reason="real Windows rename semantics")
def test_agent_apply_race_keeps_existing_output_and_cleans_staging(tmp_path, monkeypatch):
    from nyx_ai_translator.agent.security import AgentPathPolicy

    source, target = tmp_path / "source.srt", tmp_path / "reviewed.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:03,000\nHi Luffy\n", encoding="utf-8")
    original = source.read_bytes()
    policy = AgentPathPolicy((tmp_path,))
    request = {"input_path": str(source), "find": "Luffy", "replacement": "Zoro", "cue_ids": ["1"]}
    preview = editing.agent_review_operation("review-edit", request, policy)["preview"]
    def link(*args):
        target.write_bytes(b"concurrent creator")
        raise unsupported_link()
    monkeypatch.setattr(publication.os, "link", link)
    with pytest.raises(FileExistsError):
        editing.agent_review_operation("review-edit", {
            **request, "operation": "apply", "output_path": str(target),
            "expected_preview": preview["preview_id"],
        }, policy)
    assert target.read_bytes() == b"concurrent creator"
    assert source.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))
