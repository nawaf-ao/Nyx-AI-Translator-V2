"""Reviewed copies remain independent under contention and interrupted validation."""
from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace

import pytest

from nyx_ai_translator.agent.security import AgentPathPolicy
from nyx_ai_translator.playback.discovery import manual_candidate
from nyx_ai_translator.playback.sessions import PlaybackSession
from nyx_ai_translator.playback.tracks import RevisionConflict, TrackDocument
from nyx_ai_translator.reports.editing import agent_review_operation
from nyx_ai_translator.reports.review_server import ReviewSession
from nyx_ai_translator.storage import publication as pub
from phase31_support import FIXTURES, estimate_guard
from phase31b_gate5_support import root as root


def track(root, name="episode", ext="srt", drafts="drafts"):
    media = root / (name + ".mkv")
    source = root / f"{name}.ar.{ext}"
    if not source.exists():
        media.write_bytes(b"synthetic")
        source.write_bytes((FIXTURES / f"ten.{ext}").read_bytes())
    return TrackDocument(manual_candidate(media, source, ["ar"]), source, media, root / drafts)


@pytest.mark.parametrize("mode", ["playback", "standalone"])
def test_two_sessions_select_same_name(tmp_path, monkeypatch, mode):
    first = track(tmp_path)
    source = first.source_path
    original = source.read_bytes()
    if mode == "playback":
        second = track(tmp_path, drafts="other")
        first.patch("1", "تعديل 1؟", 0)
        second.patch("1", "تعديل 2؟", 0)
        calls = [first.save, second.save]
    else:
        a, b = ReviewSession(source, source), ReviewSession(source, source)
        calls = [lambda: a.save({"1": "تعديل 1؟"}), lambda: b.save({"1": "تعديل 2؟"})]
    barrier = threading.Barrier(2, timeout=8)
    candidate = tmp_path / "episode.ar.reviewed.srt"

    def collide(event, path):
        if event == "before_publish" and path == candidate:
            assert not candidate.exists()
            barrier.wait()

    monkeypatch.setattr(pub, "_hook", collide)
    with estimate_guard(), ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(call) for call in calls]
        saved = [task.result(timeout=12) for task in tasks]
    assert set(saved) == {candidate, tmp_path / "episode.ar.reviewed-2.srt"}
    for index, path in enumerate(saved, 1):
        assert f"تعديل {index}؟" in path.read_bytes().decode("utf-8-sig")
    assert source.read_bytes() == original


def test_resaving_review_never_replaces_original_or_stacks_suffixes(tmp_path):
    document = track(tmp_path)
    original = document.source_path
    before = original.read_bytes()
    first = document.save()
    with pytest.raises(ValueError, match="never overwrites"):
        document.save(original, allow_overwrite=True)
    second = ReviewSession(original, first).save({})
    assert second.name == "episode.ar.reviewed-2.srt"
    assert original.read_bytes() == before and first.is_file()


def test_overwrite_requires_confirmation_and_revision(tmp_path):
    document = track(tmp_path)
    document.patch("1", "تعديل؟", 0)
    target = tmp_path / "confirmed.srt"
    target.write_bytes(b"original")
    with pytest.raises(ValueError, match="confirmation"):
        document.save(target)
    with pytest.raises(RevisionConflict):
        document.save(target, allow_overwrite=True, expected_revision=0)
    assert target.read_bytes() == b"original" and document.dirty
    assert document.save(target, allow_overwrite=True, expected_revision=1) == target
    assert "تعديل؟" in target.read_text(encoding="utf-8-sig") and not document.dirty


@pytest.mark.parametrize("fault", ["source", "swap", "alias", "staged", "post-read"])
def test_failure_preserves_edits_and_occupied_paths(tmp_path, monkeypatch, fault):
    document = track(tmp_path)
    document.patch("1", "تعديل؟", 0)
    draft = document._draft_path
    before = draft.read_bytes()
    source = document.source_path
    target = tmp_path / "confirmed.srt"
    target.write_bytes(b"existing")

    def interrupt(event, path):
        if event == "before_publish":
            if fault == "source":
                source.write_bytes(source.read_bytes() + b"\n")
            elif fault in ("alias", "swap"):
                target.rename(tmp_path / "old")
                if fault == "alias":
                    target.hardlink_to(source)
                else:
                    target.write_bytes(b"replacement")
        if event == "published" and fault == "post-read":
            path.rename(tmp_path / "published")
            path.write_bytes(b"user file after save")

    monkeypatch.setattr(pub, "_hook", interrupt)
    if fault == "staged":
        from nyx_ai_translator import subtitles
        original = subtitles.parse_subtitle_text

        def invalid(text, suffix):
            assert "تعديل" in text
            result = original(text, suffix)
            result.units.pop()
            return result

        monkeypatch.setattr(subtitles, "parse_subtitle_text", invalid)
    with pytest.raises((ValueError, OSError)):
        document.save(target, allow_overwrite=True)
    assert document.dirty and document.revision == 1 and draft.read_bytes() == before
    if fault == "alias":
        assert target.samefile(source)
    elif fault == "swap":
        assert target.read_bytes() == b"replacement"
    elif fault == "post-read":
        assert target.read_bytes() == b"user file after save"
    else:
        assert target.read_bytes() == b"existing"
    assert not list(tmp_path.glob("*.tmp"))


def test_successful_save_keeps_replaced_draft(tmp_path, monkeypatch):
    document = track(tmp_path)
    document.patch("1", "تعديل؟", 0)
    draft = document._draft_path

    def replace(event, path):
        if event == "published":
            draft.rename(tmp_path / "original-draft")
            draft.write_bytes(b"another writer")

    monkeypatch.setattr(pub, "_hook", replace)
    assert document.save().exists() and not document.dirty
    assert draft.read_bytes() == b"another writer"


