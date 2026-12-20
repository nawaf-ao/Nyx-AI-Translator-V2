"""Bounded, local consistency corrections and playback draft failures."""
import os
import sqlite3

import pytest

from nyx_ai_translator.playback.discovery import manual_candidate
from nyx_ai_translator.playback.tracks import TrackDocument
from nyx_ai_translator.projects.consistency import ConsistencyAuditor
from nyx_ai_translator.projects.store import ProjectStore
from nyx_ai_translator.storage import publication
from phase31b_gate5_support import root as root, sample


@pytest.mark.parametrize("suffix", [".srt", ".vtt", ".ass", ".ssa"])
def test_only_requested_payload_changes(root, suffix):
    path = sample(root, suffix)
    original = path.read_bytes()
    auditor = ConsistencyAuditor(ProjectStore.create(root, "Fixture"))
    for number in ("", "-2"):
        from nyx_ai_translator.subtitles import parse_subtitle_text
        text = original.decode("utf-8-sig")
        unit = parse_subtitle_text(text, suffix).units[1]
        replacement = unit.original_text.replace("Café", "قهوة؟")
        assert replacement != unit.original_text
        out = auditor.apply_corrections(path, {"2": replacement})
        assert out.name == "episode.en.consistency-reviewed" + number + suffix
        assert out.read_bytes().decode("utf-8-sig") == text.replace(unit.original_text, replacement, 1)
        assert path.read_bytes() == original


@pytest.mark.parametrize("suffix,bad", [
    (".srt", {}), (".srt", []), (".srt", {"11": "unknown"}), (".srt", {"1": 1}),
    (".srt", {"1": " "}), (".srt", {"1": "x\x00"}), (".srt", {"1": "\udfff"}),
    (".srt", {"1": "00:00:10,000 --> 00:00:12,000"}), (".srt", {"1": "Hello\n\n2"}),
    (".srt", {"2": "no tags"}), (".srt", {"2": "</i>text<i>"}), (".srt", {"1": "<i>new</i>"}),
    (".srt", {"1": "\u200fnew"}), (".srt", {"3": "no break"}), (".ass", {"1": "old"}),
    (".ass", {"1": r"{\an8}test\hmore"}), (".ass", {"1": r"{\an8}text\Ninjected"}),
])
def test_reject_invalid_changes(tmp_path, suffix, bad):
    auditor = ConsistencyAuditor(ProjectStore.create(tmp_path, "Fixture"))
    path = sample(tmp_path, suffix)
    with pytest.raises(ValueError):
        auditor.apply_corrections(path, bad)
    assert not list(tmp_path.glob("*reviewed*"))


def test_finding_association_transaction_and_failure(root, monkeypatch):
    auditor = ConsistencyAuditor(ProjectStore.create(root, "Fixture"))
    source, output = sample(root / "source"), sample(root / "target")
    findings = auditor.audit([(source, output)])
    keys = [item.id for item in findings[:2]]
    assert len(keys) == 2
    corrections = {item.cue_id: item.target_text.replace("Beacon", "منارة") for item in findings[:2]}

    def apply(ids=keys, notices=None):
        return auditor.apply_corrections(output, corrections, finding_ids=ids, notices=notices)

    for ids in ([], ["invalid"], keys[:1], keys + keys):
        with pytest.raises(ValueError):
            apply(ids)
    with pytest.raises(ValueError):
        auditor.apply_corrections(source, corrections, finding_ids=keys)
    for path in (output, source):
        before = path.read_bytes()
        path.write_bytes(before + b"\n")
        with pytest.raises(ValueError, match="stale"):
            apply()
        path.write_bytes(before)

    def fail(*args):
        raise OSError("full")

    with monkeypatch.context() as patch:
        patch.setattr(publication, "_publish_no_clobber", fail)
        with pytest.raises(OSError):
            apply()
    assert len(auditor.findings("open")) == len(findings)
    assert not list(output.parent.glob("*reviewed*"))
    db = sqlite3.connect(auditor.store.history_path)
    try:
        db.execute(f"""CREATE TRIGGER interrupt BEFORE UPDATE ON consistency_findings
                    WHEN NEW.id='{keys[1]}' BEGIN SELECT RAISE(ABORT,'stop'); END""")
        notices = []
        saved = apply(notices=notices)
        assert str(saved) in notices[0] and saved.exists()
        assert len(auditor.findings("open")) == len(findings)
        db.execute("DROP TRIGGER interrupt")
    finally:
        db.close()
    assert apply().stem.endswith("-2")
    assert {r["id"] for r in auditor.findings("resolved")} == set(keys)
    with pytest.raises(ValueError):
        apply()


def track(root):
    media = root / "episode.mkv"
    source = root / "episode.en.srt"
    if not media.exists():
        media.write_bytes(b"synthetic")
        sample(root)
    return TrackDocument(manual_candidate(media, source, ["en"]), source, media, root / "drafts")


def test_failed_post_publish_capture_can_continue_and_recover(root, monkeypatch):
    doc = track(root)
    original = publication.Destination.capture
    failures = []

    def capture(path):
        if path.name.endswith(".draft.json") and path.exists() and not failures:
            failures.append(path)
            raise OSError("post-publish capture")
        return original(path)

    monkeypatch.setattr(publication.Destination, "capture", staticmethod(capture))
    doc.patch("1", "تحرير", 0)
    assert failures
    doc.patch("2", "ثان", 1)
    doc.close()
    reopened = track(root)
    assert reopened.edits == {"1": "تحرير", "2": "ثان"}
    reopened.close()


@pytest.mark.parametrize("real_lock", [False, pytest.param(True, marks=pytest.mark.skipif(
    os.name != "nt", reason="Windows sharing semantics"))])
def test_sharing_violation_after_save(root, monkeypatch, real_lock):
    doc = track(root)
    doc.patch("1", "نسخة", 0)
    draft = doc._draft_path
    retire = publication.Stage.retire

    def sharing_failure(stage):
        if stage.path == draft:
            raise PermissionError("sharing violation")
        retire(stage)

    if real_lock:
        with draft.open("rb"):
            copy = doc.save()
    else:
        monkeypatch.setattr(publication.Stage, "retire", sharing_failure)
        copy = doc.save()
    assert "نسخة" in copy.read_text(encoding="utf-8-sig")
    assert draft.exists() and doc.public()["draft_warning"] and not doc.dirty
    doc.close()
    reopened = track(root)
    assert not reopened.dirty and not reopened.draft_restored
    token = reopened.public()["draft_choices"][0]["id"]
    marker, = draft.parent.glob("*.saved")
    other = draft.parent / "other.saved"
    other.write_bytes(b"foreign")
    monkeypatch.setattr(publication.Stage, "retire", retire)
    reopened.choose_draft(token, "restore", reopened.revision)
    reopened.choose_draft(token, "discard", reopened.revision)
    assert not marker.exists() and other.read_bytes() == b"foreign"
    reopened.close()
