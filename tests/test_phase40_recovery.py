"""Save-only recovery uses only local, synthetic v1 records and subtitle bytes."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import errno
import json
import os
from pathlib import Path
import stat
import sys

import pytest

from nyx_ai_translator.storage import publication as pub, recovery
from nyx_ai_translator.storage.leases import Busy


DATA = "1\r\n00:00:00,000 --> 00:00:02,000\r\nتجربة\r\n".encode("utf-8-sig")


@pytest.fixture
def work(tmp_path):
    source = tmp_path / "episode.en.srt"
    source.write_bytes(b"synthetic source")
    return source, lambda: tmp_path / "profile"


def interrupt(source, config):
    # Simulate process exit after synchronization, before promotion or retention.
    with pytest.raises(KeyboardInterrupt):
        with recovery.completed(source, "ar", ".srt", DATA, {}, config) as stage:
            raise KeyboardInterrupt
    operation = stage.path.stem.removeprefix(".nyx-")
    return stage.path, config() / "recovery" / f"{operation}.json"


def fail(source, config, extension=".srt"):
    with pytest.raises(PermissionError) as exc:
        with recovery.completed(source, "ar", extension, DATA, {}, config):
            error = PermissionError(errno.EACCES, "private message", "private filename")
            error.winerror = 87
            raise error
    assert "publish subtitle, WinError 87" in str(exc.value)
    assert "private message" not in str(exc.value) and "private filename" not in str(exc.value)
    assert exc.value.source_verified is False
    return exc.value


def test_pending_duplicate_candidates_and_save_to_another_folder(work):
    source, config = work
    first, second = interrupt(source, config), interrupt(source, config)
    before = {path: path.read_bytes() for path in (*first, *second)}
    source.write_bytes(b"changed since translation")
    rows = recovery.list_completed(source, config)
    assert rows == [
        dict(operation=operation, target="ar", extension=".srt", expected_size=len(DATA), source_verified=False)
        for operation in sorted((first[1].stem, second[1].stem))
    ]
    output = source.parent / "تجربة" / "saved.srt"
    output.parent.mkdir()
    assert recovery.save_copy(source, second[1].stem, output, config, expected_target="ar") == (output, True)
    assert output.read_bytes() == DATA
    assert recovery.save_copy(source, second[1].stem, output, config) == (output, False)
    assert source.read_bytes() == b"changed since translation"
    assert all(path.read_bytes() == data for path, data in before.items())


def test_retained_publication_failure_preserves_record_and_is_idempotent(work):
    source, config = work
    exc = fail(source, config)
    assert exc.validation_passed is True and exc.recovery_operation in str(exc)
    record = config() / "recovery" / f"{exc.recovery_operation}.json"
    retained, = source.parent.glob("*.recovery")
    before = record.read_bytes()
    destination = source.with_name("chosen.srt")
    destination.write_bytes(b"prior result")
    numbered = source.with_name("chosen.2.srt")
    assert recovery.save_copy(source, record.stem, destination, config) == (numbered, True)
    assert recovery.save_copy(source, record.stem, destination, config) == (numbered, False)
    assert numbered.read_bytes() == retained.read_bytes() == DATA
    assert record.read_bytes() == before and destination.read_bytes() == b"prior result"
    assert not source.with_name("chosen.3.srt").exists()


@pytest.mark.parametrize("sibling,private", [
    ("uncertain", "verified"), ("uncertain", "uncertain"), ("denied", "uncertain"),
    ("uncertain", "denied"), ("denied", "denied"),
])
def test_post_move_verification_and_write_denial(work, monkeypatch, sibling, private):
    source, config = work
    verify = pub.Stage.verify
    outcomes = {source.parent: sibling, config() / "recovery": private}
    moved = {}

    def deny(event, path):
        if event == "opened" and path.suffix == ".pending" and outcomes[path.parent] == "denied":
            raise PermissionError("private write error")

    def after_move(stage, data, published=None):
        verify(stage, data, published)
        if published is not None and published.suffix == ".recovery":
            moved[published.parent] = published
            if outcomes[published.parent] == "uncertain":
                raise OSError("private verification error")

    with monkeypatch.context() as patch:
        patch.setattr(pub, "_hook", deny)
        patch.setattr(pub.Stage, "verify", after_move)
        with pytest.raises(PermissionError) as error:
            with recovery.completed(source, "ar", ".srt", DATA, {}, config):
                raise PermissionError("private publication error")
    message = str(error.value)
    assert "private " not in message and source.read_bytes() == b"synthetic source"
    assert set(moved) == {folder for folder, outcome in outcomes.items() if outcome != "denied"}
    assert all(path.read_bytes() == DATA for path in moved.values())
    if not moved:
        assert "No complete copy could be saved" in message and error.value.recovery_operation is None
        assert recovery.list_completed(source, config) == []
        return
    if private == "verified":
        assert "saved for recovery" in message and str(moved[config() / "recovery"]) in message
    else:
        assert "could not verify" in message and "before translating again" in message
        assert "No complete copy" not in message and "saved for recovery" not in message
        assert str(source.parent) not in message
    operation = error.value.recovery_operation
    assert operation in message
    row, = recovery.list_completed(source, config)
    assert row["operation"] == operation and not row["source_verified"]
    output = source.with_name("restored.srt")
    for created in (True, False):
        assert recovery.save_copy(source, operation, output, config) == (output, created)
        assert output.read_bytes() == DATA


@pytest.mark.parametrize("pending", [False, True])
def test_private_fallback_remains_indexed(work, monkeypatch, pending):
    source, config = work
    write = pub.Stage.write

    def deny_sibling(path, data):
        if path.parent == source.parent:
            raise PermissionError(errno.EACCES, "private message")
        return write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(pub.Stage, "write", staticmethod(deny_sibling))
        if pending:
            patch.setattr(recovery, "_retain", lambda stage, name, data: stage.path)
        with pytest.raises(PermissionError, match="write subtitle stage") as exc:
            with recovery.completed(source, "ar", ".srt", DATA, {}, config):
                pytest.fail("no sibling stage")
    record, = (config() / "recovery").glob("*.json")
    retained, = (config() / "recovery").glob("*.pending" if pending else "*.recovery")
    assert "private message" not in str(exc.value) and record.stem == exc.value.recovery_operation
    assert recovery.list_completed(source, config)[0]["operation"] == record.stem
    output = source.with_name("saved.srt")
    assert recovery.save_copy(source, record.stem, output, config) == (output, True)
    assert output.read_bytes() == retained.read_bytes() == DATA and record.is_file()


@pytest.mark.parametrize("field,value", [
    ("validation", "failed"), ("stage", "../outside.srt"), ("source", "different"),
    ("operation", "a" * 32), ("extension", ".failed.srt"), ("extension", ".exe"),
    ("target", "../ar"), ("target", "fr"), ("expected_size", True),
    ("version", True), ("sha256", "0" * 64), ("expected_size", len(DATA) + 1),
])
def test_invalid_or_mixed_metadata_is_not_recoverable(work, field, value):
    source, config = work
    fail(source, config)
    record, = (config() / "recovery").glob("*.json")
    meta = json.loads(record.read_bytes())
    meta[field] = value
    record.write_text(json.dumps(meta), encoding="ascii")
    output = source.with_name("saved.srt")
    assert recovery.list_completed(source, config) == []
    with pytest.raises(ValueError, match="manually"):
        recovery.save_copy(source, record.stem, output, config)
    assert not output.exists() and record.exists()


@pytest.mark.parametrize("kind", ["hash", "size", "missing", "duplicate_key", "malformed", "unindexed"])
def test_unverified_pending_bytes_are_never_promoted(work, kind):
    source, config = work
    stage, record = interrupt(source, config)
    if kind == "hash":
        stage.write_bytes(b"x" * len(DATA))
    elif kind == "size":
        stage.write_bytes(DATA[:-1])
    elif kind == "missing":
        stage.unlink()
    elif kind == "duplicate_key":
        record.write_bytes(b'{"validation": "failed", ' + record.read_bytes()[1:])
    elif kind == "malformed":
        record.write_bytes(b"{")
    else:
        record.unlink()
    before = {p: p.read_bytes() for p in (stage, record) if p.exists()}
    assert not recovery.list_completed(source, config)
    with pytest.raises(ValueError, match="manually"):
        recovery.save_copy(source, record.stem, source.with_name("saved.srt"), config)
    assert all(p.read_bytes() == content for p, content in before.items())


def test_no_record_and_failed_qa_are_manual_only(work):
    source, config = work
    assert recovery.list_completed(source, config) == [] and not config().exists()
    exc = fail(source, config, ".failed.srt")
    assert exc.validation_passed is False and exc.recovery_operation is None
    retained, = source.parent.glob("*.failed.srt.recovery")
    assert recovery.list_completed(source, config) == []
    with pytest.raises(ValueError, match="manually"):
        recovery.save_copy(source, retained.name.split(".")[-4], source.with_name("saved.srt"), config)
    assert retained.read_bytes() == DATA


def test_wrong_source_target_operation_or_destination(work):
    source, config = work
    stage, record = interrupt(source, config)
    other = source.with_name("other.en.srt")
    other.write_bytes(source.read_bytes())
    output = source.with_name("saved.srt")
    assert recovery.list_completed(other, config) == []
    with pytest.raises(ValueError):
        recovery.save_copy(other, record.stem, output, config)
    with pytest.raises(ValueError):
        recovery.save_copy(source, record.stem, output, config, expected_target="fr")
    with pytest.raises(ValueError):
        recovery.save_copy(source, "../" + record.stem, output, config)
    for rejected in (source, stage, record, record.parent / "new.srt", source.with_name("out.failed.srt"),
                     output.with_suffix(".vtt"), source.parent / ".." / "escaped.srt"):
        with pytest.raises(ValueError):
            recovery.save_copy(source, record.stem, rejected, config)
    assert source.read_bytes() == b"synthetic source" and stage.read_bytes() == DATA and not output.exists()


@pytest.mark.parametrize("target", ["recovery", "record", "source", "destination", "parent"])
def test_no_symlinks_at_any_boundary(work, target, monkeypatch):
    source, config = work
    stage, record = interrupt(source, config)
    output = source.with_name("saved.srt")
    if target == "parent":
        link, real = source.parent / "linked", source.parent / "real"
        real.mkdir()
        output = link / output.name
    elif target == "destination":
        link, real = output, source.with_name("missing.srt")
    else:
        link = {"source": source, "record": record, "recovery": stage}[target]
        real = link.rename(link.with_name("original"))
    simulated = False
    if target == "parent" and sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(real), str(link))
    else:
        try:
            link.symlink_to(real, target_is_directory=target == "parent")
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            # File symlinks require privileges on some Windows hosts.
            simulated = True
            link.write_bytes(b"stand-in")
            lstat = Path.lstat

            def redirected(path):
                if path == link:
                    return os.stat_result((stat.S_IFLNK,) + (0,) * 9)
                return lstat(path)

            monkeypatch.setattr(Path, "lstat", redirected)
    with pytest.raises(ValueError):
        recovery.save_copy(source, record.stem, output, config)
    if simulated:
        assert link.read_bytes() == b"stand-in"
    else:
        assert os.path.lexists(link) and not output.exists()


def test_source_hardlink_is_not_a_destination(work):
    source, config = work
    _, record = interrupt(source, config)
    alias = source.with_name("alias.srt")
    alias.hardlink_to(source)
    with pytest.raises(ValueError):
        recovery.save_copy(source, record.stem, alias, config)
    assert alias.samefile(source) and source.read_bytes() == b"synthetic source"


def test_live_producer_and_concurrent_recovery_respect_lease(work, monkeypatch):
    source, config = work
    output = source.with_name("saved.srt")
    with pytest.raises(KeyboardInterrupt):
        with recovery.completed(source, "ar", ".srt", DATA, {}, config):
            record, = (config() / "recovery").glob("*.json")
            assert not recovery.list_completed(source, config)
            with pytest.raises(Busy):
                recovery.save_copy(source, record.stem, output, config)
            raise KeyboardInterrupt

    def overlap(event, path):
        if event == "before_publish":
            with ThreadPoolExecutor(max_workers=1) as pool:
                task = pool.submit(recovery.save_copy, source, record.stem, output, config)
                with pytest.raises(Busy):
                    task.result(timeout=5)

    monkeypatch.setattr(pub, "_hook", overlap)
    assert recovery.save_copy(source, record.stem, output, config) == (output, True)
    assert recovery.save_copy(source, record.stem, output, config) == (output, False)


@pytest.mark.parametrize("boundary", ["record", "stage", "competing", "published"])
def test_reverify_and_retry_at_publication_boundary(work, monkeypatch, boundary):
    source, config = work
    stage, record = interrupt(source, config)
    output = source.with_name("saved.srt")
    before = record.read_bytes()

    def inject(event, path):
        if event == "before_publish":
            if boundary == "record":
                record.write_bytes(before + b" ")
            elif boundary == "stage":
                stage.write_bytes(b"x" * len(DATA))
            elif boundary == "competing":
                path.write_bytes(DATA)
        if event == boundary == "published":
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(pub, "_hook", inject)
        if boundary in ("stage", "record"):
            with pytest.raises((ValueError, OSError)):
                recovery.save_copy(source, record.stem, output, config)
            assert not output.exists()
            return
        if boundary == "published":
            with pytest.raises(KeyboardInterrupt):
                recovery.save_copy(source, record.stem, output, config)
        else:
            assert recovery.save_copy(source, record.stem, output, config) == (output, False)
    assert recovery.save_copy(source, record.stem, output, config) == (output, False)
    assert output.read_bytes() == stage.read_bytes() == DATA and record.read_bytes() == before
    assert not output.with_name("saved.2.srt").exists()
