"""A saved playback draft remains an explicit choice even with a long receipt path."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path

import pytest

from nyx_ai_translator.playback import tracks
from nyx_ai_translator.playback.discovery import manual_candidate
from nyx_ai_translator.storage import publication


@pytest.mark.parametrize("length", [258, 259, 260, 261, 283])
def test_receipt_path_boundary(length):
    digest = hashlib.sha256(b"draft").digest()
    filename = "a" * 32 + ".draft.json"
    leaf = f"{filename}.{digest.hex()}.saved"
    for root in (Path("C:/"), Path("//server/share/")):
        # The non-BMP character takes two UTF-16 units on Windows.
        base = root / "📂"
        padding = length - len(str(base / leaf).encode("utf-16-le")) // 2 - 1
        draft = base / ("x" * padding) / filename
        original = str(draft.with_name(leaf))
        assert len(original.encode("utf-16-le")) == length * 2
        expected = original
        if os.name == "nt" and length >= 260:
            expected = "\\\\?\\" + ("UNC\\" + original[2:] if original.startswith("\\\\") else original)
        marker = tracks._saved_marker(draft, digest)
        assert str(marker) == expected
        assert tracks._saved_marker(marker.with_name(filename), digest) == marker
        if os.name == "nt" and length >= 260:
            alternate = root / "previous" / ".." / "📂." / draft.parent.name / filename
            assert tracks._saved_marker(alternate, digest) == marker


@pytest.fixture
def open_track(tmp_path):
    media = tmp_path / "walk.mkv"
    source = tmp_path / "walk.en.srt"
    media.write_bytes(b"synthetic")
    source.write_bytes(b"1\n00:00:01,000 --> 00:00:03,000\nGood morning.\n")
    # The association directory and receipt add 180 characters to this root.
    root = tmp_path / ("d" * max(1, 102 - len(str(tmp_path))))

    def start():
        candidate = manual_candidate(media, source, ["en"])
        return closing(tracks.TrackDocument(candidate, source, media, root, durable=True))

    return start


def save_locked(doc, monkeypatch):
    source = doc.source_path
    original = source.read_bytes()
    doc.patch("1", "Good evening.", 0)
    draft = doc._draft_path
    data = draft.read_bytes()
    marker = tracks._saved_marker(draft, hashlib.sha256(data).digest())
    assert len(str(draft.with_name(marker.name))) >= 283
    retire = publication.Stage.retire

    def locked(stage):
        if stage.path == draft:
            raise PermissionError("sharing violation")
        retire(stage)

    with monkeypatch.context() as patch:
        patch.setattr(publication.Stage, "retire", locked)
        output = doc.save()
    assert doc.draft_warning and not doc.dirty
    assert source.read_bytes() == original and draft.read_bytes() == data
    assert "Good evening." in output.read_text(encoding="utf-8-sig")
    return draft, marker, output


@pytest.mark.parametrize("receipt", ["owned", "legacy", "linked"])
def test_receipt_reopen_and_discard(open_track, monkeypatch, tmp_path, receipt):
    with open_track() as doc:
        draft, marker, output = save_locked(doc, monkeypatch)
    assert [p.name for p in draft.parent.glob("*.saved")] == [marker.name]
    fingerprint = hashlib.sha256(output.read_bytes()).hexdigest()
    info = marker.stat()
    assert json.loads(marker.read_bytes()) == [marker.name, info.st_dev, info.st_ino, fingerprint]
    if receipt == "legacy":
        marker.write_text(fingerprint, encoding="ascii")
    elif receipt == "linked":
        (tmp_path / "alias").hardlink_to(marker)
    before = marker.read_bytes()
    with open_track() as reopened:
        assert not reopened.dirty and not reopened.draft_restored
        choice, = reopened.public()["draft_choices"]
        reopened.choose_draft(choice["id"], "restore", reopened.revision)
        assert reopened.edits == {"1": "Good evening."}
        reopened.choose_draft(choice["id"], "discard", reopened.revision)
        assert not draft.exists()
    if receipt == "owned":
        assert not marker.exists() and not list(draft.parent.glob("*.saved"))
    else:
        assert marker.read_bytes() == before
        if receipt == "linked":
            assert marker.samefile(tmp_path / "alias")
        marker.unlink()


def test_receipt_denied_preserves_both_files(open_track, monkeypatch):
    attempts = []

    def denied(path, *, exclusive, fresh):
        attempts.append(path)
        raise PermissionError("read-only directory")

    with open_track() as doc:
        with monkeypatch.context() as patch:
            patch.setattr(tracks, "Lease", denied)
            draft, marker, output = save_locked(doc, monkeypatch)
    assert attempts == [marker] and not marker.exists()
    with open_track() as reopened:
        assert reopened.draft_restored and reopened.edits == {"1": "Good evening."}
        assert draft.exists() and output.exists()


def test_receipt_does_not_hide_changed_draft(open_track, monkeypatch):
    with open_track() as doc:
        draft, marker, _ = save_locked(doc, monkeypatch)
    payload = json.loads(draft.read_bytes())
    payload["edits"]["1"] = "A new greeting."
    draft.write_text(json.dumps(payload), encoding="utf-8-sig")
    with open_track() as reopened:
        assert marker.exists() and reopened.draft_restored
        assert reopened.edits == {"1": "A new greeting."}
    marker.unlink()


def test_other_session_unsaved_draft_still_recovers(open_track, monkeypatch):
    with open_track() as first, open_track() as second:
        draft, marker, _ = save_locked(first, monkeypatch)
        second.patch("1", "Unfinished.", 0)
        token = draft.name.split(".")[0]
        other = second.public()["draft_id"]
    with open_track() as reopened:
        assert {c["id"] for c in reopened.public()["draft_choices"]} == {token, other}
        reopened.choose_draft(token, "restore", reopened.revision)
        reopened.choose_draft(token, "discard", reopened.revision)
        assert not marker.exists()
    with open_track() as remaining:
        assert remaining.draft_restored and remaining.edits == {"1": "Unfinished."}
