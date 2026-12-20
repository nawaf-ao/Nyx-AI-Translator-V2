"""Recover edits in new playback sessions. Never adopt a changed draft."""
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from nyx_ai_translator.playback import proxy, tracks
from nyx_ai_translator.storage import abandoned, leases
from phase31_support import FIXTURES
from test_phase31b_gate0_guards import playback as playback, dirty_document


def reopen(registry, media):
    session = registry.create(media)
    return session, session.document(session.add_subtitle(media.with_suffix(".srt")).id)


@pytest.mark.parametrize("save", [False, True])
def test_reopen_and_retire_exact_draft(playback, save):
    registry, media = playback
    first = registry.create(media)
    doc = dirty_document(first, media)
    draft = doc._draft_path
    assert not draft.is_relative_to(first.cache_base_root)
    registry.delete(first.id)
    assert not first.cache_root.exists() and draft.exists()
    second, restored = reopen(registry, media)
    assert restored._draft_path == draft and restored.draft_restored
    assert restored.edits == {"1": "Unsaved draft"}
    if save:
        output = restored.save()
        assert "Unsaved draft" in output.read_text(encoding="utf-8-sig")
    else:
        restored.choose_draft(restored.public()["draft_id"], "discard", restored.revision)
    assert not restored.dirty and not draft.exists()
    registry.delete(second.id)
    assert not reopen(registry, media)[1].dirty


@pytest.mark.parametrize("ocr", [True, False])
def test_derived_tracks_recover_with_different_private_paths(playback, monkeypatch, ocr):
    from nyx_ai_translator.models import SubtitleTrack
    from nyx_ai_translator.playback import discovery, sessions
    from nyx_ai_translator.storage import ownership
    from nyx_ai_translator.ocr import pipeline

    registry, media = playback
    codec = "hdmv_pgs_subtitle" if ocr else "subrip"
    track = SubtitleTrack(2, 0, None, codec, "eng", "English")
    data = (FIXTURES / "ten.srt").read_bytes()

    def extract(video, selected, root):
        path = root / ("test.sup" if ocr else "test.srt")
        ownership.write_output(path, b"PG" if ocr else data)
        return path

    def recognize(source, output_base, *args, **kwargs):
        output = output_base.with_suffix(".ocr.en.srt")
        ownership.write_output(output, data)
        return SimpleNamespace(artifacts={"source_srt": output}, cues=list(range(10)))

    def open_track():
        session = registry.create(media)
        item = discovery._embedded_candidate(media, track, ["eng"])
        session.candidates[item.id] = item
        if not ocr:
            return session, session.document(item.id)
        session.start_ocr(item.id, {"language": "English"})
        task = session.ocr_tasks[item.id]
        task.join()
        assert task.state == "completed", task.error
        return session, session.document(task.result_track_id)

    monkeypatch.setattr(tracks, "extract_embedded_subtitle", extract)
    monkeypatch.setattr(sessions, "extract_embedded_subtitle", extract)
    monkeypatch.setattr(pipeline, "run_native_pgs_ocr", recognize)
    first, doc = open_track()
    doc.patch("1", "Edits", 0)
    registry.delete(first.id)
    assert not first.cache_root.exists() and doc._draft_path.exists()
    second, restored = open_track()
    assert restored.source_path != doc.source_path
    assert restored.draft_restored and restored.edits == doc.edits
    output = restored.save()
    registry.delete(second.id)
    assert not second.cache_root.exists() and output.is_file() and not doc._draft_path.exists()


def test_parallel_edits_require_explicit_choice(playback):
    registry, media = playback
    first = registry.create(media)
    doc = dirty_document(first, media)
    second, other = reopen(registry, media)
    assert not other.dirty
    other.patch("2", "Second session", 0)
    one, two = doc._draft_path, other._draft_path
    assert one != two
    registry.shutdown()
    third, choice = reopen(registry, media)
    choices = choice.index()["draft_choices"]
    assert not choice.dirty and len(choices) == 2
    with pytest.raises(ValueError):
        choice.patch("1", "Cannot overwrite", 0)
    with pytest.raises(ValueError):
        choice.choose_draft("../unexpected", "restore", 0)
    choice.choose_draft(other.public()["draft_id"], "restore", 0)
    assert choice.edits == {"2": "Second session"}
    choice.save()
    assert one.exists() and not two.exists()
    registry.delete(third.id)
    assert reopen(registry, media)[1].edits == doc.edits


@pytest.mark.parametrize("damage", ["source", "malformed", "unknown", "revision", "media"])
def test_stale_or_malformed_never_blocks_fresh_edits(playback, damage):
    registry, media = playback
    first = registry.create(media)
    doc = dirty_document(first, media)
    path = doc._draft_path
    registry.delete(first.id)
    if damage == "malformed":
        path.write_bytes(b"{")
    elif damage in ("unknown", "revision"):
        payload = json.loads(path.read_bytes())
        payload.update({"edits": {"unknown": "edit"}} if damage == "unknown" else {"revision": "invalid"})
        path.write_text(json.dumps(payload), encoding="utf-8")
    elif damage == "source":
        doc.source_path.write_bytes((FIXTURES / "ten.srt").read_bytes().replace(b"Beacon", b"Signal"))
    else:
        media.write_bytes(b"new media")
    before = path.read_bytes()
    _, current = reopen(registry, media)
    assert not current.dirty and not current.public()["draft_choices"]
    current.patch("1", "Fresh", 0)
    current.save()
    assert path.read_bytes() == before


def test_failed_draft_write_rolls_back_and_discard_refuses_replacement(playback, monkeypatch):
    registry, media = playback
    session = registry.create(media)
    doc = dirty_document(session, media)
    previous = doc.public()
    before = doc._draft_path.read_bytes()

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(tracks, "_atomic_json", fail)
    with pytest.raises(OSError):
        doc.patch("1", "Replacement", doc.revision)
    assert doc.public() == previous and doc._draft_path.read_bytes() == before
    doc._draft_path.write_bytes(b"changed externally")
    with pytest.raises((OSError, ValueError)):
        doc.choose_draft(previous["draft_id"], "discard", doc.revision)
    assert doc.dirty and doc._draft_path.read_bytes() == b"changed externally"


def test_slow_worker_keeps_workspace_after_close(playback, monkeypatch):
    registry, media = playback
    # The playback fixture isolates the cache, but POSIX registrations live
    # under the config root. This check enumerates every registered workspace.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(media.parent / "config"))
    assert leases.state_directory().is_relative_to(media.parent.resolve())
    assert not abandoned.available(strict=True)
    session = registry.create(media)
    worker = session.preparation
    started, release = threading.Event(), threading.Event()

    def wait():
        started.set()
        release.wait(12)
        return 0

    def launch(command, **kwargs):
        Path(command[-1]).write_bytes(b"partial")
        return SimpleNamespace(stdout=[], wait=wait, poll=lambda: None, terminate=lambda: None)

    monkeypatch.setattr(proxy, "find_executable", lambda _: "injected")
    monkeypatch.setattr(proxy.subprocess, "Popen", launch)
    worker.start()
    try:
        assert started.wait(5)
        registry.delete(session.id)
        assert worker.is_alive() and session.cache_root.exists()
        assert not abandoned.available(strict=True)
    finally:
        release.set()
        worker.join()
    for _ in range(200):
        if session.cleanup_outcome:
            break
        time.sleep(.02)
    assert not session.cache_root.exists()
    assert not abandoned.available(strict=True)
