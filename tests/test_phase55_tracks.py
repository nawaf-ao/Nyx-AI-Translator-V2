"""Folder input names, Live Review metadata and embedded source selection."""

import io
import os
import json
import subprocess
import time

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState, TERMINAL_JOB_STATES
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.media import extract, probe
from nyx_ai_translator.media.folder_sources import plan_episode_sources
from nyx_ai_translator.models import SourceTrackMismatch, SubtitleTrack
from nyx_ai_translator.playback.discovery import discover_subtitles, manual_candidate
from nyx_ai_translator.providers import http
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER


def test_folder_excludes_only_possible_text_outputs_and_incomplete_files(tmp_path):
    folder = tmp_path / "Folder.It"
    folder.mkdir()
    inputs = {"River.It.mkv", "Trail.IT.MP4", "Title.It.sup", "Other.en.srt", "Signs.hi.srt"}
    excluded = {"River.It.srt", "River.it.2.ass", "River.it.reviewed.vtt", "River.it.2.reviewed-3.ssa",
                "River.ita.webvtt", "Other.failed.mkv", "Other.PARTIAL.eng.sup", "Other.failed.en.srt"}
    for name in inputs | excluded:
        (folder / name).touch()
    assert not core.discover_batch_inputs(tmp_path, "it")
    assert {p.name for p in core.discover_batch_inputs(tmp_path, "it", recursive=True)} == inputs
    assert not core.is_translated_target_file(folder / "Signs.hi.srt", "hi")
    for code in ("en", "no", "es", "de", "hi"):
        for extension in core.VIDEO_EXTENSIONS | core.IMAGE_SUBTITLE_EXTENSIONS:
            assert not core.is_translated_target_file(folder / f"Go.{code}{extension}", code)


@pytest.mark.parametrize(("name", "language"), [
    ("It.Follows.ar.srt", "ar"), ("No.Time.es.srt", "es"),
    ("It.Follows.srt", "auto"), ("No.Time.srt", "auto"), ("It.srt", "auto"),
    ("De.Novo.en.forced.SDH.srt", "en"), ("En.Route.fr.2.reviewed-3.srt", "fr"),
    ("Something.No.More.srt", "auto"), ("Other.en.Credits.srt", "auto"),
    ("City.pt-BR.srt", "pt-BR"), ("City.pt_BR.sdh.srt", "pt-BR"),
    ("Town.zh-Hans.forced.srt", "zh-Hans"), ("Park.es-419.srt", "es-419"),
    ("Movie.en.Signs.srt", "en"), ("Movie.fr.Extended.srt", "fr"),
    ("Movie.en-HI.srt", "en"), ("MovieExtra.It.Follows.ar.srt", "ar"),
    ("Hill.No.1962.srt", "auto"), ("Forced.Entry.en.srt", "en"), ("HI.Road.fr.srt", "fr"),
    ("MovieExtra.It.Follows.srt", "auto"), ("Movie.srt", "auto"),
])
def test_manual_language_uses_only_dependable_suffix(tmp_path, name, language):
    path = tmp_path / name
    path.write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\nA sign\n")
    candidate = manual_candidate(tmp_path / "Movie.mp4", path)
    assert candidate.path == path.resolve() and candidate.origin == "manual"
    assert candidate.language == language
    assert (candidate.language_label == "Unknown") == (language == "auto")
    assert candidate.forced == ("forced" in name)
    assert candidate.hearing_impaired == ("sdh" in name.casefold() or "-hi" in name.casefold())


@pytest.mark.parametrize(("base", "regional"), [("pt", "pt-BR"), ("en", "en-US")])
def test_generic_preference_includes_regional_sidecars(tmp_path, base, regional):
    media = tmp_path / "Film.mkv"
    media.touch()
    for timestamp, language in enumerate((regional, "fr"), 1000):
        sidecar = media.with_suffix(f".{language}.srt")
        sidecar.write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\nA sign\n")
        os.utime(sidecar, (timestamp, timestamp))
    result = discover_subtitles(media, [base], probe_func=lambda _: [])
    assert [c.language for c in result.candidates] == [regional, "fr"]


