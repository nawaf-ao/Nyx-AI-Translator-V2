from __future__ import annotations


import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.ocr.models import OcrRequest, OcrResult


def image_track(codec="hdmv_pgs_subtitle"):
    return SubtitleTrack(2, 0, None, codec, "eng", "English PGS")


def test_image_track_still_requires_explicit_ocr(tmp_path, monkeypatch):
    video = tmp_path / "movie.mkv"
    video.write_bytes(b"mkv")
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kwargs: None)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _video: [image_track()])
    with pytest.raises(RuntimeError, match="--ocr"):
        core.translate_video_file(video, "en", "ar", "free", core.default_config())


def test_enabled_pgs_ocr_feeds_preserved_source_srt_to_translation(tmp_path, monkeypatch):
    video = tmp_path / "movie.mkv"
    video.write_bytes(b"mkv")
    extracted = tmp_path / "track.sup"
    extracted.write_bytes(b"PG fixture")
    source_srt = tmp_path / "movie.ocr.en.srt"
    source_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
    selected = image_track()
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kwargs: None)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _video: [selected])
    monkeypatch.setattr(core, "extract_embedded_subtitle", lambda *args: extracted)

    import nyx_ai_translator.ocr.pipeline as pipeline
    def fake_ocr(_source, base, *args, **kwargs):
        working = base.with_name(source_srt.name)
        core.ownership.write_output(working, source_srt.read_bytes())
        return OcrResult(
            OcrRequest(extracted, "eng", track=selected), [], "tesseract",
            artifacts={"source_srt": working},
        )

    monkeypatch.setattr(pipeline, "run_native_pgs_ocr", fake_ocr)
    captured = {}
    monkeypatch.setattr(core, "translate_subtitle_file", lambda path, source, target, provider, cfg, **kwargs: captured.update(path=path, source=source, base=kwargs["output_base"]) or tmp_path / "movie.ar.srt")
    cfg = core.default_config()
    cfg["ocr"].update({"enabled": True, "language": "English"})
    output = core.translate_video_file(video, "auto", "ar", "free", cfg)
    assert output.name == "movie.ar.srt"
    working = captured.pop("path")
    assert working.name == source_srt.name and not working.exists()
    assert captured == {"source": "en", "base": video}


def test_auto_ocr_language_uses_non_english_embedded_metadata(tmp_path, monkeypatch):
    video = tmp_path / "french.mkv"
    video.write_bytes(b"mkv")
    extracted = tmp_path / "track.sup"
    extracted.write_bytes(b"PG fixture")
    source_srt = tmp_path / "french.ocr.fr.srt"
    source_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nBonjour\n", encoding="utf-8")
    selected = SubtitleTrack(2, 0, None, "hdmv_pgs_subtitle", "fra", "French PGS")
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kwargs: None)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _video: [selected])
    monkeypatch.setattr(core, "extract_embedded_subtitle", lambda *args: extracted)

    import nyx_ai_translator.ocr.pipeline as pipeline
    observed = {}

    def fake_ocr(_source, _base, track, settings, **_kwargs):
        working = _base.with_name(source_srt.name)
        core.ownership.write_output(working, source_srt.read_bytes())
        observed.update(track_language=track.language, configured_language=settings["language"])
        return OcrResult(
            OcrRequest(extracted, "fra", track=selected), [], "tesseract",
            artifacts={"source_srt": working},
        )

    monkeypatch.setattr(pipeline, "run_native_pgs_ocr", fake_ocr)
    monkeypatch.setattr(
        core, "translate_subtitle_file",
        lambda path, source, *_args, **_kwargs: observed.update(path=path, source=source) or tmp_path / "french.ar.srt",
    )
    cfg = core.default_config()
    cfg["ocr"].update({"enabled": True, "language": "auto"})
    core.translate_video_file(video, "auto", "ar", "free", cfg)
    working = observed.pop("path")
    assert working.name == source_srt.name and not working.exists()
    assert observed == {
        "track_language": "fra", "configured_language": "auto",
        "source": "fr",
    }


def test_dvd_vobsub_remains_deferred_even_when_ocr_enabled(tmp_path, monkeypatch):
    video = tmp_path / "movie.mkv"
    video.write_bytes(b"mkv")
    selected = image_track("dvd_subtitle")
    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kwargs: None)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _video: [selected])
    monkeypatch.setattr(core, "extract_embedded_subtitle", lambda *args: pytest.fail("unexpected extraction"))
    cfg = core.default_config()
    cfg["ocr"]["enabled"] = True
    with pytest.raises(RuntimeError, match="DVD/VobSub remains deferred"):
        core.translate_video_file(video, "en", "ar", "free", cfg)


def test_embedded_jobs_use_separate_private_temp_directories(tmp_path, monkeypatch):
    video = tmp_path / "movie.mkv"
    video.write_bytes(b"mkv")
    selected = SubtitleTrack(2, 0, None, "subrip", "eng", "English")
    observed = []

    monkeypatch.setattr(core, "ensure_embedded_dependencies", lambda **kwargs: None)
    monkeypatch.setattr(core, "ffprobe_subtitle_tracks", lambda _video: [selected])

    def fake_extract(_video, _track, temp_dir):
        observed.append(temp_dir)
        extracted = temp_dir / "track.srt"
        core.ownership.write_output(extracted, b"1\n00:00:00,000 --> 00:00:01,000\nHello\n")
        return extracted

    monkeypatch.setattr(core, "extract_embedded_subtitle", fake_extract)
    monkeypatch.setattr(
        core,
        "translate_subtitle_file",
        lambda *_args, **_kwargs: tmp_path / "movie.ar.srt",
    )

    core.translate_video_file(video, "en", "ar", "free", core.default_config(), track_choice="0")
    core.translate_video_file(video, "en", "ar", "free", core.default_config(), track_choice="0")

    assert len(observed) == 2
    assert observed[0] != observed[1]
    assert all(not directory.exists() for directory in observed)
