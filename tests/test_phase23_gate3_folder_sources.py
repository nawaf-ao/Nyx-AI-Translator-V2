"""Phase 23 Gate 3: one source per episode (R2) and one directory listing per folder (R3)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.media.folder_sources import describe_source, plan_episode_sources
from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.pipeline.qa import add_translator_note_to_output

SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello there, my friend.\n"
AR = "1\n00:00:01,000 --> 00:00:02,000\nمرحبا يا صديقي.\n"

ENG_TEXT = SubtitleTrack(2, 0, 3, "ass", "eng", "English")
ENG_PGS = SubtitleTrack(2, 0, 3, "hdmv_pgs_subtitle", "eng", "English")
JPN_TEXT = SubtitleTrack(2, 0, 3, "ass", "jpn", "Japanese")
TRACKS = {"Ep01.mkv": [ENG_TEXT], "Ep03.mkv": [JPN_TEXT], "Ep04.mkv": [ENG_PGS]}

# Every file in the fixture folder, and the one source each episode must use (source language en).
FILES = [
    "Ep01.mkv", "Ep01.en.srt", "Ep01.ja.srt", "Ep01.en.sdh.srt",   # embedded English text track wins
    "Ep02.en.srt", "Ep02.ja.srt", "Ep02.en.forced.srt",             # full English sidecar
    "Ep03.mkv", "Ep03.en.srt",                                      # video has only Japanese: sidecar
    "Ep04.mkv", "Ep04.en.srt",                                      # text sidecar beats OCR of PGS
    "Ep05.ja.srt",                                                  # only source: always queued
    "Ep06.en.forced.srt", "Ep06.ja.srt",                            # forced/signs never beats full dialogue
    "Ep07.en.sdh.srt", "Ep07.ja.srt",                               # SDH in the source language beats Japanese
]
CHOSEN = {"Ep01": "Ep01.mkv", "Ep02": "Ep02.en.srt", "Ep03": "Ep03.en.srt", "Ep04": "Ep04.en.srt",
          "Ep05": "Ep05.ja.srt", "Ep06": "Ep06.ja.srt", "Ep07": "Ep07.en.sdh.srt"}


def make_folder(root: Path, files=FILES) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name in files:
        path = root / name
        if path.suffix == ".mkv":
            path.write_bytes(b"mock video")
        else:
            path.write_text(SRT, encoding="utf-8")
    return root


@pytest.fixture
def media(monkeypatch):
    """Mock ffprobe and translation; translation writes a real Nyx output and records calls."""
    calls: list[Path] = []
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda path: TRACKS.get(Path(path).name, []))

    def translate_input_file(input_path, _src, target, _provider, _cfg, *, overwrite=False, **_kw):
        calls.append(input_path)
        out = core.make_output_path(input_path, target, ".srt", overwrite=overwrite)
        core.write_subtitle_text(out, add_translator_note_to_output(AR, "srt"))
        return out

    monkeypatch.setattr(core, "translate_input_file", translate_input_file)
    return calls


def run(folder: Path, **kw):
    return core.translate_folder(folder, kw.pop("source", "en"), "ar", "free", core.default_config(),
                                 run_dir=folder.parent / f"runs-{len(list(folder.parent.iterdir()))}", **kw)


def test_episode_names_strip_language_and_subtitle_markers():
    assert describe_source(Path("Show S01E02.en.sdh.srt")).episode == "show s01e02"
    assert describe_source(Path("Show S01E02.eng.forced.srt")).language == "en"
    assert describe_source(Path("Show S01E02.eng.forced.srt")).partial
    assert describe_source(Path("Show S01E02.en.sdh.srt")).sdh
    assert describe_source(Path("Show S01E02.mkv")).episode == "show s01e02"
    assert describe_source(Path("Show S01E02.srt")).language is None
    # A video's own dotted name is never trimmed as if it carried a language.
    assert describe_source(Path("Movie.2024.en.mkv")).episode == "movie.2024.en"


def test_run_queues_exactly_one_source_per_episode_and_explains_the_rest(tmp_path, media):
    folder = make_folder(tmp_path / "season")
    results = run(folder)
    queued = sorted(p.name for p in media)
    assert queued == sorted(CHOSEN.values())
    not_queued = {r.input_path.name: r.detail for r in results if r.status == "not-queued"}
    assert sorted(not_queued) == sorted(set(FILES) - set(CHOSEN.values()))
    assert "Ep01.mkv is used for this episode" in not_queued["Ep01.ja.srt"]
    assert "forced/signs" in not_queued["Ep06.en.forced.srt"]
    assert "Ep04.en.srt is used" in not_queued["Ep04.mkv"]
    # Rerun: every episode already has Nyx output -> zero calls.
    media.clear()
    again = run(folder)
    assert media == [] and sorted(r.status for r in again if r.status != "not-queued") == ["skipped-existing"] * 7


def test_requested_source_language_changes_the_choice(tmp_path, media):
    folder = make_folder(tmp_path / "ja", ["Ep02.en.srt", "Ep02.ja.srt"])
    run(folder, source="ja")
    assert [p.name for p in media] == ["Ep02.ja.srt"]


def test_preview_and_machine_inspect_show_the_same_plan(tmp_path, media):
    folder = make_folder(tmp_path / "season")
    app = create_app(session_token="g3", config_loader=core.default_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        preview = client.post("/api/folders/discover", json={
            "path": str(folder), "target_language": "ar", "source_language": "en"}).json()
    items = {i["name"]: i for i in preview["items"]}
    assert sorted(n for n, i in items.items() if i["selected"]) == sorted(CHOSEN.values())
    for name in set(FILES) - set(CHOSEN.values()):
        if name == "Ep03.mkv":
            # Only Japanese metadata. Auto cannot run this video with the explicit English source.
            assert items[name]["status"] == "source-track-mismatch" and not items[name]["selectable"]
            assert not items[name]["selected"]
            continue
        assert items[name]["status"] == "not-queued" and items[name]["selectable"] and not items[name]["selected"]
        assert "is used for this episode" in items[name]["detail"]
    assert preview["counts"]["not-queued"] + preview["counts"]["source-track-mismatch"] == len(FILES) - len(CHOSEN)

    inspected = AgentService(config_loader=core.default_config, allowed_roots=[tmp_path]).execute(AgentRequest(
        action=AgentAction.INSPECT,
        payload={"input_path": str(folder), "target_language": "ar", "source_language": "en"}))[0].result
    queued = sorted(Path(d["path"]).name for d in inspected["existing_subtitles"]["decisions"] if d["queued"])
    assert queued == sorted(CHOSEN.values())


def test_manual_selection_queues_the_extra_and_reruns_stay_free(tmp_path, media):
    folder = make_folder(tmp_path / "manual", ["Ep01.mkv", "Ep01.en.srt", "Ep01.ja.srt"])
    picks = [folder / "Ep01.mkv", folder / "Ep01.ja.srt"]
    results = run(folder, include_paths=picks)
    assert sorted(p.name for p in media) == ["Ep01.ja.srt", "Ep01.mkv"]
    assert sorted(r.output_path.name for r in results) == ["Ep01.ar.2.srt", "Ep01.ar.srt"]
    assert not [r for r in results if r.status == "not-queued"]  # an explicit selection is never regrouped
    media.clear()
    again = run(folder, include_paths=picks)
    assert media == [] and [r.status for r in again] == ["skipped-existing", "skipped-existing"]


def test_each_directory_is_listed_once_per_scan(tmp_path, media, monkeypatch):
    root = make_folder(tmp_path / "library")
    for sub in ("Season 1", "Season 2", "Season 2/Extras"):
        make_folder(root / sub, FILES)
    directories = 4
    real_scandir, real_listdir = os.scandir, os.listdir
    listed: list[str] = []

    def scandir(path="."):
        listed.append(os.path.normcase(os.path.abspath(path)))
        return real_scandir(path)

    def listdir(path="."):
        listed.append(os.path.normcase(os.path.abspath(path)))
        return real_listdir(path)

    def library_listings():
        prefix = os.path.normcase(str(root))
        return [p for p in listed if p.startswith(prefix)]

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(os, "listdir", listdir)

    run(root, recursive=True)
    assert len(library_listings()) == directories, library_listings()

    listed.clear()
    app = create_app(session_token="g3", config_loader=core.default_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        client.post("/api/folders/discover", json={"path": str(root), "target_language": "ar", "recursive": True})
    assert len(library_listings()) == directories, library_listings()

    listed.clear()
    AgentService(config_loader=core.default_config, allowed_roots=[tmp_path]).execute(AgentRequest(
        action=AgentAction.INSPECT, payload={"input_path": str(root), "recursive": True, "target_language": "ar"}))
    assert len(library_listings()) == directories, library_listings()


def test_unreadable_video_never_hides_a_usable_sidecar():
    def broken(_path):
        raise RuntimeError("ffprobe failed")

    plans = plan_episode_sources([Path("x/Ep.mkv"), Path("x/Ep.en.srt")], ["en"], broken)
    assert [p.chosen.name for p in plans] == ["Ep.en.srt"]
    assert "could not be read" in plans[0].not_queued[0][1]


ARABIC_FANSUB = ("1\n00:00:02,480 --> 00:00:06,450\nيا له من قصر! هذا المكان أشبه بقلعة.\n\n"
                 "2\n00:00:07,980 --> 00:00:11,620\nتملك ثروة تضعها ضمن قائمة أغنى أغنياء العالم.\n")


def test_subtitles_already_in_the_target_language_are_never_queued(tmp_path, media, monkeypatch):
    # Shapes seen on the real NAS Conan season: unlabelled Arabic fansubs and .ara.alt.ass variants.
    folder = make_folder(tmp_path / "nas-shapes", ["Ep01.mkv", "Ep02.mkv"])
    (folder / "Ep01.srt").write_text(ARABIC_FANSUB, encoding="utf-8")       # beside a video
    (folder / "Ep02.ara.alt.ass").write_text("[Script Info]\n", encoding="utf-8")
    (folder / "Ep03.srt").write_text(ARABIC_FANSUB, encoding="utf-8")       # alone
    probed: list[str] = []
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda p: probed.append(Path(p).name) or [ENG_TEXT])
    results = run(folder)
    assert sorted(p.name for p in media) == ["Ep01.mkv", "Ep02.mkv"]
    not_queued = {r.input_path.name: r.detail for r in results if r.status == "not-queued"}
    assert sorted(not_queued) == ["Ep01.srt", "Ep02.ara.alt.ass", "Ep03.srt"]
    assert all("already in the target language (ar)" in reason for reason in not_queued.values())
    assert probed == []  # once the Arabic files drop out, no episode needs a choice


def test_an_explicit_pick_of_a_target_language_file_is_respected():
    plans = plan_episode_sources([Path("x/Ep.ara.alt.ass")], ["en"], target_language="ar", picks=[Path("x/Ep.ara.alt.ass")])
    assert plans[0].chosen == Path("x/Ep.ara.alt.ass")


def test_videos_are_probed_concurrently_and_errors_are_kept_per_video():
    import threading
    import time

    from nyx_ai_translator.media.folder_sources import probe_in_parallel

    active = peak = 0
    lock = threading.Lock()

    def probe(path):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        if path.name == "bad.mkv":
            raise RuntimeError("unreadable")
        return [ENG_TEXT]

    paths = [Path(f"x/{i}.mkv") for i in range(8)] + [Path("x/bad.mkv")]
    results = probe_in_parallel(paths, probe)
    assert 2 <= peak <= 4
    assert isinstance(results[Path("x/bad.mkv")], RuntimeError)
    assert all(results[p] == [ENG_TEXT] for p in paths[:-1])