def _track(language, ordinal=0, **kwargs):
    return SubtitleTrack(ordinal + 4, ordinal, None, "subrip", language, **kwargs)


@pytest.mark.parametrize(("tag", "source"), [
    ("may", "ms"), ("msa", "ms"), ("ben", "bn"), ("urd", "ur"), ("tam", "ta"), ("cat", "ca"),
    ("slo", "sk"), ("slk", "sk"), ("srp", "sr"), ("hrv", "hr"), ("swa", "sw"), ("slv", "sl"),
    ("hun", "hu"), ("hu", "hun"), ("HUN", "hu-HU"), ("bul", "bg"), ("bg", "bul"),
    ("nob", "no"), ("nno", "no"), ("nb", "no"), ("nn", "no"), ("nor", "no"),
    ("nor", "nb"), ("no", "nn"), ("nob", "nb-NO"), ("nno", "nn"),
    ("nb", "nob"), ("nn", "nno"), ("eng", "en"), ("ita", "it"), ("en-US", "en"),
])
def test_compatible_stream_tags_keep_original_identifiers_and_win_over_untagged(tag, source):
    selected = _track(tag, 1)
    tracks = [_track("und", default=True), selected]
    assert probe.source_matches(selected, source)
    assert probe.source_tracks(tracks, source) == [selected]
    assert probe.recommendation(tracks, source)["recommended"] == 1
    assert (selected.language, selected.subtitle_ordinal, selected.global_index) == (tag, 1, 5)
    assert probe.source_tracks(tracks, "auto") == tracks
    if tag in {"hun", "bul", "nob", "nno"}:
        assert normalize_language(tag) == tag


@pytest.mark.parametrize(("tag", "source"), [
    ("nn", "nb"), ("nb", "nn"), ("nob", "nn"), ("nno", "nb"), ("spa", "fr"), ("esp", "fr"),
])
def test_incompatible_auto_choice_never_crosses_variants_but_explicit_choice_warns(tmp_path, tag, source):
    track = _track(tag)
    assert not probe.source_matches(track, source)
    with pytest.raises(SourceTrackMismatch, match="source-track-mismatch"):
        probe.source_tracks([track], source)
    assert probe.recommendation([track], source)["recommended"] is None
    assert probe.source_tracks([track, _track("und", 1)], source) == [_track("und", 1)]
    trace = {}
    assert extract.choose_track(tmp_path / "video.mkv", [track], tmp_path, source, "0", None,
                                extract.auto_select_subtitle_track, trace=trace) is track
    assert "source-track-mismatch" in trace["track_warning"]


def test_norwegian_priority_precedes_title_ranking_and_preserves_ambiguity(tmp_path):
    nb = _track("nob", title="Full")
    nn = _track("nno", 1, title="Full")
    generic = _track("nor", 2)
    assert probe.source_tracks([nb, nn, generic], "no") == [generic]
    assert probe.source_tracks([generic, nb, nn], "nb") == [nb]
    assert probe.source_tracks([generic, nb, nn], "nn") == [nn]
    assert probe.source_tracks([generic, nn], "nb") == [generic]
    eligible = probe.source_tracks([nb, nn], "no")
    assert eligible == [nb, nn]
    assert probe.select_subtitle_track(eligible).confidence == "low"
    with pytest.raises(ValueError, match="Ambiguous"):
        extract.auto_select_subtitle_track(tmp_path / "film.mkv", eligible, tmp_path,
                                           extract_func=lambda *_: None, require_clear_choice=True)
    assert probe.recommendation([nb, _track("nno", 1, forced=True)], "no")["recommended"] == 0


