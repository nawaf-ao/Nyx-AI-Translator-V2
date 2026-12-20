"""Local folder selection, job history and manual playback OCR contracts."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import JobRecord
from nyx_ai_translator.playback import sessions
from nyx_ai_translator.playback.discovery import discover_subtitles
from nyx_ai_translator.playback.proxy import MediaProbe


SRT = "1\n00:00:01,000 --> 00:00:03,000\nA morning train.\n\n"
INVALID_PATHS = (None, "", " \t", 0, True, 17, [], {"name": "folder"}, "\x00")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = create_app(
        config_loader=core.default_config, config_saver=lambda _: None,
        job_db_path=tmp_path / "history.sqlite3",
    )
    app.state.nyx_runtime.playbacks.cache_root = tmp_path / "playback"
    with TestClient(app, base_url="http://127.0.0.1") as browser:
        browser.get("/")
        yield browser


def test_folder_discovery_requires_an_explicit_directory(client, tmp_path, monkeypatch):
    sentinel = tmp_path / "private.en.srt"
    sentinel.write_text(SRT, encoding="utf-8")
    route = "/api/folders/discover"
    with monkeypatch.context() as patch:
        patch.setattr(core, "FolderIndex", lambda *_: pytest.fail("unexpected directory scan"))
        for body in [{}, *({"path": value} for value in INVALID_PATHS),
                     {"path": "missing"}, {"path": sentinel.name}]:
            response = client.post(route, json=body)
            assert response.status_code == 400 and sentinel.name not in response.text
    selected = tmp_path / "مجلد local"
    selected.mkdir()
    source = selected / "clip.en.srt"
    source.write_text(SRT, encoding="utf-8")
    for path in (selected.name, str(selected)):
        result = client.post(route, json={"path": path}).json()
        assert result["folder"] == str(selected.resolve())
        assert [item["relative_path"] for item in result["items"]] == [source.name]


def test_required_project_parent_and_optional_duplicate_parent(client, tmp_path):
    create = "/api/projects"
    lifecycle = create + "/lifecycle"
    parent = tmp_path / "project space"
    project = client.post(create, json={"name": "Series", "parent_path": parent.name}).json()
    path = Path(project["path"])
    assert path.parent == parent.resolve()
    for fields in [{}, *({"parent_path": value} for value in INVALID_PATHS)]:
        assert client.post(create, json={"name": "Unexpected", **fields}).status_code == 400
        move = {"action": "relocate", "path": str(path), **fields}
        assert client.post(lifecycle, json=move).status_code == 400
        assert path.is_dir() and not list(tmp_path.glob("*.nyx-project"))
    copy = client.post(lifecycle, json={"action": "duplicate", "path": str(path)}).json()
    assert Path(copy["path"]).parent == path.parent and Path(copy["path"]) != path
    target = tmp_path / "نقل"
    moved = client.post(lifecycle, json={
        "action": "relocate", "path": str(path), "parent_path": str(target),
    }).json()
    assert Path(moved["path"]).parent == target.resolve() and not path.exists()


def test_jobs_bad_pagination_does_not_touch_history(client, monkeypatch):
    jobs = client.app.state.nyx_runtime.jobs
    monkeypatch.setattr(jobs, "history_page", lambda **_: pytest.fail("history queried"))
    for field in ("page", "page_size"):
        for value in ("", " ", "abc", "2.1", "1_0", "1e3"):
            for values in ([value], [value, "1"], ["1", value]):
                response = client.get("/api/jobs", params={field: values})
                assert response.status_code == 400 and response.json()["error"]
    for page, size in ((2**63 + 1, 1), (2**62 + 1, 2), (10**100, 25)):
        assert client.get("/api/jobs", params={"page": page, "page_size": size}).status_code == 400


def test_jobs_pagination_preserves_defaults_bounds_and_valid_repeats(client, tmp_path):
    jobs = client.app.state.nyx_runtime.jobs
    source = tmp_path / "input.srt"
    source.write_text(SRT, encoding="utf-8")
    spec = GuiJobSpec(input_path=str(source), provider="free", target_languages=("ar",))
    for index in range(3):
        jobs._persist(JobRecord(f"job-{index}", spec, state=JobState.COMPLETED, created_at=10 + index))
    default = client.get("/api/jobs").json()
    assert (default["page"], default["page_size"], default["total"]) == (1, 25, 3)
    last = client.get("/api/jobs?page=1&page=2&page_size=1&page_size=2").json()
    assert last["pages"] == 2 and [item["id"] for item in last["jobs"]] == ["job-0"]
    for page, size, expected_page, expected_size in (
        (-11, 0, 1, 1), (0, 10**100, 1, 100), (2**63, -1, 2**63, 1),
    ):
        data = client.get("/api/jobs", params={"page": page, "page_size": size}).json()
        assert (data["page"], data["page_size"]) == (expected_page, expected_size)
        if expected_page > data["pages"]:
            assert data["jobs"] == []


@pytest.fixture
def playback(client, monkeypatch, tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"synthetic media")
    media.with_suffix(".eng.sup").write_bytes(b"synthetic image track")
    monkeypatch.setattr(sessions, "probe_media", lambda _: MediaProbe("mkv", 4, 16, "h264", "aac", 16, 16))
    monkeypatch.setattr(sessions, "discover_subtitles", lambda path, languages: discover_subtitles(
        path, languages, probe_func=lambda _: [],
    ))

    def open_session():
        opened = client.post("/api/playback/open", json={"media_path": str(media)}).json()
        parent, = opened["tracks"]
        assert parent["needs_ocr"] and parent["language"] == "en"
        return f"/api/playback/{opened['session_id']}", parent["id"]

    return open_session


def test_manual_ocr_identity_edits_and_evidence(client, playback, tmp_path):
    source = tmp_path / "نص local.srt"
    source.write_text(SRT, encoding="utf-8")
    copy = tmp_path / "another.srt"
    copy.write_bytes(source.read_bytes())
    first, parent = playback()
    second, _ = playback()
    image = tmp_path / "other.eng.sup"
    image.write_bytes(b"another image track")
    other = client.post(first + "/subtitles/add", json={"path": str(image)}).json()["track"]["id"]

    def attach(session=first, track=parent, path=source, **fields):
        response = client.post(f"{session}/tracks/{track}/ocr-result", json={"path": str(path), **fields})
        assert response.status_code == 200
        result = response.json()["track"]
        assert result["editable"] and result["origin"] == "ocr" and result["derived_from"] == track
        assert result in response.json()["session"]["tracks"]
        return result["id"]

    initial = attach(token="ignored")
    assert "ignored" not in initial
    track = f"{first}/tracks/{initial}"
    assert client.patch(track + "/cues/1", json={"revision": 0, "text": "Edited locally."}).status_code == 200
    assert attach(path=source.name, language="  ") == attach(language="English") == initial
    assert client.get(track + "/cues").json()["cues"][0]["text"] == "Edited locally."
    assert "ocr_issues" not in client.get(track + "/index").json()
    assert client.get(track + "/bitmap/1").status_code == 400
    assert client.get(f"{first}/tracks/{parent}/ocr").json()["state"] == "not-started"
    assert client.get(f"{second}/tracks/{initial}/index").status_code == 400
    assert client.post(f"{second}/tracks/{other}/ocr-result", json={"path": str(source)}).status_code == 400
    independent = attach(second)
    assert client.get(f"{second}/tracks/{independent}/index").json()["revision"] == 0
    ids = {initial, independent, attach(track=other), attach(language="fr"), attach(path=copy)}
    assert len(ids) == 5
    assert len(client.get(first).json()["tracks"]) == 6
    source.write_text(SRT.replace("morning", "night"), encoding="utf-8")
    revision = attach()
    assert revision not in ids
    assert client.get(f"{first}/tracks/{revision}/cues").json()["cues"][0]["text"] == "A night train."
    assert client.get(track + "/cues").json()["cues"][0]["text"] == "Edited locally."
    assert client.delete(first).status_code == 200
    assert client.post(f"{first}/tracks/{parent}/ocr-result", json={"path": str(source)}).status_code == 400
    assert attach(second) != revision
    source.write_bytes(copy.read_bytes())
    reopened, _ = playback()
    french = attach(reopened, language="fr")
    assert client.get(f"{reopened}/tracks/{french}/index").json()["revision"] == 0
    recovered = attach(reopened)
    assert recovered not in ids
    assert client.get(f"{reopened}/tracks/{recovered}/index").json()["draft_restored"]
    assert client.get(f"{reopened}/tracks/{recovered}/cues").json()["cues"][0]["text"] == "Edited locally."


def test_manual_ocr_rejects_ineligible_files_and_malformed_fields(client, playback, tmp_path):
    session, parent = playback()
    route = f"{session}/tracks/{parent}/ocr-result"
    source = tmp_path / "encoded.srt"
    source.write_text(SRT, encoding="utf-16")
    (tmp_path / "broken.srt").write_text("no timing", encoding="utf-8")
    (tmp_path / "other.txt").write_text(SRT, encoding="utf-8")
    for value in (*INVALID_PATHS, "movie.eng.sup", "other.txt", "broken.srt", "missing.srt", "."):
        assert client.post(route, json={"path": value}).status_code == 400
    assert client.post(route, json={}).status_code == 400
    for language in (False, 2, [], {}, None, "en/../../fr", "not a language"):
        assert client.post(route, json={"path": str(source), "language": language}).status_code == 400
    assert len(client.get(session).json()["tracks"]) == 1
    track = client.post(route, json={"path": str(source)}).json()["track"]
    assert track["language"] == "en"
    text_track = f"{session}/tracks/{track['id']}"
    assert client.post(text_track + "/ocr-result", json={"path": str(source)}).status_code == 400
    assert client.get(text_track + "/cues").json()["cues"][0]["text"] == "A morning train."
