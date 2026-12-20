"""Source and stream identity from scan through local extraction."""
import json
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.contracts import AgentAction, AgentRequest
from nyx_ai_translator.agent.service import AgentService
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.media import extract, probe
from nyx_ai_translator.media.folder_sources import describe_source, plan_episode_sources
from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.playback.discovery import discover_subtitles
from phase31_support import _offline_guard

EN = SubtitleTrack(3, 0, None, "subrip", "eng", "Full dialogue", default=True)
JA = SubtitleTrack(7, 1, None, "subrip", "jpn")
SRT = "1\n00:00:04,000 --> 00:00:05,500\n{}\n\n2\n00:00:07,000 --> 00:00:09,000\nGoodbye.\n"


@pytest.fixture
def video(tmp_path, monkeypatch):
    path = tmp_path / "Ep.mkv"
    path.write_bytes(b"synthetic")
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kw: None)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [EN, JA])

    def fake_extract(video, track, directory):
        out = directory / "track.srt"
        core.ownership.write_output(out, SRT.format("Tokyo" if track == JA else "London").encode())
        return out

    monkeypatch.setattr(core, "extract_embedded_subtitle", fake_extract)
    return path


def test_folder_auto_uses_source_at_dispatch(video, monkeypatch):
    video.with_suffix(".ja.srt").write_text(SRT.format("Sidecar"), encoding="utf8")
    sent = []
    cfg = core.default_config()
    cfg["general"].update(default_quality="fast", add_translator_note=False)

    def translate(units, *args, **kwargs):
        sent.extend(u.text for u in units)
        return {"1": "Bonjour tout le monde.", "2": "Au revoir et bonne journée."}

    monkeypatch.setattr(core, "translate_units", translate)
    with _offline_guard(deny_dispatch=False):
        results = core.translate_folder(video.parent, "ja", "fr", "free", cfg, preferred_languages=["eng"])
    assert sent == ["Tokyo", "Goodbye."], results
    output = video.with_suffix(".fr.srt")
    assert output.read_bytes().startswith(b"\xef\xbb\xbf")
    doc = core.parse_subtitle_text(output.read_text(encoding="utf-8-sig"), ".srt")
    assert [(c["number"], c["start"], c["end"]) for c in doc.cues] == [
        ("1", "00:00:04,000", "00:00:05,500"), ("2", "00:00:07,000", "00:00:09,000")]


def test_no_match_stops_before_extraction(video, monkeypatch):
    monkeypatch.setattr(core, "extract_embedded_subtitle", lambda *_: pytest.fail("extracted wrong track"))
    with pytest.raises(ValueError, match="source-track-mismatch.*eng.*jpn"):
        core.translate_video_file(video, "de", "ar", "free", core.default_config())


def test_explicit_zero_overrides_source_with_warning(video, monkeypatch):
    messages = []
    monkeypatch.setattr(core, "translate_subtitle_file", lambda path, *a, **k: path.read_text(encoding="utf8"))
    result = core.translate_video_file(video, "ja", "fr", "free", core.default_config(),
                                       track_choice="0", progress=messages.append)
    assert "London" in result
    assert any("source-track-mismatch" in line for line in messages)


@pytest.mark.parametrize("label,other,source", [("und", [], "en"), ("", [JA], "de")])
def test_untagged_fallback(video, monkeypatch, label, other, source):
    untagged = SubtitleTrack(3, 0, None, "mov_text", label)
    tracks = [untagged, *other]
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: tracks)
    monkeypatch.setattr(core, "translate_subtitle_file", lambda path, src, *a, **k: src)
    messages, trace = [], {}
    result = core.translate_video_file(video, source, "fr", "free", core.default_config(),
                                       preferred_languages=["jpn"], progress=messages.append, trace=trace)
    assert result == source and trace["selected_track"]["global_index"] == 3
    assert [item["subtitle_ordinal"] for item in trace["selection"]["ranked"]] == [0]
    notice = trace["selection"]["explanation"]
    assert notice != probe.select_subtitle_track([untagged], ["jpn"]).explanation()
    assert source in notice and messages.count(notice) == 1
    assert "track_warning" not in trace