def test_folder_and_playback_preferences_recognize_compatible_embedded_metadata(tmp_path):
    media, unknown = tmp_path / "Same.mkv", tmp_path / "Same.srt"
    for raw, requested in [("hun", "hu"), ("bul", "bg"), ("nob", "no"), ("nor", "nb")]:
        tracks = [_track("eng", default=True), _track(raw, 1)]
        plan, = plan_episode_sources([media, unknown], [requested], probe=lambda _: tracks)
        assert plan.chosen == media
        assert probe.select_subtitle_track(tracks, [requested]).selected is tracks[1]
    plan, = plan_episode_sources([media, unknown], ["nn"], probe=lambda _: [_track("nob")])
    assert plan.chosen == unknown


HUNGARIAN = ["Nyisd ki az ajtót.", "Csukd be az ablakot.", "Várj itt.", "Kint esik.", "Hol a kulcs?",
             "Indul a vonat.", "Már késő.", "Hívj fel.", "Látom a hidat.", "Menjünk haza."]
FRENCH = ["Ouvre la porte.", "Ferme la fenêtre.", "Attends ici.", "Il pleut dehors.", "Où est la clé ?",
          "Le train part.", "Il est déjà tard.", "Appelle-moi.", "Je vois le pont.", "Rentrons chez nous."]


def _srt(lines):
    return "\n\n".join(f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},900\n{line}"
                       for i, line in enumerate(lines, 1)) + "\n"


