"""Interrupted, replaced, and unpublishable translation stages."""
import hashlib
import json
import os
from pathlib import Path

import pytest

from nyx_ai_translator import core, data_lifecycle
from nyx_ai_translator.storage import publication as pub, recovery
from phase31_support import FIXTURES
from phase31b_support import isolated_worker


@pytest.fixture
def episode(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    path = tmp_path / "episode.en.srt"
    path.write_bytes((FIXTURES / "ten.srt").read_bytes())
    return path


def save(path, cfg=None, extension=".srt"):
    return core._publish_translation(path, path, "ar", extension, path.read_text(encoding="utf-8-sig"),
                                     False, None, cfg or {})


@pytest.mark.parametrize("fault", ["write", "flush", "sync", "replaced"])
def test_local_recovery_when_destination_cannot_keep_bytes(episode, monkeypatch, fault):
    original = os.fdopen
    sync = os.fsync
    opened = []
    replaced = []

    class Fault:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def fileno(self):
            return self.stream.fileno()

        def write(self, data):
            if fault == "write":
                self.stream.write(data[:30])
                raise OSError("short write")
            return self.stream.write(data)

        def flush(self):
            if fault == "flush":
                raise OSError("flush failed")
            self.stream.flush()

    def wrap(fd, *args, **kwargs):
        stream = original(fd, *args, **kwargs)
        opened.append(fd)
        return Fault(stream) if len(opened) == 2 else stream

    def synchronize(fd):
        if fault == "sync" and len(opened) == 2:
            raise OSError("sync failed")
        sync(fd)

    def substitute(event, path):
        if fault == "replaced" and event == "synchronized":
            path.rename(path.with_suffix(".original"))
            path.write_bytes(b"unrelated")
            replaced.append(path)

    monkeypatch.setattr(os, "fdopen", wrap)
    monkeypatch.setattr(os, "fsync", synchronize)
    monkeypatch.setattr(pub, "_hook", substitute)
    with pytest.raises(OSError, match="saved for recovery"):
        save(episode, extension=".failed.srt")
    saved, = (core.config_dir() / "recovery").glob("episode.en.ar.*.failed.srt.recovery")
    assert saved.read_bytes() == episode.read_text(encoding="utf-8-sig").encode("utf-8-sig")
    assert not (episode.parent / "episode.ar.failed.srt").exists()
    if replaced:
        assert replaced[0].read_bytes() == b"unrelated"
    else:
        assert not list(episode.parent.glob("*.pending"))


def test_record_precedes_neutral_stage_and_retires_after_success(episode, monkeypatch):
    directory = core.config_dir() / "recovery"
    events = []

    def observe(event, path):
        if event == "synchronized":
            record, = directory.glob("*.json")
            evidence = json.loads(record.read_bytes())
            assert evidence["source"] == str(episode)
            assert evidence["target"] == "ar" and evidence["validation"] == "passed"
            assert evidence["stage"] == str(path) and evidence["operation"] in path.name
            assert hashlib.sha256(path.read_bytes()).hexdigest() == evidence["sha256"]
            assert not list(episode.parent.glob("*.recovery"))
            events.append(event)

    monkeypatch.setattr(pub, "_hook", observe)
    final = save(episode)
    assert events == ["synchronized"] and list(directory.iterdir()) == []
    assert final.read_bytes() == episode.read_text(encoding="utf-8-sig").encode("utf-8-sig")


def test_failed_index_leaves_discoverable_sanitized_stage(episode, monkeypatch):
    secret = "synthetic-credential"
    episode = episode.rename(episode.with_name(f"{secret}.episode.en.srt"))
    stages = []

    def failed(*args):
        raise PermissionError(secret)

    def observe(event, path):
        if event == "synchronized":
            stages.append(path)
            assert path.name.endswith(".srt.pending")
            assert "episode.en.ar" in path.name and secret not in path.name
            raise PermissionError(secret)

    monkeypatch.setattr(recovery, "_record", failed)
    monkeypatch.setattr(pub, "_hook", observe)
    with pytest.raises(PermissionError, match="saved for recovery") as exc:
        save(episode, {"api_key": secret})
    assert secret not in str(exc.value) and len(stages) == 1
    saved, = episode.parent.glob("*.srt.recovery")
    assert secret not in saved.name and b"Beacon-SRT-10" in saved.read_bytes()


def test_index_and_private_recovery_are_protected(episode):
    directory = core.config_dir() / "recovery"
    directory.mkdir(parents=True)
    item = directory / "copy.srt.recovery"
    item.write_bytes(episode.read_bytes())
    snapshot = data_lifecycle.inventory(core.config_dir(), core.default_config())
    entry = next(row for row in snapshot["entries"] if row["id"] == "translation-recovery")
    assert entry["protected_user_data"] and not entry["cleanup_allowed"]
    with pytest.raises(ValueError):
        data_lifecycle.cleanup(entry["id"], confirmed=True, config_root=core.config_dir(),
                               components_root=episode.parent / "ocr")
    assert item.read_bytes() == episode.read_bytes()


@pytest.mark.parametrize("boundary", ["record", "opened", "synchronized", "published"])
def test_interruption_never_sweeps_ambiguous_stages(episode, boundary):
    script = """
from pathlib import Path
from nyx_ai_translator.storage import publication as pub, recovery
base = Path.cwd() / "episode.en.srt"
data = base.read_text(encoding="utf-8-sig").encode("utf-8-sig")
def pause(event, path):
    if event == "opened" and path.suffix == ".json":
        event = "record"
    if event == BOUNDARY:
        print(event, flush=True)
        sys.stdin.readline()
pub._hook = pause
with recovery.completed(base, "ar", ".srt", data, {}, lambda: base.parent/"config") as stage:
    pub.promote(stage, data, [base.with_name("episode.ar.srt")])
""".replace("BOUNDARY", repr(boundary))
    with isolated_worker(episode.parent, script) as worker:
        assert worker.stdout.readline().strip() == boundary
        worker.kill()
        worker.wait(timeout=15)
    record, = (core.config_dir() / "recovery").glob("*.json")
    final = episode.with_name("episode.ar.srt")
    if boundary == "record":
        assert record.read_bytes() == b"" and not list(episode.parent.glob("*.pending"))
    else:
        meta = json.loads(record.read_bytes())
        stage = Path(meta["stage"])
        if boundary == "opened":
            assert stage.stat().st_size == 0
        else:
            candidate = final if boundary == "published" else stage
            assert hashlib.sha256(candidate.read_bytes()).hexdigest() == meta["sha256"]
    assert final.exists() == (boundary == "published")
    data_lifecycle.inventory(core.config_dir(), core.default_config())
    assert record.is_file() and not list(episode.parent.glob("*.recovery"))
    if boundary == "published":
        before = final.read_bytes()
        intent = core._translation_intent(episode, episode, "ar", ".srt", {})
        assert intent is not None and intent.identity is not None
        assert final.stat().st_nlink == 1 and final.read_bytes() == before
        assert not stage.exists()
