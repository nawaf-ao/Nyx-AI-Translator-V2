"""Progress commits and recovery with real files and offline provider responses."""

import errno
import json
import os
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import RemoteDisconnected
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.pipeline import checkpoint, control
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER
from test_phase33_gate2 import fields, route as offline_route, rows

route = offline_route


def _source(root, starts=(1, 2)):
    source = root / "arrival.en.srt"
    source.write_text("".join(
        f"{i}\n00:00:{s:02},000 --> 00:00:{s+1:02},000\nTrain number {i}.\n\n"
        for i, s in enumerate(starts, 1)), encoding="utf-8")
    return source, checkpoint.checkpoint_path_for(source, None, "fr")


def _save(source, slot, replies):
    checkpoint.save_checkpoint(slot, source, "en", "fr", "deepl", "", replies)


@pytest.mark.parametrize("stage", [
    "create", "serialize", "write", "short", "flush", "sync", "close", "replace", "cancel",
])
@pytest.mark.parametrize("previous", [False, True])
def test_failed_save_preserves_prior_bytes_and_only_removes_own_temp(tmp_path, monkeypatch, stage, previous):
    source, slot = _source(tmp_path)
    slot.parent.mkdir()
    if previous:
        _save(source, slot, {"1": "Premier train."})
    sibling = slot.with_name(f".{slot.name}.another.tmp")
    sibling.write_bytes(b"other writer")
    before = {p: p.read_bytes() for p in slot.parent.iterdir()}
    replies = {"1": "Premier train.", "2": "Deuxième train."}
    create = tempfile.NamedTemporaryFile

    def fail(*args, **kwargs):
        if stage == "cancel":
            raise control.JobStopped()
        if stage in {"create", "replace"}:
            raise PermissionError(errno.EACCES, "locked or denied")
        raise OSError(errno.ENOSPC, "full")

    def temporary(**kwargs):
        handle = create(**kwargs)
        if stage == "short":
            write = handle.write
            handle.write = lambda text: write(text[:-1])
        elif stage == "close":
            close = handle.close

            def failed_close():
                close()
                fail()

            handle.close = failed_close
        elif stage in {"write", "flush"}:
            setattr(handle, stage, fail)
        return handle

    with monkeypatch.context() as patch:
        patch.setattr(tempfile, "NamedTemporaryFile", fail if stage == "create" else temporary)
        if stage == "serialize":
            replies["2"] = object()
        elif stage in {"sync", "cancel"}:
            patch.setattr(os, "fsync", fail)
        elif stage == "replace":
            patch.setattr(os, "replace", fail)
        expected = {"serialize": TypeError, "cancel": control.JobStopped,
                    "create": PermissionError, "replace": PermissionError}.get(stage, OSError)
        with pytest.raises(expected):
            _save(source, slot, replies)
    assert {p: p.read_bytes() for p in slot.parent.iterdir()} == before
    _save(source, slot, {"2": "La gare est fermée."})
    assert checkpoint.load_checkpoint(slot)["translations"] == {"2": "La gare est fermée."}
    assert set(slot.parent.iterdir()) == {slot, sibling}


