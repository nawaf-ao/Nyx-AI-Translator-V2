import csv
import json
import subprocess
from pathlib import Path

from nyx_ai_translator import core
from nyx_ai_translator.media import extract, probe, tools
from nyx_ai_translator.models import BatchResult, SubtitleTrack, TrackScore, TrackSelection
from nyx_ai_translator.reports.artifacts import write_batch_reports
from nyx_ai_translator.reports.manifest import BatchManifest


def test_core_uses_extracted_media_models_and_report_manifest():
    assert core.SubtitleTrack is SubtitleTrack
    assert core.TrackScore is TrackScore
    assert core.TrackSelection is TrackSelection
    assert core.BatchResult is BatchResult
    assert core.BatchManifest is BatchManifest
    assert core.write_batch_reports is write_batch_reports


def test_media_implementations_live_outside_core():
    assert tools.find_executable.__module__ == "nyx_ai_translator.media.tools"
    assert probe.ffprobe_subtitle_tracks.__module__ == "nyx_ai_translator.media.probe"
    assert extract.extract_embedded_subtitle.__module__ == "nyx_ai_translator.media.extract"


def test_probe_module_keeps_global_and_matroska_ids_separate(tmp_path):
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"mkv")

    class Result:
        returncode = 0
        stderr = ""
        stdout = json.dumps({"streams": [
            {"index": 3, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "eng"}, "disposition": {}},
        ]})

    tracks = probe.ffprobe_subtitle_tracks(
        video, find_executable_func=lambda name: name,
        run_command_func=lambda args, **kw: Result() if args[0] == "ffprobe" else
        subprocess.CompletedProcess(args, 0, json.dumps({"tracks": [
            {"type": "subtitles", "id": 7, "properties": {"language": "eng", "codec_id": "S_TEXT/ASS"}},
        ]})),
    )
    assert (tracks[0].global_index, tracks[0].subtitle_ordinal, tracks[0].matroska_track_id) == (3, 0, 7)


def test_extraction_module_uses_global_stream_index(tmp_path):
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"mkv")
    track = SubtitleTrack(4, 1, None, "ass", "eng")
    commands = []

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    def run(command, **kwargs):
        commands.append(command)
        Path(command[-1]).write_text(
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Hello\n",
            encoding="utf-8",
        )
        return Result()

    output = extract.extract_embedded_subtitle(
        video, track, tmp_path / "out",
        find_executable_func=lambda name: "ffmpeg" if name == "ffmpeg" else None,
        run_command_func=run,
    )
    assert output.exists()
    assert "-copyts" in commands[0]
    assert commands[0].index("-copyts") < commands[0].index("-i")
    assert commands[0][commands[0].index("-map") + 1] == "0:4"


def test_extraction_timeout_scales_for_large_nas_media():
    assert extract.extraction_timeout_seconds(1024 * 1024) == 180
    timeout = extract.extraction_timeout_seconds(31_837_699_733)
    assert timeout >= 3_800
    assert timeout <= 6 * 60 * 60


def test_report_module_preserves_jobs_csv_contract(tmp_path):
    source = tmp_path / "sample.srt"
    source.write_text("sample", encoding="utf-8")
    manifest = BatchManifest(tmp_path / "reports")
    run_id = manifest.start_run({})
    manifest.seed_jobs(run_id, [source])
    manifest.finish_run(run_id)
    paths = write_batch_reports(manifest, run_id, html_path=False, json_path=True)
    with paths["csv"].open("r", encoding="utf-8", newline="") as handle:
        header = next(csv.reader(handle))
    assert header[:4] == ["input_path", "status", "output_path", "attempts"]
    assert header[-8:] == [
        "chunk_count", "adaptive_initial_limit", "adaptive_minimum_limit",
        "adaptive_final_limit", "rate_limit_events", "concurrency_reductions",
        "concurrency_recoveries", "global_cooldown_seconds",
    ]
    manifest.close()
