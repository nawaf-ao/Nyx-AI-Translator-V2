import importlib.util
import json
import pytest
import re
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "Nyx-AI-Translator.py"


def load_module():
    # Keep the legacy launcher test module distinct from the public package name.
    spec = importlib.util.spec_from_file_location("nyx_ai_translator_legacy_tests", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_cli_version_flag(capsys):
    nyx = load_module()

    with pytest.raises(SystemExit) as exc_info:
        nyx.main(["--version"])

    assert exc_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"{nyx.DISPLAY_NAME} {nyx.VERSION}"


def test_srt_roundtrip_translates_only_text_and_preserves_timing():
    nyx = load_module()
    source = """1\n00:00:01,000 --> 00:00:03,000\nHello, world!\n\n2\n00:00:04,000 --> 00:00:05,500\nHow are you?\n"""
    doc = nyx.parse_subtitle_text(source, ".srt")
    assert [u.text for u in doc.units] == ["Hello, world!", "How are you?"]

    rebuilt = nyx.rebuild_subtitle(doc, {doc.units[0].id: "مرحبا بالعالم!", doc.units[1].id: "كيف حالك؟"})

    assert "00:00:01,000 --> 00:00:03,000" in rebuilt
    assert "00:00:04,000 --> 00:00:05,500" in rebuilt
    assert "مرحبا بالعالم!" in rebuilt
    assert "كيف حالك؟" in rebuilt
    assert "Hello, world!" not in rebuilt


def test_ass_roundtrip_preserves_dialogue_shell_and_inline_tags():
    nyx = load_module()
    source = """[Script Info]\nTitle: Test\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour\nStyle: Default,Arial,20,&H00FFFFFF\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\an8}Hello, {\\i1}friend{\\i0}!\n"""
    doc = nyx.parse_subtitle_text(source, ".ass")
    assert len(doc.units) == 1
    assert doc.units[0].text == "Hello, <TAG_2>friend<TAG_3>!"
    assert doc.units[0].tags["<TAG_1>"] == "{\\an8}"

    rebuilt = nyx.rebuild_subtitle(doc, {doc.units[0].id: "مرحبا، <TAG_2>صديقي<TAG_3>!"})

    assert "[Script Info]" in rebuilt
    assert "0:00:01.00,0:00:03.00,Default" in rebuilt
    assert "{\\an8}مرحبا، {\\i1}صديقي{\\i0}!" in rebuilt
    assert "Hello" not in rebuilt


def test_ass_control_sequences_are_protected_and_restored():
    nyx = load_module()
    source = """[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Come here\\Nnext month and stay\\hclose\n"""
    doc = nyx.parse_subtitle_text(source, ".ass")

    assert "\\N" not in doc.units[0].text
    assert "\\h" not in doc.units[0].text
    assert "<ASS_BREAK_" in doc.units[0].text

    rebuilt = nyx.rebuild_subtitle(doc, {doc.units[0].id: "تعال هنا<ASS_BREAK_1>الشهر القادم وابق<ASS_BREAK_2>قريبًا"})

    assert "تعال هنا\\Nالشهر القادم وابق\\hقريبًا" in rebuilt


def test_vtt_is_parsed_and_rebuilt_without_losing_webvtt_metadata():
    nyx = load_module()
    source = """WEBVTT\n\n00:00:01.000 --> 00:00:03.000 line:90%\nHello there\n"""
    doc = nyx.parse_subtitle_text(source, ".vtt")
    assert doc.output_ext == ".vtt"
    assert [u.text for u in doc.units] == ["Hello there"]

    rebuilt = nyx.rebuild_subtitle(doc, {doc.units[0].id: "أهلا"})
    assert "00:00:01.000 --> 00:00:03.000 line:90%\nأهلا" in rebuilt
    assert rebuilt.startswith("WEBVTT")


def test_validate_warns_on_suspicious_english_leftovers_for_arabic():
    nyx = load_module()
    source = """1\n00:00:01,000 --> 00:00:03,000\nHello\n"""
    doc = nyx.parse_subtitle_text(source, ".srt")
    output = nyx.rebuild_subtitle(doc, {doc.units[0].id: "مرحبا and welcome"})

    result = nyx.validate_output(doc, output, target_language="ar")

    assert result.ok
    assert any("likely untranslated English words" in warning for warning in result.warnings)


def test_translate_units_uses_large_chunks_first_then_smaller_retry():
    nyx = load_module()
    units = [nyx.TranslationUnit(id=str(i), text="x" * 100, original_text="x" * 100) for i in range(40)]
    normal_chunks = nyx.chunk_units(units, max_chars=3500)
    smaller_chunks = nyx.chunk_units(units, max_chars=1800)

    assert len(normal_chunks) < len(smaller_chunks)


def test_output_path_uses_language_suffix_and_avoids_overwrite(tmp_path):
    nyx = load_module()
    src = tmp_path / "Episode 01.en.ass"
    src.write_text("dummy", encoding="utf-8")
    existing = tmp_path / "Episode 01.ar.ass"
    existing.write_text("existing", encoding="utf-8")

    out = nyx.make_output_path(src, "ar", ".ass", overwrite=False)

    assert out.name == "Episode 01.ar.2.ass"


def test_validate_rejects_empty_output_cues_when_source_has_text():
    nyx = load_module()
    source = """1\n00:00:01,000 --> 00:00:03,000\nHello\n\n2\n00:00:04,000 --> 00:00:05,000\nWorld\n\n3\n00:00:06,000 --> 00:00:07,000\nAgain\n"""
    doc = nyx.parse_subtitle_text(source, ".srt")
    bad = """1\n00:00:01,000 --> 00:00:03,000\nمرحبا\n\n2\n00:00:04,000 --> 00:00:05,000\n\n3\n00:00:06,000 --> 00:00:07,000\nمرة أخرى\n"""

    result = nyx.validate_output(doc, bad, target_language="ar")

    assert not result.ok
    assert any("empty translated cue/event(s)" in error for error in result.errors)


def test_validate_rejects_empty_or_missing_translations():
    nyx = load_module()
    source = """1\n00:00:01,000 --> 00:00:03,000\nHello\n"""
    doc = nyx.parse_subtitle_text(source, ".srt")
    bad = nyx.rebuild_subtitle(doc, {doc.units[0].id: ""})
    result = nyx.validate_output(doc, bad, target_language="ar")
    assert not result.ok


def test_interactive_embedded_scan_error_does_not_crash(tmp_path, monkeypatch, capsys):
    nyx = load_module()
    video = tmp_path / "demo.mkv"
    video.write_text("not a real video", encoding="utf-8")
    answers = iter(["1", str(video), "n", "7"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    monkeypatch.setattr(nyx, "ensure_embedded_dependencies", lambda offer_install=False: None)
    monkeypatch.setattr(nyx, "ffprobe_subtitle_tracks", lambda _video: (_ for _ in ()).throw(RuntimeError("ffprobe failed badly")))

    nyx.interactive(nyx.default_config())

    output = capsys.readouterr().out
    assert "Could not scan embedded subtitles" in output
    assert "ffprobe failed badly" in output


def test_ffprobe_tracks_keep_global_subtitle_and_matroska_ids_separate(tmp_path, monkeypatch):
    nyx = load_module()
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"mkv")
    monkeypatch.setattr(nyx, "find_executable", lambda name: name)
    class Inventory:
        returncode = 0
        stdout = json.dumps({"tracks": [
            {"type": "subtitles", "id": 5, "properties": {"language": "eng", "codec_id": "S_TEXT/ASS"}},
            {"type": "subtitles", "id": 8, "properties": {"language": "jpn", "codec_id": "S_HDMV/PGS"}},
        ]})

    class Result:
        returncode = 0
        stderr = ""
        stdout = json.dumps({"streams": [
            {"index": 0, "codec_type": "video", "codec_name": "h264"},
            {"index": 3, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "eng"}, "disposition": {"default": 1}},
            {"index": 6, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "jpn"}, "disposition": {"forced": 1}},
        ]})

    monkeypatch.setattr(nyx, "run_command", lambda args, **kwargs: Inventory() if args[0] == "mkvmerge" else Result())
    tracks = nyx.ffprobe_subtitle_tracks(video)

    assert [(t.global_index, t.subtitle_ordinal, t.matroska_track_id) for t in tracks] == [(3, 0, 5), (6, 1, 8)]
    assert tracks[0].kind == "text"
    assert tracks[1].kind == "image"