@pytest.fixture(scope="module")
def container_bytes(tmp_path_factory):
    tool = core.find_executable("ffmpeg")
    if not tool or not core.find_executable("ffprobe"):
        pytest.skip("FFmpeg and FFprobe required for generated streams")
    folder = tmp_path_factory.mktemp("language-streams")
    movie = folder / "streams.mkv"
    tags = ["eng", "hun", "nno", "nob", "bul"]
    args = [tool, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=2:d=12"]
    for tag in tags:
        path = folder / f"{tag}.srt"
        lines = HUNGARIAN if tag == "hun" else [f"Different stream {tag} {i}" for i in range(10)]
        path.write_bytes(_srt(lines).encode())
        args.extend(["-i", str(path)])
    args.extend(["-map", "0:v", "-c:v", "mpeg4", "-c:s", "srt"])
    for ordinal, tag in enumerate(tags):
        args.extend(["-map", f"{ordinal + 1}:s", f"-metadata:s:s:{ordinal}", f"language={tag}"])
    subprocess.run([*args, str(movie)], check=True, timeout=30)
    return movie.read_bytes()


@pytest.fixture
def movie(tmp_path, container_bytes):
    video = tmp_path / "Journey.It.mkv"
    video.write_bytes(container_bytes)
    return video


@pytest.mark.slow
def test_scans_estimate_and_live_review_select_the_actual_stream(movie, monkeypatch):
    monkeypatch.setattr(http, "open_provider_request", lambda *a, **kw: pytest.fail("Unexpected request"))
    app = create_app(config_loader=core.default_config, job_db_path=movie.parent / "jobs.db")
    app.state.nyx_runtime.playbacks.cache_root = movie.parent / "cache"
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        for source, ordinal in [("hu", 1), ("nn", 2), ("nb", 3), ("bg", 4)]:
            scan = client.post("/api/media/scan", json={"path": str(movie), "source_language": source}).json()
            assert scan["recommended"] == ordinal
            assert [t["subtitle_ordinal"] for t in scan["tracks"] if t["source_match"]] == [ordinal]
            assert scan["tracks"][ordinal]["global_index"] == ordinal + 1
        preview = client.post("/api/folders/discover", json={
            "path": str(movie.parent), "source_language": "hu", "target_language": "it",
        }).json()
        row, = preview["items"]
        assert row["selected"] and row["track"]["ordinal"] == 1 and row["track"]["language"] == "hun"
        opened = client.post("/api/playback/open", json={
            "media_path": str(movie), "preferred_languages": ["hu"],
        }).json()
        key = opened["recommended_id"]
        base = f"/api/playback/{opened['session_id']}"
        assert next(t for t in opened["tracks"] if t["id"] == key)["source_id"] == "stream-1"
        cues = client.get(f"{base}/tracks/{key}/cues").json()["cues"]
        assert [row["text"] for row in cues] == HUNGARIAN
        sidecar = movie.with_name("It.Follows.ar.srt")
        sidecar.write_bytes(_srt(["مقطع خارجي"]).encode("utf-8-sig"))
        added = client.post(base + "/subtitles/add", json={"path": str(sidecar)}).json()["track"]
        assert added["language"] == "ar"
        assert client.post(base + "/subtitles/select", json={"track_id": added["id"]}).status_code == 200
        assert client.get(f"{base}/tracks/{added['id']}/cues").json()["cues"][0]["text"] == "مقطع خارجي"
    agent = AgentService(config_loader=core.default_config, allowed_roots=[movie.parent])
    result, code = agent.execute(AgentRequest(AgentAction.INSPECT, {
        "input_path": str(movie), "source_language": "hu",
    }))
    assert code == 0 and result.result["recommended"] == 1 and result.usage["provider_requests"] == 0
    with core.prepare_estimate_input(movie, core.default_config(), source_language="nb") as prepared:
        assert "Different stream nob" in prepared.path.read_text(encoding="utf-8-sig")


@pytest.mark.slow
@pytest.mark.parametrize("route", ["cli", "jobs"])
def test_generated_stream_exact_request_and_reopened_mapping(movie, container_bytes, route, monkeypatch):
    def config():
        cfg = core.default_config()
        cfg["general"].update(default_quality="fast", add_translator_note=False, character_name_style="off")
        cfg["providers"]["openrouter"].update(enabled=True, api_key="offline")
        return cfg

    calls = []

    def send(request, *, timeout):
        messages = json.loads(request.data)["messages"]
        rows = json.loads(messages[-1]["content"].rsplit(PAYLOAD_HEADER, 1)[1])
        calls.append((request.host, rows))
        assert len(calls) == 1 and "Hungarian (hu)" in messages[0]["content"]
        assert "Different stream" not in str(messages) and "00:00:" not in str(messages)
        answers = {str(i): line for i, line in enumerate(FRENCH, 1)}
        reply = {"choices": [{"message": {"content": json.dumps(answers)}}]}
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(http, "open_provider_request", send)
    monkeypatch.setattr(core, "load_config", config)
    with pytest.raises(SourceTrackMismatch):
        core.translate_video_file(movie, "fr", "it", "openrouter", config())
    assert not calls
    if route == "cli":
        assert core.main(["--video", str(movie), "--from", "hu", "--to", "fr", "--provider", "openrouter",
                          "--quality", "fast", "--translator-note", "off"]) == 0
    else:
        service = GuiJobService(config, db_path=movie.parent / "jobs.sqlite")
        try:
            job = service.submit(GuiJobSpec(input_path=str(movie), source_language="hu", target_languages=("fr",),
                                            provider="openrouter", quality="fast", estimate_cost=False,
                                            character_name_style="off", translator_note="off"))
            deadline = time.monotonic() + 30
            while job.state not in TERMINAL_JOB_STATES and time.monotonic() < deadline:
                time.sleep(0.02)
            assert job.state == JobState.COMPLETED, job.message
        finally:
            service.shutdown()
    assert calls == [("openrouter.ai", [{"id": str(i), "text": line} for i, line in enumerate(HUNGARIAN, 1)])]
    saved, = movie.parent.glob("*.fr.srt")
    opening = "" if route == "cli" else "0\n00:00:00,000 --> 00:00:03,000\n{\\an8}Translated by SubNyx\n\n"
    assert saved.read_text(encoding="utf-8-sig").strip() == opening + _srt(FRENCH).strip()
    assert movie.read_bytes() == container_bytes