def test_save_all_keeps_both_successes_and_failed_draft(tmp_path):
    documents = {key: track(tmp_path, key, drafts=key) for key in ("a", "b", "c")}
    for document in documents.values():
        document.patch("1", "تعديل؟", 0)
    documents["b"].source_path.write_bytes(b"external change")
    session = SimpleNamespace(_lock=threading.RLock(), _closed=False, documents=documents)
    failures = []
    saved = PlaybackSession.save_all_dirty(session, failures)
    assert failures == ["b"] and len(saved) == 2
    assert all(path.is_file() for path in saved)
    assert [doc.dirty for doc in documents.values()] == [False, True, False]
    assert documents["b"]._draft_path.exists()


@pytest.mark.parametrize("ext", ["ass", "ssa"])
def test_rtl_punctuation_italics_and_breaks_remain(tmp_path, ext):
    doc = track(tmp_path, ext=ext)
    doc.patch("3", "هل وصلت إلى Mira 42؟\nأين أنت؟", 0)
    text = doc.save().read_bytes().decode("utf-8-sig")
    assert r"{\i1}Café 7{\i0}" in text
    assert "\u202bهل وصلت إلى Mira 42؟\u202c" in text
    assert r"\N" in text and "أين أنت؟" in text


@pytest.mark.parametrize("mode", ["standalone", "agent"])
def test_review_rechecks_fingerprint_after_validation(tmp_path, monkeypatch, mode):
    source = track(tmp_path).source_path
    target = tmp_path / "episode.ar.reviewed.srt"
    policy = AgentPathPolicy((tmp_path,))
    request = {"input_path": str(source), "find": "Beacon", "replacement": "Light", "cue_ids": ["1"]}
    if mode == "standalone":
        review = ReviewSession(source, source)
    else:
        preview = agent_review_operation("review-edit", request, policy)["preview"]

    def swap(event, path):
        if event == "before_publish":
            source.write_bytes(source.read_bytes() + b"\n")

    monkeypatch.setattr(pub, "_hook", swap)
    with pytest.raises(ValueError, match="changed"):
        if mode == "standalone":
            review.save({})
        else:
            agent_review_operation("review-edit", dict(request, operation="apply",
                                   expected_preview=preview["preview_id"], output_path=str(target)), policy)
    assert not target.exists()


def test_g1_live_review_stage_and_draft(root, monkeypatch):
    from nyx_ai_translator.playback import tracks
    from nyx_ai_translator.subtitles import parse_subtitle_text

    source = root / "episode.ar.srt"
    original = ("18\r\n00:00:01,000 --> 00:00:02,000\r\n  <i><INLINE_TAG_2></i>  \r\n\r\n"
                "21\r\n00:00:03,000 --> 00:00:04,000\r\nOld")
    source.write_bytes(original.encode())
    source.with_name("episode.mkv").write_bytes(b"synthetic")
    document = track(root)
    document.patch("2", "First\nMiddle\nLast", 0)
    rebuild = tracks.rebuild_subtitle
    with monkeypatch.context() as patch:
        patch.setattr(tracks, "rebuild_subtitle", lambda *a, **kw: rebuild(*a, **kw).replace("Middle\n", ""))
        with pytest.raises(ValueError, match="complete edited cue"):
            document.save()
    assert document.dirty and document._draft_path.is_file() and not list(root.glob("*.reviewed*.srt"))
    data = document.save().read_bytes().decode("utf-8-sig")
    assert data == original.replace("Old", "First\r\nMiddle\r\nLast")
    assert parse_subtitle_text(data, ".srt").units[1].original_text == "First\nMiddle\nLast"
    assert source.read_bytes() == original.encode()


def test_g1_review_raw_vtt_and_repeated_save(tmp_path):
    path = tmp_path / "example.vtt"
    head = "WEBVTT\n\nNOTE one\n\nid\n00:01.000 --> 00:02.000 align:start\n"
    cue = "<v Sam><i>Old</i> &amp; <INLINE_TAG_2>"
    path.write_bytes((head + cue).encode())
    for word in ("A", "B"):
        new = cue.replace("Old", word + " & C < 5 --> D")
        path = ReviewSession(path, path).save({"1": new})
        assert path.read_bytes().decode("utf-8-sig") == head + cue.replace("Old", word + " &amp; C &lt; 5 --&gt; D")
    session = ReviewSession(path, path)
    assert session.save({"1": session.rows[0]["translated"]}).read_bytes() == path.read_bytes()


def test_g1_agent_refuses_stranded_payload_and_keeps_literals(tmp_path):
    source = tmp_path / "movie.srt"
    original = "9\n00:00:00,000 --> 00:00:04,000\n<i><INLINE_TAG_2></i>\nMiddle\nLast\n"
    source.write_bytes(original.encode())
    policy = AgentPathPolicy((tmp_path,))
    payload = dict(input_path=str(source), find="Middle", replacement="", cue_ids=["1"])
    with pytest.raises(ValueError, match="empty|blank"):
        agent_review_operation("review-edit", payload, policy)
    payload["replacement"] = "Updated"
    preview = agent_review_operation("review-edit", payload, policy)["preview"]
    dest = tmp_path / "copy.srt"
    agent_review_operation("review-edit", dict(payload, operation="apply", expected_preview=preview["preview_id"],
                                              output_path=str(dest)), policy)
    assert dest.read_bytes().decode("utf-8-sig") == original.replace("Middle", "Updated")