def test_untagged_explicit_choice(video, monkeypatch):
    untagged = SubtitleTrack(3, 0, None, "subrip", "und")
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [untagged])
    monkeypatch.setattr(core, "translate_subtitle_file", lambda path, *a, **k: path)
    trace, messages = {}, []
    core.translate_video_file(video, "en", "fr", "free", core.default_config(),
                              track_choice="0", progress=messages.append, trace=trace)
    assert "track_warning" not in trace and not any("source-track-mismatch" in m for m in messages)


def test_untagged_folder_preview(video, monkeypatch):
    untagged = SubtitleTrack(3, 0, None, "subrip", "und")
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [untagged])
    app = create_app(session_token="g1", config_loader=core.default_config, job_db_path=video.parent/"jobs.db")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        folder = client.post("/api/folders/discover", json={"path": str(video.parent), "source_language": "en"}).json()
        item = folder["items"][0]
        assert item["selectable"] and item["selected"] and item["track"]["ordinal"] == 0
        scan = client.post("/api/media/scan", json={"path": str(video), "source_language": "en"}).json()
        assert scan["recommended"] == 0 and scan["tracks"][0]["source_match"]
        assert "+15 unlabelled" in scan["explanation"] and "preferred language und" not in scan["explanation"]


def test_menu_source_before_auto(video, monkeypatch, capsys):
    choices = iter(["1", "7"])
    prompts = []
    picked = []

    def ask(label, *args):
        prompts.append(label)
        if label == "Choice":
            return next(choices)
        return {"Enter video file path": str(video), "Source language": "ja", "Target language": "fr",
                "Select subtitle track number or auto": "auto"}[label]

    monkeypatch.setattr(core, "prompt", ask)
    monkeypatch.setattr(core, "choose_provider", lambda cfg: "free")
    monkeypatch.setattr(core, "translate_input_file", lambda *a, **kw: picked.append(kw["track_choice"]))
    core.interactive(core.default_config())
    assert picked == ["1"]
    assert prompts.index("Source language") < prompts.index("Select subtitle track number or auto")
    assert "ja -> fr" in capsys.readouterr().out


def test_gui_scan_folder_and_estimate(video, monkeypatch):
    seen = []
    original = core.read_subtitle_text

    def read(path, **kw):
        decision = original(path, **kw)
        seen.append(decision.text)
        return decision

    monkeypatch.setattr(core, "read_subtitle_text", read)
    app = create_app(session_token="g1", config_loader=core.default_config, job_db_path=video.parent/"jobs.db")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        scan = client.post("/api/media/scan", json={"path": str(video), "source_language": "ja"}).json()
        assert scan["recommended"] == 1
        missing = client.post("/api/media/scan", json={"path": str(video), "source_language": "de"}).json()
        assert missing["recommended"] is None and len(missing["tracks"]) == 2
        folder = client.post("/api/folders/discover", json={"path": str(video.parent), "source_language": "ja"}).json()
        assert folder["items"][0]["track"]["ordinal"] == 1
        for track, word in [("auto", "Tokyo"), (0, "London")]:
            res = client.post("/api/estimate", json={"input_path": str(video), "prepare_embedded": True,
                                                     "source_language": "ja", "track": track})
            assert res.status_code == 200, res.text
            assert word in seen[-1]


def test_agent_estimate_source(video):
    agent = AgentService(config_loader=core.default_config, allowed_roots=[video.parent])
    response, code = agent.execute(AgentRequest(AgentAction.ESTIMATE, {"input_path": str(video), "source_language": "de"}))
    assert code == 2 and "source-track-mismatch" in response.json_text()