def test_secondary_failures_preserve_first_error_and_warn_without_private_text(tmp_path, monkeypatch):
    source, slot = _source(tmp_path)
    _save(source, slot, {"1": "Premier train."})
    before = slot.read_bytes()
    original = OSError(errno.ENOSPC, "disk full")
    events = []
    create = tempfile.NamedTemporaryFile

    def deny(*args, **kwargs):
        raise PermissionError("private canary")

    def temporary(**kwargs):
        handle = create(**kwargs)
        close = handle.close

        def failed_write(text):
            raise original

        def failed_close():
            close()
            deny()

        handle.write, handle.close = failed_write, failed_close
        return handle

    def record(component, event, exc, **kwargs):
        events.append((event, kwargs))
        raise OSError("diagnostics unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(tempfile, "NamedTemporaryFile", temporary)
        patch.setattr(Path, "unlink", deny)
        patch.setattr(checkpoint, "record_exception", record)
        with pytest.raises(OSError) as caught:
            _save(source, slot, {"2": "private canary"})
    assert caught.value is original and slot.read_bytes() == before
    assert len(list(slot.parent.glob("*.tmp"))) == 1
    assert [entry["state"] for _, entry in events] == ["close", "remove"]
    assert all(event == "checkpoint.cleanup.failed" for event, _ in events)
    notes = " ".join(original.__notes__)
    assert "close" in notes and "remove" in notes
    assert "private canary" not in notes + str(events) and str(slot) not in notes + str(events)


@pytest.mark.parametrize("one_fails", [False, True])
def test_concurrent_writers_publish_one_intact_record(tmp_path, monkeypatch, one_fails):
    source, slot = _source(tmp_path)
    first, second = {"1": "Le train."}, {"2": "La gare."}
    replace = os.replace
    ready = threading.Barrier(2, timeout=10)
    staged = []

    def synchronized(src, dst):
        if dst == slot:
            staged.append(src)
            ready.wait()
            if one_fails and json.loads(src.read_text("utf-8"))["translations"] == first:
                raise PermissionError("locked")
        return replace(src, dst)

    monkeypatch.setattr(os, "replace", synchronized)
    committed = []
    with ThreadPoolExecutor(2) as pool:
        writers = [(pool.submit(_save, source, slot, mapping), mapping) for mapping in (first, second)]
        for future, mapping in writers:
            if one_fails and mapping == first:
                with pytest.raises(PermissionError, match="locked"):
                    future.result()
                continue
            try:
                future.result()
            except OSError as exc:
                # Windows can deny a concurrent replace while the other writer publishes.
                if one_fails or getattr(exc, "winerror", None) not in (5, 32) or exc.filename2 != str(slot):
                    raise
            else:
                committed.append(mapping)
    assert committed
    assert len(set(staged)) == 2 and list(slot.parent.iterdir()) == [slot]
    saved = checkpoint.compatible_checkpoint(slot, source, "en", "fr", "deepl")
    assert saved["translations"] in committed


def test_abrupt_exit_before_replace_preserves_old_progress_and_leaves_private_temp(tmp_path):
    source, slot = _source(tmp_path)
    _save(source, slot, {"1": "Le train."})
    before = slot.read_bytes()
    child = """
import os, sys
from pathlib import Path
from nyx_ai_translator.pipeline import checkpoint
source, slot = map(Path, sys.argv[1:])
os.replace = lambda src, dst: os._exit(73)
checkpoint.save_checkpoint(slot, source, "en", "fr", "deepl", "", {"2": "La gare."})
"""
    exited = subprocess.run([sys.executable, "-c", child, str(source), str(slot)],
                            cwd=Path(__file__).resolve().parents[1], timeout=30)
    assert exited.returncode == 73 and slot.read_bytes() == before
    remnant, = slot.parent.glob("*.tmp")
    assert checkpoint.load_checkpoint(remnant)["translations"] == {"2": "La gare."}
    _save(source, slot, {"1": "Le train.", "2": "La gare."})
    assert remnant.exists() and len(checkpoint.load_checkpoint(slot)["translations"]) == 2


@pytest.mark.parametrize("kind", ["corrupt", "linked"])
def test_recovery_keeps_unusable_prior_slot_untouched(tmp_path, kind):
    source, slot = _source(tmp_path)
    _save(source, slot, {"1": "Le train."})
    if kind == "linked":
        try:
            slot.with_suffix(".external").hardlink_to(slot)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 50:
                pytest.skip("This Windows volume does not support hard links")
            raise
    else:
        slot.write_bytes(b'{"translations":')
    before = slot.read_bytes()
    selected, state = checkpoint.resume_slot(source, None, slot, "en", "fr", "deepl", "", "", "")
    assert not state and selected != slot
    _save(source, selected, {"2": "La gare."})
    assert slot.read_bytes() == before
    assert checkpoint.load_checkpoint(selected)["translations"] == {"2": "La gare."}


def _interrupt_replace(monkeypatch, slot, should_stop):
    replace = os.replace

    def publish(src, dst):
        if Path(dst) == slot and should_stop(json.loads(Path(src).read_text("utf-8"))):
            raise OSError(errno.ENOSPC, "synthetic storage failure")
        return replace(src, dst)

    monkeypatch.setattr(os, "replace", publish)


@pytest.mark.parametrize("stage", ["first", "middle", "final"])
def test_save_failure_stops_dispatch_and_resume_only_sends_missing_cues(route, tmp_path, monkeypatch, stage):
    cfg, install, calls = route
    source, slot = _source(tmp_path, (1, 2, 20, 21, 40, 41))
    replies = {f"Train number {i}.": f"Train numéro {i}." for i in range(1, 7)}
    batches = [list(replies)[i:i+2] for i in (0, 2, 4)]
    install(lambda req, n: rows([replies[text] for text in fields(req)["text"]]))
    saves = []

    def stop(state):
        saves.append(len(state["translations"]))
        # Each accepted batch commits once, followed by the full primary save.
        return len(saves) == {"first": 1, "middle": 2, "final": 4}[stage]

    def run():
        return core.translate_subtitle_file(source, "en", "fr", "deepl", cfg, resume=True)

    with monkeypatch.context() as patch:
        _interrupt_replace(patch, slot, stop)
        with pytest.raises(OSError, match="synthetic storage failure"):
            run()
    sent, durable = {"first": (1, 0), "middle": (2, 1), "final": (3, 3)}[stage]
    assert [fields(req)["text"] for req in calls] == batches[:sent]
    assert not list(slot.parent.glob("*.tmp")) and not list(tmp_path.glob("*.fr*.srt"))
    saved = checkpoint.load_checkpoint(slot)
    assert list(saved.get("translations", {}).values()) == list(replies.values())[:2 * durable]
    # A new invocation can only see committed progress. A lost result has no reservation here.
    output = run()
    assert [fields(req)["text"] for req in calls] == batches[:sent] + batches[durable:]
    doc = core.parse_subtitle_text(output.read_text("utf-8-sig"), ".srt")
    assert [unit.text for unit in doc.units] == list(replies.values())


def _items(request):
    user = json.loads(request.data)["messages"][-1]["content"]
    return json.loads(user.rpartition(PAYLOAD_HEADER)[2])


def _answer(mapping):
    return {"choices": [{"message": {"content": json.dumps(mapping)}, "finish_reason": "stop"}]}


@pytest.mark.parametrize("stage", ["reservation", "result"])
def test_failed_review_save_keeps_durable_primary_and_budget(route, tmp_path, monkeypatch, stage):
    cfg, install, calls = route
    source, slot = _source(tmp_path)
    cfg["general"].update(default_quality="refined", review_max_cues=1, fallback_providers=[])
    monkeypatch.setattr(core, "selective_review_candidates", lambda doc, *a, **kw: [doc.units[0]])
    primary = {"1": "Train numéro 1.", "2": "Train numéro 2."}
    reviewed = {"1": "Voici le train numéro 1."}
    install(lambda req, n: _answer(primary if len(_items(req)) == 2 else reviewed))

    def run():
        return core.translate_subtitle_file(source, "en", "fr", "openrouter", cfg, resume=True)

    def stop(state):
        return state["review_cue_passes"] == 1 and len(calls) == (1 if stage == "reservation" else 2)

    with monkeypatch.context() as patch:
        _interrupt_replace(patch, slot, stop)
        with pytest.raises(OSError, match="synthetic storage failure"):
            run()
    assert not list(slot.parent.glob("*.tmp")) and not list(tmp_path.glob("*.fr*.srt"))
    state = checkpoint.load_checkpoint(slot)
    assert state["translations"] == primary
    assert state["review_cue_passes"] == (0 if stage == "reservation" else 1)
    assert len(calls) == (1 if stage == "reservation" else 2)
    output = run()
    assert [[(row["id"], row["text"]) for row in _items(req)] for req in calls] == [
        [("1", "Train number 1."), ("2", "Train number 2.")], [("1", "Train number 1.")],
    ]
    expected = {**primary, **reviewed} if stage == "reservation" else primary
    doc = core.parse_subtitle_text(output.read_text("utf-8-sig"), ".srt")
    assert {unit.id: unit.text for unit in doc.units} == expected


@pytest.mark.parametrize("lost_reply", [False, True])
def test_parallel_save_error_accounts_for_whole_wave_and_stops(route, tmp_path, monkeypatch, lost_reply):
    cfg, install, calls = route
    source, slot = _source(tmp_path, (1, 2, 20, 21, 40, 41))
    cfg["general"].update(default_quality="fast", context_memory="none", batch_mode="fixed",
                          parallel=2, fallback_providers=[])
    cfg["_runtime"] = {"explicit_quality_controls": ["context_memory"]}
    usage = core.ProviderUsage()

    def answer(request, n):
        ids = [row["id"] for row in _items(request)]
        if "3" in ids and lost_reply:
            raise RemoteDisconnected("private network error")
        return _answer({uid: f"Train numéro {uid}." for uid in ids})

    install(answer)
    _interrupt_replace(monkeypatch, slot, lambda state: True)
    with pytest.raises(core.ProviderError if lost_reply else OSError) as caught:
        core.translate_subtitle_file(source, "en", "fr", "openrouter", cfg, resume=True, usage=usage)
    assert sorted([row["id"] for row in _items(req)] for req in calls) == [["1", "2"], ["3", "4"]]
    assert usage.request_count == 2
    assert not slot.exists() and not list(slot.parent.glob("*.tmp"))
    assert not list(tmp_path.glob("*.fr*.srt"))
    if lost_reply:
        error = caught.value
        assert error.category == "delivery-uncertain" and not error.retryable
        assert "billed" in str(error) and "progress" in str(error)
        assert "private network error" not in str(error) and "synthetic storage failure" not in str(error)
