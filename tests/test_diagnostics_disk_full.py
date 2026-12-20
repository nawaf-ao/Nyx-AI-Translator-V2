import errno
import logging

import pytest

from nyx_ai_translator import diagnostics as d


class FullStream:
    def __init__(self):
        self.flush_calls = 0
        self.close_calls = 0

    def flush(self):
        self.flush_calls += 1
        raise OSError(errno.ENOSPC, "private path must not be exposed")

    def close(self):
        self.close_calls += 1
        raise OSError(errno.ENOSPC, "private path must not be exposed")


class FullHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.flush_calls = 0
        self.close_calls = 0

    def flush(self):
        self.flush_calls += 1
        raise OSError(errno.ENOSPC, "private path must not be exposed")

    def close(self):
        self.close_calls += 1
        raise OSError(errno.ENOSPC, "private path must not be exposed")


@pytest.fixture(autouse=True)
def clean_logger():
    d.close_diagnostics()
    yield
    d.close_diagnostics()


def test_shared_handler_detaches_stream_when_flush_and_close_fail(tmp_path, capsys):
    handler = d.SharedRotatingFileHandler(tmp_path / "delayed.log", delay=True)
    stream = FullStream()
    handler.stream = stream
    handler.close()
    assert stream.flush_calls == stream.close_calls == 1
    assert handler.stream is None and handler._closed
    assert d.configuration_error() == "DiagnosticWriteError"
    handler.close()
    assert stream.close_calls == 1
    assert not capsys.readouterr().err


def test_emit_finally_cannot_raise_when_stream_close_fails(tmp_path, monkeypatch):
    handler = d.SharedRotatingFileHandler(tmp_path / "delayed.log", delay=True)
    handler.stream = FullStream()
    monkeypatch.setattr(d.RotatingFileHandler, "emit", lambda *_: None)
    handler.emit(logging.LogRecord("nyx", logging.INFO, "", 1, "safe", (), None))
    assert handler.stream is None
    assert d.configuration_error() == "DiagnosticWriteError"


def test_reconfigure_detaches_failed_old_handler_and_stays_usable(tmp_path):
    logger = logging.getLogger(d.LOGGER_NAME)
    old = FullHandler()
    logger.addHandler(old)
    paths = d.configure_diagnostics(tmp_path)
    assert old not in logger.handlers and old._closed
    assert old.flush_calls == old.close_calls == 1
    assert len(logger.handlers) == 2
    assert d.configured_paths() == paths
    assert d.configuration_error() == "DiagnosticWriteError"
    d.record_event("test", "disk.reconfigured", stage="test", status="completed")
    assert "disk.reconfigured" in paths.event_log.read_text(encoding="utf-8")
    # A later clean reconfiguration is an explicit health recovery.
    d.configure_diagnostics(tmp_path)
    assert not d.configuration_error()


def test_close_and_flush_continue_past_failed_handler(tmp_path):
    d.configure_diagnostics(tmp_path)
    logger = logging.getLogger(d.LOGGER_NAME)
    bad = FullHandler()
    logger.addHandler(bad)
    d.flush_diagnostics()
    assert d.configuration_error() == "DiagnosticWriteError"
    d.close_diagnostics()
    assert logger.handlers == []
    assert d.configured_paths() is None
    assert bad._closed and bad.close_calls == 1
    assert d.configuration_error() == "DiagnosticWriteError"


def test_partial_setup_cleans_failed_handler_and_installs_null(tmp_path, monkeypatch):
    bad = FullHandler()
    calls = 0
    def factory(*_a, **_kw):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError(errno.ENOSPC, "private disk name")
        return bad
    monkeypatch.setattr(d, "SharedRotatingFileHandler", factory)
    d.configure_diagnostics(tmp_path)
    logger = logging.getLogger(d.LOGGER_NAME)
    assert len(logger.handlers) == 1 and isinstance(logger.handlers[0], logging.NullHandler)
    assert bad._closed and bad.close_calls == 1
    assert d.configured_paths() is None
    assert d.configuration_error() == "OSError"
    d.record_event("test", "disk.unavailable", stage="test", status="completed")