def test_matroska_track_ids_are_read_independently_from_ffprobe(tmp_path, monkeypatch):
    nyx = load_module()
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"mkv")
    monkeypatch.setattr(nyx, "find_executable", lambda name: "mkvmerge.exe" if name == "mkvmerge" else None)

    class Result:
        returncode = 0
        stderr = ""
        stdout = json.dumps({"tracks": [
            {"id": 0, "type": "video"},
            {"id": 2, "type": "subtitles"},
            {"id": 7, "type": "subtitles"},
        ]})

    monkeypatch.setattr(nyx, "run_command", lambda *args, **kwargs: Result())
    assert nyx.matroska_subtitle_track_ids(video) == [2, 7]


def test_extraction_maps_ffmpeg_by_global_stream_index(tmp_path, monkeypatch):
    nyx = load_module()
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"mkv")
    track = nyx.SubtitleTrack(6, 1, 8, "ass", "eng")
    commands = []
    monkeypatch.setattr(nyx, "find_executable", lambda name: "ffmpeg.exe" if name == "ffmpeg" else None)

    class Result:
        returncode = 0
        stderr = ""

    def fake_run(command, **kwargs):
        commands.append(command)
        Path(command[-1]).write_text("[Events]\nDialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Hello", encoding="utf-8")
        return Result()

    monkeypatch.setattr(nyx, "run_command", fake_run)
    out = nyx.extract_embedded_subtitle(video, track, tmp_path / "extract")

    assert "0:6" in commands[0]
    assert re.fullmatch(r"episode\.[0-9a-f]{12}\.track1\.ass", out.name)


def test_media_temp_stem_distinguishes_same_named_files_in_different_folders(tmp_path):
    nyx = load_module()
    first = tmp_path / "a" / "episode.mkv"
    second = tmp_path / "b" / "episode.mkv"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(b"one")
    second.write_bytes(b"two")

    assert nyx.media_temp_stem(first) != nyx.media_temp_stem(second)


def test_mkvextract_uses_matroska_id_and_validates_text(tmp_path, monkeypatch):
    nyx = load_module()
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"mkv")
    track = nyx.SubtitleTrack(6, 1, 8, "ass", "eng")
    commands = []
    monkeypatch.setattr(nyx, "find_executable", lambda name: f"{name}.exe")

    class Result:
        returncode = 0
        stderr = ""
        stdout = ""

    def fake_run(command, **kwargs):
        commands.append(command)
        Path(command[-1].split(":", 1)[1]).write_text("[Events]\nDialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Hello", encoding="utf-8")
        return Result()

    monkeypatch.setattr(nyx, "run_command", fake_run)
    nyx.extract_embedded_subtitle(video, track, tmp_path / "extract")
    assert commands[0][1] == "tracks"
    assert commands[0][-1].startswith("8:")
    assert all("0:6" not in part for part in commands[0])


def test_invalid_mkvextract_output_falls_back_to_ffmpeg_global_index(tmp_path, monkeypatch):
    nyx = load_module()
    video = tmp_path / "episode.mkv"
    video.write_bytes(b"mkv")
    track = nyx.SubtitleTrack(6, 1, 8, "ass", "eng")
    commands = []
    monkeypatch.setattr(nyx, "find_executable", lambda name: f"{name}.exe")

    class Result:
        returncode = 0
        stderr = ""
        stdout = ""

    def fake_run(command, **kwargs):
        commands.append(command)
        if "-map" in command:
            Path(command[-1]).write_text("[Events]\nDialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Hello", encoding="utf-8")
        else:
            Path(command[-1].split(":", 1)[1]).write_text("", encoding="utf-8")
        return Result()

    monkeypatch.setattr(nyx, "run_command", fake_run)
    out = nyx.extract_embedded_subtitle(video, track, tmp_path / "extract")
    assert len(commands) == 2
    assert "0:6" in commands[1]
    assert out.stat().st_size > 0


