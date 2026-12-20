import logging

from nyx_ai_translator.diagnostics import SharedRotatingFileHandler


def test_shared_log_rotation_conflict_keeps_event_and_cli_clean(tmp_path, monkeypatch, capsys):
    path = tmp_path / "shared.log"
    handler = SharedRotatingFileHandler(path, maxBytes=4, backupCount=1, encoding="utf-8")
    def sharing_violation(*args):
        raise PermissionError("another process has the log open")
    monkeypatch.setattr(handler, "rotate", sharing_violation)
    handler.handle(logging.makeLogRecord({"msg": "safe event", "levelno": logging.INFO}))
    assert "safe event" in path.read_text(encoding="utf-8")
    assert handler.stream is None
    captured = capsys.readouterr()
    assert captured.err == captured.out == ""


def test_shared_handler_rotates_normally_and_reopens_after_close(tmp_path):
    path = tmp_path / "shared.log"
    handler = SharedRotatingFileHandler(path, maxBytes=16, backupCount=1, encoding="utf-8")
    for message in ("first event", "second event", "third event"):
        handler.handle(logging.makeLogRecord({"msg": message, "levelno": logging.INFO}))
        assert handler.stream is None
    assert path.read_text(encoding="utf-8").strip() == "third event"
    assert path.with_suffix(".log.1").read_text(encoding="utf-8").strip() == "second event"