def test_filter_before_sampling_and_unsupported_fallback(video, monkeypatch):
    unknown = SubtitleTrack(8, 2, None, "subrip", "und")
    forced = SubtitleTrack(9, 3, None, "ass", "jpn", "Signs", forced=True)
    sdh = SubtitleTrack(10, 4, None, "subrip", "ja", dispositions={"hearing_impaired": True})
    tracks = [EN, JA, unknown, forced, sdh]
    sampled = []

    def extract_candidate(_video, track, _root):
        sampled.append(track)
        raise RuntimeError("use metadata")

    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: tracks)
    monkeypatch.setattr(core, "extract_embedded_subtitle", extract_candidate)
    with pytest.raises(RuntimeError, match="use metadata"):
        with core.prepare_estimate_input(video, core.default_config(), source_language="ja-JP"):
            pytest.fail("no extracted file")
    assert sampled[-1] == JA and set(t.language for t in sampled) <= {"ja", "jpn"}
    assert probe.recommendation([unknown], "ja")["recommended"] == 2
    assert probe.recommendation([unknown], "auto")["recommended"] == 2
    dvd = SubtitleTrack(2, 0, None, "dvd_subtitle", "eng")
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _: [dvd])
    with pytest.raises(RuntimeError, match="PGS/SUP"):
        with core.prepare_estimate_input(video, core.default_config()):
            pytest.fail("unsupported image was prepared")
    assert dvd not in sampled


def test_rescan_derivatives_and_disc(tmp_path):
    names = ["Ep.ja.srt", "Ep.ocr.en.srt", "Ep.ocr.en.2.srt", "Ep.fr.reviewed-2.srt",
             "Ep.ja.2.reviewed.srt", "Ep.ar.2.reviewed-3.srt", "Show.2024.ts", "stream/Other.M2TS",
             "Disc/bDmV/StReAm/00000.m2ts", "Ep.ocr.news.srt", "The.reviewed-2.story.en.srt"]
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(SRT.format("Hello"), encoding="utf8")
    plan = core.plan_folder_inputs(tmp_path, "ar", recursive=True, source_language="ja")
    assert {p.name for p in plan.queued} == {"Ep.ja.srt", "Show.2024.ts", "Other.M2TS",
                                            "Ep.ocr.news.srt", "The.reviewed-2.story.en.srt"}
    assert core.is_translated_target_file(Path(names[5]), "ar")
    for name in names[1:6]:
        assert describe_source(Path(name)).episode == "ep"
    assert tmp_path / names[8] in core.discover_batch_inputs(tmp_path, "ar", recursive=True, explicit=True)
    assert describe_source(Path("Ep.ocr.zh-Hans.2.srt")).derived
    picked = tmp_path / names[2]
    assert plan_episode_sources([picked], ["ja"], picks=[picked])[0].chosen == picked


def test_hindi_or_hearing_impaired(tmp_path):
    movie = tmp_path / "Movie.mkv"
    movie.touch()
    hi = movie.with_suffix(".HI.srt")
    hi.write_text(SRT.format("आप कैसे हैं और आज आप कहाँ जा रहे हैं? मैं घर पर आपका इंतजार कर रहा हूँ।"), encoding="utf8")
    en = movie.with_suffix(".en.hi.srt")
    en.write_text(SRT.format("Where are you going?"), encoding="utf8")
    assert describe_source(en).sdh and describe_source(en).language == "en"
    assert plan_episode_sources([hi, en], ["hi"], language_of=lambda _: "hi")[0].chosen == hi
    tracks = {c.path: c for c in discover_subtitles(movie, ["hi"], probe_func=lambda _: []).candidates}
    assert tracks[hi].language == "hi" and not tracks[hi].hearing_impaired
    assert tracks[en].language == "en" and tracks[en].hearing_impaired
    hi.write_text(SRT.format("Where are you going tonight?"), encoding="utf8")
    assert describe_source(hi).sdh
    assert not core.is_translated_target_file(hi, "hi")
    assert plan_episode_sources([hi], ["en"], language_of=lambda _: "en", target_language="hi")[0].chosen == hi
    assert plan_episode_sources([hi], ["en"], language_of=lambda _: "hi", target_language="hi")[0].chosen is None
    assert describe_source(Path("Movie.hin.srt")).language == "hi"


@pytest.mark.parametrize("codec", ["dvb_teletext", "hdmv_text_subtitle", "textst"])
def test_unsupported_never_beats_usable(codec):
    bad = SubtitleTrack(0, 0, None, codec, "eng", "Main")
    assert bad.kind == "unknown"
    assert core.select_subtitle_track([bad, JA], ["en"]).selected == JA