def test_vobsub_validation_requires_idx_sub_pair(tmp_path):
    nyx = load_module()
    idx = tmp_path / "track.idx"
    idx.write_text("index", encoding="utf-8")
    track = nyx.SubtitleTrack(3, 0, 2, "dvd_subtitle", "eng")
    with pytest.raises(RuntimeError, match="idx/.sub pair"):
        nyx.validate_extracted_subtitle(idx, track)


def test_needs_ocr_message_contains_codec_language_and_identifiers():
    nyx = load_module()
    track = nyx.SubtitleTrack(6, 1, 8, "hdmv_pgs_subtitle", "eng", "Full PGS")
    message = nyx.needs_ocr_message(track)
    assert message.startswith("needs-ocr:")
    assert "hdmv_pgs_subtitle" in message and "language=eng" in message
    assert "global=6" in message and "subtitle=1" in message and "matroska=8" in message
    assert "--ocr" in message and "--ocr-language" in message
    assert "Suptext" not in message and "Docker" not in message


def test_video_cli_returns_distinct_needs_ocr_status(tmp_path, monkeypatch, capsys):
    nyx = load_module()
    video = tmp_path / "image-subs.mkv"
    video.write_bytes(b"mkv")
    track = nyx.SubtitleTrack(2, 0, 1, "hdmv_pgs_subtitle", "eng")
    monkeypatch.setattr(nyx, "load_config", nyx.default_config)
    monkeypatch.setattr(nyx, "ensure_embedded_dependencies", lambda offer_install=False: None)
    monkeypatch.setattr(nyx, "ffprobe_subtitle_tracks", lambda _video: [track])
    monkeypatch.setattr(nyx, "auto_select_subtitle_track", lambda *args, **kwargs: nyx.TrackSelection(track, [nyx.TrackScore(track, 110, [])], "high"))
    assert nyx.main(["--video", str(video), "--track", "auto", "--to", "ar", "--provider", "free"]) == 3
    assert "needs-ocr:" in capsys.readouterr().err


def test_batch_discovery_skips_translated_outputs(tmp_path):
    nyx = load_module()
    (tmp_path / "a.en.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nHello", encoding="utf-8")
    (tmp_path / "a.ar.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nمرحبا", encoding="utf-8")
    (tmp_path / "a.ar.reviewed.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nمرحبا", encoding="utf-8")
    (tmp_path / "a.ar.1.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nمرحبا", encoding="utf-8")
    (tmp_path / "movie.mkv").write_bytes(b"mkv")
    assert [path.name for path in nyx.discover_batch_inputs(tmp_path, "ar")] == ["a.en.srt", "movie.mkv"]


def test_existing_translation_finds_valid_numbered_collision_output(tmp_path):
    nyx = load_module()
    source = tmp_path / "episode.en.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello", encoding="utf-8")
    numbered = tmp_path / "episode.ar.1.srt"
    numbered.write_text("1\n00:00:00,000 --> 00:00:01,000\nمرحبا بالعالم", encoding="utf-8")
    assert nyx.existing_translation_for(source, "ar", ".srt") == numbered


def test_existing_translation_rejects_obvious_wrong_language_and_invalid_unicode(tmp_path):
    nyx = load_module()
    wrong = tmp_path / "episode.fr.srt"
    wrong.write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nThis is still an English subtitle sentence.\n\n"
        "2\n00:00:03,000 --> 00:00:05,000\nThe translation clearly did not happen.\n",
        encoding="utf-8",
    )
    assert nyx.valid_existing_translation(wrong, "fr") is False
    # 0xff is valid Windows-1252 and is now supported. 0x81 has no safe
    # interpretation in the supported legacy encodings.
    wrong.write_bytes(b"1\n00:00:00,000 --> 00:00:02,000\nBonjour \x81\n")
    assert nyx.valid_existing_translation(wrong, "fr") is False


def test_folder_batch_continues_after_failure_and_skips_valid_existing(tmp_path, monkeypatch):
    nyx = load_module()
    good = tmp_path / "a.en.srt"
    bad = tmp_path / "b.en.srt"
    skip = tmp_path / "c.en.srt"
    for path in (good, bad, skip):
        path.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello", encoding="utf-8")
    (tmp_path / "c.ar.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nمرحبا بالعالم", encoding="utf-8")

    def fake_translate(path, *args, **kwargs):
        if path == bad:
            raise RuntimeError("provider failure")
        output = path.with_name(path.stem.rsplit(".", 1)[0] + ".ar.srt")
        output.write_text("1\n00:00:00,000 --> 00:00:01,000\nمرحبا", encoding="utf-8")
        return output

    monkeypatch.setattr(nyx, "translate_subtitle_file", fake_translate)
    # c.ar.srt is not Nyx output: only the any-valid policy skips it (default nyx-only adds Nyx's own file).
    results = nyx.translate_folder(tmp_path, "en", "ar", "free", nyx.default_config(), skip_existing=True,
                                   existing_subtitles="any-valid")
    assert [result.status for result in results] == ["completed", "failed", "skipped-existing"]


def test_manifest_recovers_stale_job_and_claim_is_exclusive(tmp_path):
    nyx = load_module()
    source = tmp_path / "episode.en.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello", encoding="utf-8")
    first = nyx.BatchManifest(tmp_path / "state")
    run_id = first.start_run({"provider": "free"})
    first.seed_jobs(run_id, [source])
    job_id = first.claim(run_id, source)
    assert job_id is not None
    first.update_job(job_id, "translating")
    first.close()

    resumed = nyx.BatchManifest(tmp_path / "state")
    assert resumed.start_run({"provider": "free"}, resume_run=run_id) == run_id
    assert resumed.pending_paths(run_id) == [source.resolve()]
    assert resumed.claim(run_id, source) == job_id

    competing = nyx.BatchManifest(tmp_path / "state")
    assert competing.claim(run_id, source) is None
    competing.close()
    resumed.close()


