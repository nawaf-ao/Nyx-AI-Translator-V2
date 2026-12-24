"""Live Review keeps a stable editor and a separate source after publishing."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.playback import discovery, sessions, tracks
from nyx_ai_translator.playback.proxy import MediaProbe
from nyx_ai_translator.storage import ownership, publication


SRT = "1\n00:00:00,500 --> 00:00:01,750\nNorth\n\n2\n00:00:02,500 --> 00:00:03,000\nNorth\n"


@pytest.fixture
def video(tmp_path, monkeypatch):
    for variable in ("LOCALAPPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(variable, str(tmp_path))
    media = tmp_path / "Screen.mkv"
    media.write_bytes(b"synthetic video")
    streams = []
    monkeypatch.setattr(sessions, "probe_media", lambda _: MediaProbe("mkv", 3, 1, "h264", "aac", 16, 16))
    monkeypatch.setattr(sessions, "discover_subtitles", lambda *args: discovery.discover_subtitles(
        *args, probe_func=lambda _: streams,
    ))
    return media, streams


@pytest.fixture
def registry(video):
    media, _ = video
    service = sessions.PlaybackRegistry(cache_root=media.parent / "cache")
    try:
        yield service
    finally:
        service.shutdown()


@pytest.mark.parametrize("discovered", [False, True])
def test_playback_api_selects_original_and_copy_independently(video, discovered):
    media, _ = video
    source = media.with_name("Screen.en.srt" if discovered else "External.en.srt")
    source.write_bytes(SRT.encode())
    reference = media.with_suffix(".fr.srt")
    reference.write_bytes(SRT.replace("North", "Nord").encode())
    app = create_app(config_loader=core.default_config, job_db_path=media.parent / "jobs.sqlite")
    app.state.nyx_runtime.playbacks.cache_root = media.parent / "cache"
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        opened = client.post("/api/playback/open", json={"media_path": str(media)}).json()
        base = "/api/playback/" + opened["session_id"]
        other = next(t for t in opened["tracks"] if t["filename"] == reference.name)

        def add(path):
            return client.post(base + "/subtitles/add", json={"path": str(path)}).json()["track"]

        def check(track, path, text):
            key = track["id"]
            result = client.post(base + "/subtitles/select", json={"track_id": key}).json()
            assert result["session"]["selected_id"] == key
            endpoint = f"{base}/tracks/{key}"
            index = client.get(endpoint + "/index").json()
            assert index["track"] == result["track"] == track
            assert track["filename"] == path.name and not index["dirty"]
            assert [(c["start_ms"], c["end_ms"]) for c in index["cues"]] == [(500, 1750), (2500, 3000)]
            cues = client.get(endpoint + "/cues").json()["cues"]
            assert [(c["id"], c["text"]) for c in cues] == [("1", text), ("2", "North" if path != reference else "Nord")]
            content = client.get(endpoint + "/content").json()["content"]
            assert content.replace("\r\n", "\n").strip() == path.read_text(encoding="utf-8-sig").strip()

        original = add(source)
        assert original["origin"] == ("sidecar" if discovered else "manual")
        check(original, source, "North")
        endpoint = f"{base}/tracks/{original['id']}"
        edit = client.patch(endpoint + "/cues/1", json={"revision": 0, "text": "South"}).json()
        assert client.patch(endpoint + "/cues/1", json={"revision": 0, "text": "Stale"}).status_code == 409
        result = client.post(endpoint + "/save", json={"revision": edit["revision"]}).json()
        saved = Path(result["output_path"])
        reviewed = result["track"]
        assert reviewed["id"] == original["id"] and reviewed["source_id"] != original["source_id"]
        assert reviewed["source_id"] == discovery.manual_candidate(media, saved).source_ref
        assert add(saved) == reviewed
        readded = add(source)
        assert readded == add(source) and readded["source_id"] == original["source_id"]
        assert readded["id"] != reviewed["id"]
        assert len(client.get(base).json()["tracks"]) == 3
        check(readded, source, "North")
        check(other, reference, "Nord")
        check(reviewed, saved, "South")
        assert source.read_bytes() == SRT.encode() and reference.read_bytes() == SRT.replace("North", "Nord").encode()
        assert saved.read_text(encoding="utf-8-sig") == SRT.replace("North", "South", 1)
        old = readded["id"]
        assert client.delete(base + "/subtitles/" + old).status_code == 200
        current = add(source)
        assert current["id"] != old
        late = client.patch(f"{base}/tracks/{old}/cues/1", json={"revision": 0, "text": "Late"})
        assert late.status_code == 400
        check(current, source, "North")


def test_explicit_overwrite_cannot_replace_another_saved_tracks_original(video, registry):
    media, _ = video
    session = registry.create(media)
    source, other = media.with_name("First.srt"), media.with_name("Second.srt")
    source.write_bytes(SRT.encode())
    other.write_bytes(SRT.replace("North", "East").encode())
    first = session.document(session.add_subtitle(source).id)
    second = session.document(session.add_subtitle(other).id)
    first.patch("1", "South", 0)
    saved = first.save()
    assert all(candidate.path != source for candidate in session.candidates.values())
    second.patch("2", "West", 0)
    with pytest.raises(ValueError, match="overwrites"):
        second.save(source, allow_overwrite=True, expected_revision=second.revision)
    assert source.read_bytes() == SRT.encode()
    assert other.read_bytes() == SRT.replace("North", "East").encode()
    assert saved.read_text(encoding="utf-8-sig") == SRT.replace("North", "South", 1)
    assert second.dirty and second.source_path == other and second._draft_path.is_file()


def test_repeated_saves_keep_dirty_copy_and_source_drafts_separate(video, registry):
    media, _ = video
    source = media.with_name("Separate.en.srt")
    source.write_bytes(SRT.encode())
    session = registry.create(media)
    key = session.add_subtitle(source).id
    editor = session.document(key)
    editor.patch("1", "East", 0)
    first = editor.save()
    before = first.read_bytes()
    editor.patch("1", "West", editor.revision)
    back = session.add_subtitle(source)
    original = session.document(back.id)
    assert back.id != key and not original.dirty
    assert session.document(key) is editor and editor.edits == {"1": "West"}
    with pytest.raises(ValueError, match="edits"):
        session.remove_subtitle(key)
    original.patch("2", "Another", 0)
    assert original._draft_path.parent != editor._draft_path.parent
    original.undo(original.revision)
    original.redo(original.revision)
    registry.delete(session.id)
    reopened = registry.create(media)
    copy = reopened.document(reopened.add_subtitle(first).id)
    restored = reopened.document(reopened.add_subtitle(source).id)
    assert copy.draft_restored and copy.edits == {"1": "West"}
    assert restored.draft_restored and restored.edits == {"2": "Another"}
    second = copy.save()
    assert second.name == "Separate.en.reviewed-2.srt" and first.read_bytes() == before
    assert second.read_text(encoding="utf-8-sig") == SRT.replace("North", "West", 1)
    assert reopened.add_subtitle(second) is copy.candidate
    assert reopened.add_subtitle(first).id != copy.candidate.id and restored.dirty
    assert source.read_bytes() == SRT.encode()


@pytest.mark.parametrize("fail_second", [False, True])
def test_save_all_same_basename_and_changed_source(video, registry, fail_second):
    media, _ = video
    session = registry.create(media)
    files = [media.parent / directory / "Shared.srt" for directory in ("one", "two")]
    docs = []
    for path in files:
        path.parent.mkdir()
        path.write_bytes(SRT.encode())
        candidate = session.add_subtitle(path)
        assert session.add_subtitle(path.parent / ".." / path.parent.name / path.name) is candidate
        doc = session.document(candidate.id)
        doc.patch("2", path.parent.name, 0)
        docs.append(doc)
    first, second = docs
    with pytest.raises(ValueError, match="overwrites"):
        first.save(files[1], allow_overwrite=True)
    if fail_second:
        files[1].write_bytes(b"external replacement")
    failures = []
    saved = session.save_all_dirty(failures)
    assert failures == ([second.candidate.id] if fail_second else [])
    assert len(saved) == (1 if fail_second else 2)
    for path, doc in zip(files, docs):
        again = session.add_subtitle(path)
        if doc is second and fail_second:
            assert again is doc.candidate and doc.dirty and doc._draft_path.is_file()
            assert path.read_bytes() == b"external replacement"
            continue
        assert not doc.dirty and doc.source_path in saved
        assert again.id != doc.candidate.id and session.document(again.id).source_path == path
        assert doc.source_path.read_text(encoding="utf-8-sig") == SRT.removesuffix("North\n") + path.parent.name + "\n"
        assert path.read_bytes() == SRT.encode()


@pytest.mark.parametrize("receipt_denied", [False, True])
def test_saved_draft_cannot_silently_reattach_to_readded_source(video, registry, monkeypatch, receipt_denied):
    media, _ = video
    source = media.with_name("Other.srt")
    source.write_bytes(SRT.encode())
    session = registry.create(media)
    doc = session.document(session.add_subtitle(source).id)
    token = doc.patch("2", "Already saved", 0)["draft_id"]
    draft = doc._draft_path
    data = draft.read_bytes()
    retire = publication.Stage.retire

    def locked(stage):
        if stage.path == draft:
            raise PermissionError("sharing violation")
        retire(stage)

    def denied(*args):
        raise PermissionError("read-only directory")

    monkeypatch.setattr(publication.Stage, "retire", locked)
    if receipt_denied:
        monkeypatch.setattr(tracks, "_mark_saved", denied)
    warnings = []
    saved, = session.save_all_dirty(draft_warnings=warnings)
    assert warnings == [doc.candidate.id] and doc.draft_warning and not doc.dirty
    assert "Already saved" in saved.read_text(encoding="utf-8-sig")
    assert draft.read_bytes() == data and source.read_bytes() == SRT.encode()
    original = session.document(session.add_subtitle(source).id)
    assert original is not doc and not original.draft_restored and not original.dirty
    assert original.cues()["cues"][1]["text"] == "North"
    assert [choice["id"] for choice in original.public()["draft_choices"]] == [token]


def test_embedded_stream_remains_available_with_its_draft_identity(video, registry, monkeypatch):
    media, streams = video
    streams.append(SubtitleTrack(2, 0, None, "subrip", "eng", "Dialogue"))

    def extract(path, stream, folder):
        assert path == media and stream == streams[0]
        target = folder / "extracted.srt"
        ownership.write_output(target, SRT.encode())
        return target

    monkeypatch.setattr(tracks, "extract_embedded_subtitle", extract)
    session = registry.create(media)
    key = session.selected_id
    doc = session.document(key)
    doc.patch("1", "Edited", 0)
    reviewed = doc.save()
    assert session.selected_id == key and doc.candidate.origin == "sidecar"
    assert session.add_subtitle(reviewed).id == key
    original_id = session.public()["recommended_id"]
    assert original_id != key and len(session.candidates) == 2
    original = session.document(original_id)
    assert original.candidate.origin == "embedded" and original.candidate.source_ref == "stream-0"
    assert original.cues()["cues"][0]["text"] == "North" and doc.cues()["cues"][0]["text"] == "Edited"
    original.patch("2", "Pending", original.revision)
    registry.delete(session.id)
    reopened = registry.create(media)
    assert reopened.document(key).edits == {"2": "Pending"}
    assert not reopened.document(reopened.add_subtitle(reviewed).id).dirty
    assert media.read_bytes() == b"synthetic video"
