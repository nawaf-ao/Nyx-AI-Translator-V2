"""Gate 2 atomic visibility and preflight-to-commit substitutions."""
import errno
import os
from types import SimpleNamespace

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.storage import publication as pub
from phase31_support import FIXTURES
from phase31b_support import translate_ten


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "episode.en.srt"
    path.write_bytes((FIXTURES / "ten.srt").read_bytes())
    return path


def test_both_generated_candidates_claimed_before_atomic_publish(source, monkeypatch):
    original = pub._publish_no_clobber
    names = []

    def compete(stage, candidate):
        if candidate.suffix != ".srt":
            return original(stage, candidate)
        assert not candidate.exists()
        assert stage.read_bytes().startswith(b"\xef\xbb\xbf")
        names.append(candidate)
        if len(names) < 3:
            candidate.write_bytes(b"competing writer")
        original(stage, candidate)

    monkeypatch.setattr(pub, "_publish_no_clobber", compete)
    result = translate_ten(source)
    assert result.name == "episode.fr.3.srt"
    assert [p.read_bytes() for p in names[:2]] == [b"competing writer"] * 2
    assert not list(source.parent.glob("*.tmp"))


@pytest.mark.parametrize("original", [None, b"previous"])
def test_overwrite_bound_before_translation(source, original):
    target = source.with_name("episode.fr.srt")
    if original:
        target.write_bytes(original)

    def replace():
        if original:
            target.rename(target.with_suffix(".old"))
        target.write_bytes(b"unrelated later file")

    with pytest.raises(OSError, match="saved for recovery"):
        translate_ten(source, before_return=replace, overwrite=True)
    assert target.read_bytes() == b"unrelated later file"
    saved, = source.parent.glob("*.srt.recovery")
    assert b"Beacon-SRT-10" in saved.read_bytes()


def test_output_directory_changed_during_translation_uses_private_recovery(source):
    folder = source.parent / "output"
    folder.mkdir()
    media = folder / "episode.mkv"
    media.write_bytes(b"synthetic media")

    def swap():
        folder.rename(source.parent / "original")
        folder.mkdir()
        (folder / "other").write_bytes(b"unrelated")

    with pytest.raises(OSError, match="saved for recovery"):
        translate_ten(source, output_base=media, before_return=swap)
    assert list(folder.iterdir()) == [folder / "other"]
    saved, = (source.parent / "config" / "recovery").glob("*.srt.recovery")
    assert b"Beacon-SRT-10" in saved.read_bytes()


def test_alias_changed_at_commit_preserves_source(source, monkeypatch):
    target = source.with_name("episode.fr.srt")
    target.write_bytes(b"old")
    before = source.read_bytes()

    def swap(event, path):
        if event == "before_publish" and path == target:
            path.rename(path.with_suffix(".old"))
            path.hardlink_to(source)

    monkeypatch.setattr(pub, "_hook", swap)
    with pytest.raises(OSError, match="saved for recovery"):
        translate_ten(source, overwrite=True)
    assert source.read_bytes() == before and target.samefile(source)


@pytest.mark.parametrize("guard", ["events", "glossary", "translation_memory"])
def test_protected_state_never_becomes_an_overwrite_target(source, guard):
    target = source.with_name("episode.fr.srt")
    target.write_bytes(b"protected")
    general = {} if guard == "events" else {guard: str(target)}
    with pub.event_stream(target if guard == "events" else None):
        result = core._publish_translation(source, source, "fr", ".srt",
                                           source.read_text(encoding="utf8"), True, lambda _: None,
                                           {"general": general})
    assert result.name == "episode.fr.2.srt" and target.read_bytes() == b"protected"


def test_linkless_platform_does_not_create_partial_final(source, monkeypatch):
    target = source.with_name("episode.fr.srt")
    monkeypatch.setattr(pub, "sys", SimpleNamespace(platform="linux"))

    def cannot_link(*args):
        raise OSError(errno.ENOTSUP, "no atomic create")

    monkeypatch.setattr(os, "link", cannot_link)
    monkeypatch.setattr(pub, "exclusive_move", cannot_link)
    with pytest.raises(OSError, match="saved for recovery"):
        translate_ten(source)
    assert not target.exists()
    retained, = list(source.parent.glob("*.recovery")) or list(source.parent.glob(".nyx-*.pending"))
    assert b"Beacon-SRT-10" in retained.read_bytes()


def test_invalid_unicode_never_creates_stage(tmp_path):
    target = tmp_path / "reviewed.srt"
    with pytest.raises(UnicodeEncodeError):
        core.write_subtitle_text(target, "\ud800")
    assert list(tmp_path.iterdir()) == []


def test_ordinary_writer_keeps_replaced_temporary_file(tmp_path, monkeypatch):
    foreign = tmp_path / "foreign"
    foreign.write_bytes(b"user")
    final = tmp_path / "settings.json"
    replaced = []

    def swap(event, path):
        if event == "before_publish":
            stage, = tmp_path.glob("*.tmp")
            os.replace(foreign, stage)
            replaced.append(stage)

    monkeypatch.setattr(pub, "_hook", swap)
    with pytest.raises(OSError, match="changed"):
        pub.publish(b"{}", [final])
    assert replaced[0].read_bytes() == b"user" and not final.exists()