def test_manifest_records_completed_artifact(tmp_path):
    nyx = load_module()
    source = tmp_path / "episode.en.srt"
    output = tmp_path / "episode.ar.srt"
    source.write_text("source", encoding="utf-8")
    output.write_text("output", encoding="utf-8")
    manifest = nyx.BatchManifest(tmp_path / "state")
    run_id = manifest.start_run({})
    manifest.seed_jobs(run_id, [source])
    job_id = manifest.claim(run_id, source)
    manifest.update_job(job_id, "completed", output=output)
    manifest.add_artifact(job_id, "translated-output", output)
    row = manifest.connection.execute("SELECT kind,path,sha256 FROM artifacts WHERE job_id=?", (job_id,)).fetchone()
    assert row["kind"] == "translated-output" and row["path"] == str(output) and row["sha256"] == nyx.file_sha256(output)
    manifest.close()


@pytest.mark.parametrize(
    ("job_status", "run_status"),
    [
        ("needs-ocr", "completed-with-errors"),
        ("failed", "completed-with-errors"),
        ("completed-with-warnings", "completed-with-warnings"),
        ("completed", "completed"),
    ],
)
def test_manifest_finish_run_reflects_non_success_statuses(tmp_path, job_status, run_status):
    nyx = load_module()
    source = tmp_path / f"{job_status}.en.srt"
    source.write_text("source", encoding="utf-8")
    manifest = nyx.BatchManifest(tmp_path / job_status)
    run_id = manifest.start_run({})
    manifest.seed_jobs(run_id, [source])
    job_id = manifest.claim(run_id, source)
    manifest.update_job(job_id, job_status)
    manifest.finish_run(run_id)
    saved = manifest.connection.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()[0]
    manifest.close()
    assert saved == run_status


def test_shared_input_pipeline_routes_subtitle_and_video(monkeypatch, tmp_path):
    nyx = load_module()
    subtitle = tmp_path / "episode.srt"
    video = tmp_path / "episode.mkv"
    subtitle.write_text("subtitle", encoding="utf-8")
    video.write_bytes(b"video")
    calls = []
    monkeypatch.setattr(nyx, "translate_subtitle_file", lambda path, *args, **kwargs: calls.append(("subtitle", path, kwargs)) or tmp_path / "sub.ar.srt")
    monkeypatch.setattr(nyx, "translate_video_file", lambda path, *args, **kwargs: calls.append(("video", path, kwargs)) or tmp_path / "video.ar.ass")

    nyx.translate_input_file(subtitle, "en", "ar", "free", nyx.default_config(), resume=True, review_csv=True)
    nyx.translate_input_file(video, "en", "ar", "openrouter", nyx.default_config(), track_choice="auto", resume=True, review_csv=True)

    assert [call[0] for call in calls] == ["subtitle", "video"]
    assert all(call[2]["resume"] and call[2]["review_csv"] for call in calls)


def test_shared_input_pipeline_rejects_unsupported_file(tmp_path):
    nyx = load_module()
    with pytest.raises(ValueError, match="Unsupported input"):
        nyx.translate_input_file(tmp_path / "notes.txt", "en", "ar", "free", nyx.default_config())


def test_checkpoint_preserves_correct_wording_with_legacy_pack(tmp_path, monkeypatch):
    nyx = load_module()
    source = tmp_path / "news.en.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:03,000\nSeniors voted.\n", encoding="utf-8")
    cfg = nyx.default_config()
    cfg["general"].update(domain_pack="fantasy-rpg", add_translator_note=False)
    options = dict(overwrite=True, resume=True, checkpoint_dir=tmp_path / "state")
    approved = "صوّت كبار السن."
    monkeypatch.setattr(nyx, "translate_units", lambda *args, **kwargs: {"1": approved})
    nyx.translate_subtitle_file(source, "en", "ar", "free", cfg, **options)
    monkeypatch.setattr(nyx, "translate_units", lambda *args, **kwargs: pytest.fail("provider must not run"))
    output = nyx.translate_subtitle_file(source, "en", "ar", "free", cfg, **options)
    assert approved in output.read_text(encoding="utf-8")


def test_single_unit_break_failure_translates_whole_cue(monkeypatch):
    nyx = load_module()
    unit = nyx.TranslationUnit("316", "Dverg<ASS_BREAK_1>is popular", "")

    def fake_translate(chunk, *args, **kwargs):
        current = chunk[0]
        if "<ASS_BREAK_1>" in current.text:
            raise ValueError("lost placeholder(s) for id 316: <ASS_BREAK_1>")
        assert current.text == "Dverg is popular"
        return {current.id: "دفرج مشهور"}

    monkeypatch.setattr(nyx, "translate_chunk", fake_translate)
    assert nyx._translate_chunk_adaptive([unit], "en", "ar", "openrouter", nyx.default_config()) == {"316": "دفرج<ASS_BREAK_1>مشهور"}


def test_translate_units_calls_checkpoint_after_each_chunk(monkeypatch):
    nyx = load_module()
    units = [nyx.TranslationUnit(str(i), "x" * 20, "") for i in range(1, 4)]
    monkeypatch.setattr(nyx, "_translate_chunk_adaptive", lambda chunk, *args, **kwargs: {u.id: "مرحبا" for u in chunk})
    snapshots = []
    nyx.translate_units(units, "en", "ar", "free", nyx.default_config(), max_chars=30, checkpoint_callback=lambda state: snapshots.append(dict(state)))
    assert [len(snapshot) for snapshot in snapshots] == [1, 2, 3]


