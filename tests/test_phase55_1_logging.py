"""Receipt contention must bound growth without claiming another writer's bytes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import errno
import logging
import threading
from types import SimpleNamespace

import pytest

from nyx_ai_translator import diagnostics as d
from nyx_ai_translator.storage import leases


@pytest.fixture
def log(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "_configuration_error", "")
    base = tmp_path / "service.log"
    handler = d.SharedRotatingFileHandler(base, maxBytes=96, backupCount=2, encoding="utf8", delay=True)
    try:
        yield base, handler
    finally:
        handler.close()


def send(handler, text):
    handler.handle(logging.makeLogRecord({"msg": text}))


def test_follower_leaves_first_rotation_lock_to_creator(log, monkeypatch):
    base, creator = log
    monkeypatch.setattr(leases, "state_root", lambda **kw: base.parent / "private")
    foreign = base.with_suffix(".log.2")
    foreign.write_bytes(b"unrelated")
    follower = d.SharedRotatingFileHandler(base, maxBytes=96, backupCount=2, encoding="utf8", delay=True)
    opened, observed, attempted = threading.Event(), threading.Event(), threading.Event()
    lock = leases._lock

    def interleave(fd, exclusive, wait):
        if not opened.is_set():
            opened.set()  # O_EXCL succeeded but no lock or header exists yet.
            assert observed.wait(5)
            try:
                return lock(fd, exclusive, wait)
            finally:
                attempted.set()
        lock(fd, exclusive, wait)
        if not attempted.is_set():
            # On the old path the follower took the lock. Hold it until the
            # creator has actually tried, so a lucky schedule cannot mask it.
            observed.set()
            assert attempted.wait(5)

    def retry(_delay):
        assert not observed.is_set(), "unexpected second retry"
        observed.set()
        first.result(timeout=5)

    monkeypatch.setattr(leases, "_lock", interleave)
    monkeypatch.setattr(d.log_rotations, "time", SimpleNamespace(monotonic=lambda: int(observed.is_set()), sleep=retry))
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(send, creator, "created")
            assert opened.wait(5)
            send(follower, "followed")
            first.result(timeout=5)
        assert base.read_text("utf8").splitlines() == ["created", "followed"]
        for index in range(20):
            send(creator if index % 2 else follower, f"synthetic-event-{index:03}")
        assert base.read_text("utf8").splitlines()[-1] == "synthetic-event-019"
        owned = creator.inactive_logs()
        assert len(owned) == 2 and set(base.parent.glob("service.log.*")) == set(owned) | {foreign}
        assert foreign.read_bytes() == b"unrelated"
    finally:
        follower.close()


@pytest.mark.parametrize("data", [b"", b"not a verified header\n"])
def test_unverified_receipt_never_authorizes_busy_fallback(log, monkeypatch, data):
    base, handler = log
    state = base.parent / "receipts"
    state.mkdir()
    monkeypatch.setattr(d.log_rotations, "state_directory", lambda: state)
    with d.log_rotations.evidence(base, update=True):
        pass
    receipt, = state.glob("*.rotations")
    valid = receipt.read_bytes()
    receipt.write_bytes(data)
    delays = []
    clock = SimpleNamespace(monotonic=lambda: len(delays) * 0.5, sleep=delays.append)
    monkeypatch.setattr(d.log_rotations, "time", clock)
    with pytest.raises(ValueError, match="Unverified"):
        with d.log_rotations.evidence(base):
            pytest.fail("unverified reader")
    assert not delays
    send(handler, "not ours")
    assert delays == ([0.005] if not data else [])
    send(handler, "still invalid")
    assert delays == ([0.005] if not data else [])
    assert handler._missed == 2 and not base.exists()
    assert receipt.read_bytes() == data
    receipt.write_bytes(valid)
    send(handler, "resumed")
    assert base.read_text("utf8").splitlines() == [
        "Diagnostic rotation delayed. Omitted events: 2.", "resumed",
    ]


@contextmanager
def busy():
    # The existing real-timeout test exercises the lease. Force its acquisition
    # result here so repeated omissions don't add a half-second delay each.
    def unavailable(*args, **kwargs):
        raise d.Busy()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(d.log_rotations, "evidence", unavailable)
        yield


def test_busy_crossing_then_omission_recovers_without_extra_backups(log):
    base, handler = log
    foreign = base.with_name("service.log.2")
    foreign.write_bytes(b"unrelated")
    for cycle in range(4):
        with busy():
            send(handler, f"start {cycle}")
            send(handler, "ب" * 50)
            crossing = base.read_bytes()
            assert len(crossing) >= handler.maxBytes
            send(handler, "omitted one")
            send(handler, "omitted two")
            assert base.read_bytes() == crossing
            assert handler.rotation_deferred and handler._missed == 2
        send(handler, "resume")
        assert base.read_text("utf8").splitlines() == [
            "Diagnostic rotation delayed. Omitted events: 2.", "resume",
        ]
        assert not handler.rotation_deferred and not handler._missed
        owned = handler.inactive_logs()
        assert len(owned) == min(cycle + 1, 2)
        assert set(base.parent.glob("service.log.*")) == set(owned) | {foreign}
        assert foreign.read_bytes() == b"unrelated"


@pytest.mark.parametrize("change", ["restart", "replace", "append"])
def test_busy_requires_exact_local_witness(log, change):
    base, handler = log
    if change == "restart":
        other = d.SharedRotatingFileHandler(base, maxBytes=96, backupCount=2, encoding="utf8", delay=True)
        try:
            send(other, "original")
        finally:
            other.close()
    else:
        send(handler, "original")
        if change == "replace":
            replacement = base.with_name("replacement")
            replacement.write_bytes(b"foreign!\n")
            replacement.replace(base)
        else:
            with base.open("ab") as stream:
                stream.write(b"other\n")
    before = base.read_bytes()
    with busy():
        send(handler, "skip")
        assert base.read_bytes() == before
        assert handler.rotation_deferred and handler._missed == 1
    send(handler, "resume")
    assert b"Omitted events: 1." in base.read_bytes()
    if change != "restart":
        with d.log_rotations.evidence(base) as book:
            assert book.get("0") != d.log_rotations.entry(0, base.stat())


def test_interleaved_append_cannot_extend_busy_witness(log, monkeypatch):
    base, handler = log
    send(handler, "original")
    handler.stream = handler._open()
    write = handler.stream.write

    def interleave(text):
        with base.open("ab") as stream:
            stream.write(b"other\n")
        return write(text)

    monkeypatch.setattr(handler.stream, "write", interleave)
    with busy():
        send(handler, "mine")
        assert handler._missed == 0
        send(handler, "skip")
        assert handler._missed == 1
    assert base.read_text("utf8").splitlines() == ["original", "other", "mine"]


def test_failed_notice_stays_pending_without_replaying_the_event(log, monkeypatch):
    base, handler = log
    handler._missed = 2
    handler.stream = handler._open()
    write = handler.stream.write

    def fail_notice(text):
        if "Omitted events" in text:
            raise OSError(errno.ENOSPC, "synthetic")
        return write(text)

    monkeypatch.setattr(handler.stream, "write", fail_notice)
    send(handler, "first")
    assert handler._missed == 2 and d.configuration_error() == "DiagnosticWriteError"
    send(handler, "second")
    assert base.read_text("utf8").splitlines() == [
        "first", "Diagnostic rotation delayed. Omitted events: 2.", "second",
    ]