@pytest.mark.parametrize("metadata,expected", [
    ([("eng", "S_TEXT/UTF8"), ("jpn", "S_TEXT/UTF8")], [4, 8]),
    ([("eng", "S_TEXT/UTF8")], [None, None]),
    ([("jpn", "S_TEXT/UTF8"), ("eng", "S_TEXT/UTF8")], [None, None]),
    ([("eng", "S_TEXT/ASS"), ("jpn", "S_TEXT/UTF8")], [None, None]),
])
def test_mapping(tmp_path, metadata, expected):
    assert mapping(tmp_path, metadata, [EN, JA]) == expected


def mapping(tmp_path, metadata, streams):
    def run(args, timeout):
        body = {"streams": [{"codec_type": "subtitle", "codec_name": t.codec, "index": t.global_index,
                             "tags": {"language": t.language}} for t in streams]} if args[0] == "ffprobe" else {
            "tracks": [{"type": "subtitles", "id": i, "properties": {"language": lang, "codec_id": codec}}
                       for i, (lang, codec) in zip([4, 8], metadata)]}
        return subprocess.CompletedProcess(args, 0, json.dumps(body), "")

    tracks = probe.ffprobe_subtitle_tracks(tmp_path/"movie.mkv", find_executable_func=str, run_command_func=run)
    return [t.matroska_track_id for t in tracks]


def test_indistinguishable_tracks(tmp_path):
    other = SubtitleTrack(7, 1, None, "subrip", "eng")
    assert mapping(tmp_path, [("eng", "S_TEXT/UTF8")] * 2, [EN, other]) == [None, None]


def test_bounded_tool_failure(tmp_path):
    video = tmp_path / "film.mp4"
    video.touch()

    def run(args, timeout):
        return subprocess.CompletedProcess(args, 1, "", "ffmpeg version " + "x"*4000 + "\napi_key=private-fixture")
    with pytest.raises(RuntimeError) as caught:
        extract.extract_embedded_subtitle(video, EN, tmp_path, find_executable_func=str, run_command_func=run)
    assert len(str(caught.value)) < 400 and "private-fixture" not in str(caught.value)


@pytest.fixture(scope="module")
def containers(tmp_path_factory):
    ffmpeg = core.find_executable("ffmpeg")
    if not ffmpeg or not core.find_executable("ffprobe"):
        pytest.skip("ffmpeg and ffprobe required")
    root = tmp_path_factory.mktemp("containers")
    for lang in ("eng", "jpn"):
        (root / f"{lang}.srt").write_text(SRT.format(lang), encoding="utf8")
    args = [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=2:d=10",
            "-i", str(root/"eng.srt"), "-i", str(root/"jpn.srt")]
    files = {}
    for ext in ("mp4", "mov", "mkv"):
        files[ext] = root / ("film." + ext)
        args += ["-map", "0:v", "-map", "1:s", "-map", "2:s", "-c:v", "mpeg4",
                 "-c:s", "srt" if ext == "mkv" else "mov_text", "-metadata:s:s:0", "language=eng",
                 "-metadata:s:s:1", "language=jpn", str(files[ext])]
    subprocess.run(args, check=True, timeout=30)
    return files


@pytest.mark.slow
@pytest.mark.parametrize("ext", ["mp4", "mov", "mkv"])
def test_real_stream_and_timing(containers, ext, tmp_path):
    video = containers[ext]
    before = video.read_bytes()
    track = core.ffprobe_subtitle_tracks(video)[1]
    assert track.global_index == 2
    out = core.extract_embedded_subtitle(video, track, tmp_path)
    doc = core.parse_subtitle_text(out.read_text(encoding="utf-8-sig"), ".srt")
    assert "jpn" in doc.units[0].text and "eng" not in doc.units[0].text
    assert [(c["start"], c["end"]) for c in doc.cues] == [
        ("00:00:04,000", "00:00:05,500"), ("00:00:07,000", "00:00:09,000")]
    assert video.read_bytes() == before