def test_batch_reports_escape_html_render_rtl_and_include_trace(tmp_path):
    nyx = load_module()
    source = tmp_path / "episode.en.srt"
    output = tmp_path / "episode.ar.srt"
    source.write_text("source", encoding="utf-8")
    output.write_text("1\n00:00:00,000 --> 00:00:01,000\nمرحبا", encoding="utf-8")
    review = output.with_suffix(".review.csv")
    review.write_text("id,start,end,original,translated,severity,warnings,provider\n1,,,<script>,مرحبا,ok,,free\n", encoding="utf-8")
    manifest = nyx.BatchManifest(tmp_path / "state")
    run_id = manifest.start_run({})
    manifest.seed_jobs(run_id, [source])
    job_id = manifest.claim(run_id, source)
    manifest.add_artifact(job_id, "review", review)
    manifest.add_event(job_id, "info", "pipeline-trace", {
        "selection": {"explanation": "picked full dialogue"},
        "routing": {"provider": "openrouter", "model": "model-x"},
        "scheduler": {
            "requested_parallel": 3, "effective_parallel": 3, "context_mode": "none",
            "request_interval": 0.2, "chunk_count": 4,
            "adaptive_concurrency": {
                "initial_limit": 3, "minimum_limit": 1, "final_limit": 2,
                "rate_limit_events": 2, "reductions": 2, "recoveries": 1,
                "global_cooldown_seconds": 6.0,
            },
        },
        "estimate": {"estimated_input_tokens": 100, "estimated_output_tokens": 75, "estimated_cost": 0.001},
        "estimate_vs_actual": {"estimated_cost": 0.001, "actual_cost": 0.0011},
        "usage": {"request_count": 4, "retry_count": 1, "prompt_tokens": 110, "completion_tokens": 70, "total_tokens": 180, "cost": 0.0011},
    })
    manifest.update_job(job_id, "completed", output=output)
    manifest.finish_run(run_id)
    paths = nyx.write_batch_reports(manifest, run_id)
    page = paths["html"].read_text(encoding="utf-8")
    report = json.loads(paths["json"].read_text(encoding="utf-8"))
    assert page.count("<script>") == 1 and "&lt;script&gt;" in page
    assert "direction:rtl" in page and "picked full dialogue" in page
    assert "estimate_vs_actual" in page and "retry_count" in page
    assert report["jobs"][0]["status"] == "completed"
    csv_text = paths["csv"].read_text(encoding="utf-8")
    assert "requested_parallel" in csv_text and "openrouter,model-x,4,1" in csv_text
    assert "adaptive_minimum_limit" in csv_text and ",3,1,2,2,2,1,6.0" in csv_text
    manifest.close()


def test_provider_usage_accumulates_requests_tokens_cost_and_time():
    nyx = load_module()
    usage = nyx.ProviderUsage()
    usage.record("openrouter", "model-a", 1.25, {"usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120, "cost": 0.001}})
    usage.record("openrouter", "model-a", 0.75, {"usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60, "cost": 0.0005}})
    assert usage.as_dict() == {
        "provider": "openrouter", "model": "model-a", "request_count": 2,
        "missing_usage_requests": 0, "network_attempt_count": 2, "provider_request_counts": {"openrouter": 2},
        "elapsed_seconds": 2.0,
        "prompt_tokens": 150, "completion_tokens": 30, "total_tokens": 180, "cached_tokens": None, "cost": 0.0015,
        "retry_count": 0, "retry_scope": "transport-only",
        "retry_categories": [], "retry_delays": [],
        "validation_split_count": 0, "protected_segment_fallback_count": 0,
        "semantic_review_cue_count": 0, "semantic_strict_retry_cue_count": 0,
        "style_alignment_span_count": 0,
        "output_guard_retry_cue_count": 0,
        "same_size_retry_count": 0,
        "unresolved_cue_ids": [],
    }


def test_provider_usage_keeps_unavailable_token_fields_as_none():
    nyx = load_module()
    usage = nyx.ProviderUsage()
    usage.record("free:google", None, 0.1)
    assert usage.request_count == 1 and usage.total_tokens is None and usage.cost is None


def test_openrouter_request_controls_are_isolated_in_payload(monkeypatch):
    nyx = load_module()
    cfg = nyx.default_config()
    cfg["providers"]["openrouter"].update({
        "api_key": "fake", "model": "model-x", "sort": "price",
        "provider_order": ["A", "B"], "allow_fallbacks": False, "reasoning_effort": "low",
    })
    captured = {}
    def fake_http(url, payload, headers=None, timeout=120, **kwargs):
        captured.update(payload)
        return {"choices": [{"message": {"content": '[{"id":"1","text":"مرحبا"}]'}}], "usage": {"total_tokens": 2}}
    monkeypatch.setattr(nyx, "json_http", fake_http)
    unit = nyx.TranslationUnit("1", "Hello", "")
    nyx.translate_openai_compatible([unit], "en", "ar", "openrouter", cfg)
    assert captured["model"] == "model-x"
    assert captured["provider"] == {"sort": "price", "order": ["A", "B"], "allow_fallbacks": False}
    assert captured["reasoning"] == {"effort": "low"}


def test_cost_estimate_is_deterministic_and_optional():
    nyx = load_module()
    units = [nyx.TranslationUnit("1", "x" * 400, "")]
    estimate = nyx.estimate_translation(units, 1.0, 2.0, context_overhead_tokens=100)
    assert estimate["estimated_input_tokens"] == 200
    assert estimate["estimated_output_tokens"] == 150
    assert estimate["estimated_cost"] == pytest.approx(0.0005)


def test_estimate_actual_comparison_reports_token_and_cost_deltas():
    nyx = load_module()
    comparison = nyx.estimate_actual_comparison(
        {"estimated_input_tokens": 600, "estimated_output_tokens": 450, "estimated_cost": 0.00036},
        {"prompt_tokens": 650, "completion_tokens": 500, "cost": 0.0004},
    )
    assert comparison == {
        "estimated_input_tokens": 600, "actual_input_tokens": 650, "input_token_delta": 50,
        "estimated_output_tokens": 450, "actual_output_tokens": 500, "output_token_delta": 50,
        "estimated_cost": 0.00036, "actual_cost": 0.0004,
    }


def test_json_http_retries_rate_limit_and_respects_retry_after(monkeypatch):
    nyx = load_module()
    calls = {"n": 0}
    waits = []
    retries = []
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self): return b'{"ok": true}'
    def fake_open(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise nyx.urllib.error.HTTPError("u", 429, "rate", {"Retry-After": "3"}, None)
        return Response()
    monkeypatch.setattr("nyx_ai_translator.providers.http.open_provider_request", fake_open)
    assert nyx.json_http("https://x", {}, sleeper=waits.append, on_retry=lambda error, delay: retries.append((error.category, delay))) == {"ok": True}
    assert waits == [3.0]
    assert retries == [("rate-limit", 3.0)]


def test_json_http_rate_limit_updates_shared_adaptive_controller(monkeypatch):
    nyx = load_module()
    calls = {"n": 0}
    retries = []
    controller = nyx.AdaptiveConcurrencyController(4)

    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self): return b'{"ok": true}'

    def fake_open(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise nyx.urllib.error.HTTPError("u", 429, "rate", {"Retry-After": "0.02"}, None)
        return Response()

    monkeypatch.setattr("nyx_ai_translator.providers.http.open_provider_request", fake_open)
    result = nyx.json_http(
        "https://x", {}, concurrency_controller=controller,
        on_retry=lambda error, delay: retries.append((error.category, delay)),
    )

    assert result == {"ok": True}
    assert retries == [("rate-limit", 0.02)]
    assert controller.as_dict() == {
        "enabled": True,
        "initial_limit": 4,
        "minimum_limit": 2,
        "final_limit": 2,
        "active_requests": 0,
        "rate_limit_events": 1,
        "reductions": 1,
        "recoveries": 0,
        "success_streak": 1,
        "global_cooldown_seconds": 0.02,
    }


def test_concurrent_rate_limit_wave_reduces_real_http_attempt_concurrency(monkeypatch):
    nyx = load_module()
    controller = nyx.AdaptiveConcurrencyController(4, success_threshold=4)
    first_wave = threading.Barrier(4)
    local = threading.local()
    lock = threading.Lock()
    successful_active = 0
    max_successful_active = 0

    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self): return b'{"ok": true}'

    def fake_open(*args, **kwargs):
        nonlocal successful_active, max_successful_active
        local.attempt = getattr(local, "attempt", 0) + 1
        if local.attempt == 1:
            first_wave.wait(timeout=1.0)
            raise nyx.urllib.error.HTTPError("u", 429, "rate", {"Retry-After": "0.05"}, None)
        with lock:
            successful_active += 1
            max_successful_active = max(max_successful_active, successful_active)
        time.sleep(0.03)
        with lock:
            successful_active -= 1
        return Response()

    monkeypatch.setattr("nyx_ai_translator.providers.http.open_provider_request", fake_open)
    with nyx.ThreadPoolExecutor(max_workers=4) as executor:
        futures = [
            executor.submit(
                nyx.json_http, "https://x", {}, max_retries=1,
                concurrency_controller=controller,
            )
            for _ in range(4)
        ]
        assert [future.result(timeout=2.0) for future in futures] == [{"ok": True}] * 4

    trace = controller.as_dict()
    assert trace["rate_limit_events"] == 4
    assert trace["reductions"] == 1
    assert trace["minimum_limit"] == 2
    assert trace["recoveries"] == 1
    assert trace["final_limit"] == 3
    assert max_successful_active == 2


def test_json_http_does_not_retry_authentication(monkeypatch):
    nyx = load_module()
    waits = []
    monkeypatch.setattr("nyx_ai_translator.providers.http.open_provider_request", lambda *a, **k: (_ for _ in ()).throw(nyx.urllib.error.HTTPError("u", 401, "bad", {}, None)))
    with pytest.raises(nyx.ProviderError) as exc:
        nyx.json_http("https://x", {}, sleeper=waits.append)
    assert exc.value.category == "authentication" and waits == []


def test_track_selection_prefers_full_english_text_over_forced_and_signs():
    nyx = load_module()
    tracks = [
        nyx.SubtitleTrack(2, 0, 2, "ass", "eng", "Signs & Songs"),
        nyx.SubtitleTrack(3, 1, 3, "subrip", "eng", "Full Dialogue"),
        nyx.SubtitleTrack(4, 2, 4, "ass", "eng", "Forced", forced=True),
    ]
    selected = nyx.select_subtitle_track(tracks, ["eng"], "dialogue")
    assert selected.selected.subtitle_ordinal == 1
    assert selected.confidence == "high"
    assert any("full/dialogue" in reason for reason in selected.ranked[0].reasons)


def test_track_selection_matches_non_english_iso_and_locale_aliases():
    nyx = load_module()
    tracks = [
        nyx.SubtitleTrack(2, 0, 2, "subrip", "eng", "English"),
        nyx.SubtitleTrack(3, 1, 3, "subrip", "fre", "French"),
    ]

    assert nyx.select_subtitle_track(tracks, ["fr-FR"]).selected.subtitle_ordinal == 1
    assert nyx.normalize_language_preferences(["zh-CN", "chi", "Persian"]) == {"zho", "fas"}


def test_content_scoring_breaks_ambiguous_metadata_tie(tmp_path):
    nyx = load_module()
    signs = tmp_path / "signs.srt"
    dialogue = tmp_path / "dialogue.srt"
    signs.write_text("\n\n".join(f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},900\nSign {i}" for i in range(1, 11)), encoding="utf-8")
    dialogue.write_text("\n\n".join(f"{i}\n00:{i // 60:02d}:{i % 60:02d},000 --> 00:{i // 60:02d}:{i % 60:02d},900\nDialogue {i}" for i in range(1, 201)), encoding="utf-8")
    tracks = [nyx.SubtitleTrack(2, 0, 2, "subrip", "eng"), nyx.SubtitleTrack(3, 1, 3, "subrip", "eng")]
    selected = nyx.select_subtitle_track(tracks, ["eng"], samples={0: signs, 1: dialogue})
    assert selected.selected.subtitle_ordinal == 1
    assert any("dialogue-scale" in reason for reason in selected.ranked[0].reasons)


def test_find_executable_prefers_non_imagemagick_path(monkeypatch):
    nyx = load_module()
    monkeypatch.setattr(nyx.shutil, "which", lambda _name: r"C:\Program Files\ImageMagick-7.1.1-Q16-HDRI\ffmpeg.EXE")

    class Result:
        returncode = 0
        stdout = "C:\\Program Files\\ImageMagick-7.1.1-Q16-HDRI\\ffmpeg.EXE\nC:\\Tools\\scoop\\shims\\ffmpeg.EXE\n"

    monkeypatch.setattr(nyx.subprocess, "run", lambda *args, **kwargs: Result())

    assert nyx.find_executable("ffmpeg") == r"C:\Tools\scoop\shims\ffmpeg.EXE"


def test_find_executable_detects_standard_windows_mkvtoolnix_install(tmp_path, monkeypatch):
    nyx = load_module()
    installed = tmp_path / "MKVToolNix" / "mkvmerge.exe"
    installed.parent.mkdir()
    installed.write_bytes(b"exe")
    monkeypatch.setattr(nyx.platform, "system", lambda: "Windows")
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setattr(nyx.shutil, "which", lambda _name: None)

    class Result:
        returncode = 1
        stdout = ""

    monkeypatch.setattr(nyx.subprocess, "run", lambda *args, **kwargs: Result())
    assert nyx.find_executable("mkvmerge") == str(installed)


def test_interactive_external_provider_error_does_not_crash(tmp_path, monkeypatch, capsys):
    nyx = load_module()
    sub = tmp_path / "demo.en.srt"
    sub.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    answers = iter(["2", str(sub), "en", "ar", "1", "1", "7"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    monkeypatch.setattr(nyx, "translate_subtitle_file", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("free provider exploded")))

    nyx.interactive(nyx.default_config())

    output = capsys.readouterr().out
    assert "External subtitle translation failed" in output
    assert "free provider exploded" in output


def test_translation_prompt_is_language_neutral_and_preserves_placeholders():
    nyx = load_module()
    messages = nyx.translation_prompt(
        [nyx.TranslationUnit(id="1", text="Air <ASS_BREAK_1> Slash", original_text="")],
        "en",
        "es",
    )
    system, user = messages

    assert "professional audiovisual subtitle translator" in system["content"]
    assert "from English (en) to Spanish (es)" in system["content"]
    assert "natural, fluent, idiomatic language" in system["content"]
    assert "<ASS_BREAK_1>" in system["content"]
    assert "exactly one result for every supplied ID" in system["content"]
    assert "Target language: Spanish (es)" in user["content"]
    assert "Air <ASS_BREAK_1> Slash" in user["content"]
    assert "Arabic" not in system["content"]
    assert "Demon Lord" not in system["content"]


def test_translation_prompt_instructs_language_detection_when_source_is_auto():
    nyx = load_module()
    messages = nyx.translation_prompt(
        [nyx.TranslationUnit(id="1", text="Bonjour", original_text="Bonjour")],
        "auto",
        "de",
    )
    system, user = messages

    assert "Automatically detect the source language of each subtitle cue" in system["content"]
    assert "dialogue in more than one language" in system["content"]
    assert "into German (de)" in system["content"]
    assert "Source language: automatically detect" in user["content"]


def test_parse_json_mapping_repairs_invalid_backslash_escapes_from_llm():
    nyx = load_module()
    raw = r'''[
      {"id": "1", "text": "تعال هنا\Nالشهر القادم"},
      {"id": "2", "text": "ابق\hقريبًا"}
    ]'''

    parsed = nyx.parse_json_mapping(raw)

    assert parsed == {"1": r"تعال هنا\Nالشهر القادم", "2": r"ابق\hقريبًا"}


def test_free_provider_does_not_silently_assume_english_for_mymemory_auto_fallback(monkeypatch):
    nyx = load_module()

    class BadGoogle:
        def __init__(self, source, target):
            self.source = source
            self.target = target
        def translate(self, text):
            raise RuntimeError("google down")

    class GoodMemory:
        seen_source = None
        def __init__(self, source, target):
            GoodMemory.seen_source = source
            self.target = target
        def translate(self, text):
            return "مرحبا"

    monkeypatch.setattr(nyx.free_providers, "GoogleFreeTranslator", BadGoogle)
    monkeypatch.setattr(nyx.free_providers, "MyMemoryFreeTranslator", GoodMemory)

    unit = nyx.TranslationUnit(id="1", text="Hello", original_text="Hello")
    with pytest.raises(RuntimeError, match="will not silently assume English"):
        nyx.translate_free([unit], "auto", "ar")
    assert GoodMemory.seen_source is None


def test_free_provider_reuses_clients_across_lines(monkeypatch):
    nyx = load_module()
    counts = {"google": 0, "memory": 0}

    class Google:
        def __init__(self, source, target): counts["google"] += 1
        def translate(self, text): return "translated " + text

    class Memory:
        def __init__(self, source, target): counts["memory"] += 1
        def translate(self, text): return "fallback " + text

    monkeypatch.setattr(nyx.free_providers, "GoogleFreeTranslator", Google)
    monkeypatch.setattr(nyx.free_providers, "MyMemoryFreeTranslator", Memory)
    units = [nyx.TranslationUnit(id=str(i), text=f"line {i}", original_text=f"line {i}") for i in range(3)]
    assert len(nyx.translate_free(units, "en", "ar")) == 3
    assert counts == {"google": 1, "memory": 0}


def test_free_provider_uses_mymemory_when_google_leaves_translatable_english(monkeypatch):
    nyx = load_module()
    counts = {"memory": 0}

    class Google:
        def __init__(self, source, target): pass
        def translate(self, text): return "سيأتي Dverg the Sword Lord هنا"

    class Memory:
        def __init__(self, source, target): counts["memory"] += 1
        @staticmethod
        def get_supported_languages(as_dict=False):
            return {"english": "en-GB", "arabic": "ar-SA"} if as_dict else ["english", "arabic"]
        def translate(self, text): return "سيأتي دفرج سيد السيف هنا"

    monkeypatch.setattr(nyx.free_providers, "GoogleFreeTranslator", Google)
    monkeypatch.setattr(nyx.free_providers, "MyMemoryFreeTranslator", Memory)
    unit = nyx.TranslationUnit(id="1", text="Dverg the Sword Lord is coming here", original_text="")

    assert nyx.translate_free([unit], "en", "ar")["1"] == "سيأتي دفرج سيد السيف هنا"
    assert counts["memory"] == 1


def test_free_fallback_translates_ass_break_segments_without_moving_break():
    nyx = load_module()
    class Translator:
        def translate(self, text):
            return {
                "Name comes here<ASS_BREAK_1>Next month": "يأتي الاسم<ASS_BREAK_1> هنا الشهر المقبل",
                "Next month": "الشهر المقبل",
            }.get(text, {"Name comes here": "يأتي الاسم هنا"}.get(text, text))
    assert nyx.translate_preserving_ass_breaks(Translator(), "Name comes here<ASS_BREAK_1>Next month") == "يأتي الاسم هنا<ASS_BREAK_1>الشهر المقبل"


def test_mymemory_resolves_generic_language_codes():
    nyx = load_module()
    class Memory:
        @staticmethod
        def get_supported_languages(as_dict=False):
            return {"english": "en-GB", "arabic": "ar-SA"} if as_dict else ["english", "arabic"]
    assert nyx.deep_translator_language(Memory, "en") == "en-GB"
    assert nyx.deep_translator_language(Memory, "ar") == "ar-SA"


def test_mymemory_resolves_codes_without_external_library(monkeypatch):
    nyx = load_module()
    class Memory:
        def get_supported_languages(self, as_dict=False):
            raise AssertionError("instance should not be needed for constant fallback")
    Memory.__name__ = "MyMemoryTranslator"
    assert nyx.deep_translator_language(Memory, "en") == "en-GB"
    assert nyx.deep_translator_language(Memory, "ar") == "ar-SA"


def test_translate_subtitle_file_reports_progress_before_provider_work(tmp_path, monkeypatch):
    nyx = load_module()
    sub = tmp_path / "demo.en.srt"
    sub.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    messages = []

    def fake_translate_units(units, source_language, target_language, provider, cfg, retry_smaller=True, progress=None, checkpoint_callback=None, usage=None, **kwargs):
        messages.append("provider-called")
        return {units[0].id: "مرحبا"}

    monkeypatch.setattr(nyx, "translate_units", fake_translate_units)

    nyx.translate_subtitle_file(sub, "en", "ar", "free", nyx.default_config(), overwrite=True, progress=messages.append)

    assert messages[0].startswith("Reading subtitle file")
    assert messages[1].startswith("Parsed 1 subtitle text unit")
    assert messages[2].startswith("Input encoding: utf-8")
    assert "Translating 1 subtitle text unit(s) with provider 'free'" in messages[3]
    assert messages[-2].startswith("Saved translated subtitle")
    assert messages[-1].startswith("usage:")


def test_free_provider_reports_per_line_progress(monkeypatch):
    nyx = load_module()
    seen = []

    class GoodGoogle:
        def __init__(self, source, target):
            pass
        def translate(self, text):
            return "مرحبا"

    class GoodMemory:
        def __init__(self, source, target):
            pass
        def translate(self, text):
            return "ذاكرة"

    monkeypatch.setattr(nyx.free_providers, "GoogleFreeTranslator", GoodGoogle)
    monkeypatch.setattr(nyx.free_providers, "MyMemoryFreeTranslator", GoodMemory)

    units = [nyx.TranslationUnit(id="1", text="Hello", original_text="Hello"), nyx.TranslationUnit(id="2", text="World", original_text="World")]
    result = nyx.translate_free(units, "en", "ar", progress=seen.append)

    assert result == {"1": "مرحبا", "2": "مرحبا"}
    assert seen == ["free provider: translated line 1/2", "free provider: translated line 2/2"]


def test_embedded_dependencies_report_ffprobe_and_ffmpeg_as_required(monkeypatch, capsys):
    nyx = load_module()
    monkeypatch.setattr(nyx.platform, "system", lambda: "Windows")
    monkeypatch.setattr(nyx, "find_executable", lambda _name: None)

    nyx.print_requirement_report()

    output = capsys.readouterr().out
    assert "ffprobe: missing REQUIRED for embedded mode" in output
    assert "ffmpeg: missing REQUIRED for embedded mode" in output
    assert "embedded subtitle: unavailable" in output
    assert "winget install --id Gyan.FFmpeg -e" in output


def test_install_system_dependencies_installs_ffmpeg_with_winget(monkeypatch):
    nyx = load_module()
    calls = []

    class Result:
        returncode = 0
        stdout = "installed"
        stderr = ""

    monkeypatch.setattr(nyx.platform, "system", lambda: "Windows")
    monkeypatch.setattr(nyx, "find_executable", lambda name: "C:/Windows/System32/winget.exe" if name == "winget" else None)
    monkeypatch.setattr(nyx, "run_command", lambda args, timeout=120: calls.append(args) or Result())

    nyx.install_system_dependencies(assume_yes=True, include_optional=False)

    assert ["C:/Windows/System32/winget.exe", "install", "--id", "Gyan.FFmpeg", "-e"] in calls


def test_ensure_embedded_dependencies_raises_actionable_install_message(monkeypatch):
    nyx = load_module()
    monkeypatch.setattr(nyx.platform, "system", lambda: "Windows")
    monkeypatch.setattr(nyx, "find_executable", lambda _name: None)

    try:
        nyx.ensure_embedded_dependencies(offer_install=False)
    except RuntimeError as exc:
        msg = str(exc)
    else:
        raise AssertionError("expected RuntimeError")

    assert "ffprobe" in msg
    assert "ffmpeg" in msg
    assert "winget install --id Gyan.FFmpeg -e" in msg
