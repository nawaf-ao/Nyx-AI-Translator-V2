from __future__ import annotations

from hashlib import sha256

from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.ocr.cache import cache_identity, cache_paths, load_ocr_cache, ocr_cache_key, save_ocr_cache
from nyx_ai_translator.ocr.models import OcrCue, OcrRequest, OcrResult


def test_cache_key_changes_for_source_track_model_runtime_language_and_settings():
    track = SubtitleTrack(2, 0, 4, "hdmv_pgs_subtitle", "eng")
    base = cache_identity(source_sha256="a", track=track, runtime_version="5.5", model_sha256="b", language="eng", confidence_threshold=70)
    key = ocr_cache_key(base)
    for field, value in [("source_sha256", "x"), ("runtime_version", "5.6"), ("model_sha256", "y"), ("language", "fra"), ("confidence_threshold", 80.0)]:
        changed = dict(base)
        changed[field] = value
        assert ocr_cache_key(changed) != key


def test_cache_round_trip_preserves_cues_and_copies_srt(tmp_path):
    source = tmp_path / "source.sup"
    source.write_bytes(b"PG")
    original_srt = tmp_path / "original.srt"
    original_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    request = OcrRequest(source, "eng")
    result = OcrResult(request, [OcrCue(1, 1000, 2000, "Hello", 95)], "tesseract", "5.5", "eng.traineddata", sha256(b"PG").hexdigest())
    metadata, cached_srt = cache_paths(tmp_path, "f" * 64)
    save_ocr_cache(result, original_srt, metadata, cached_srt)
    output = tmp_path / "copy.srt"
    loaded = load_ocr_cache(request, metadata, cached_srt, output)
    assert loaded and loaded.cache_hit is True
    assert loaded.cues[0].text == "Hello"
    assert output.read_text(encoding="utf-8") == original_srt.read_text(encoding="utf-8")


def test_interrupted_pair_never_overwrites_a_corrected_srt(tmp_path):
    import pytest
    from phase31_support import FIXTURES

    text = FIXTURES / "ten.srt"
    meta, cached = cache_paths(tmp_path, "b" * 64)
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"manual repair")
    result = OcrResult(OcrRequest(text, "eng"), [], "synthetic")
    with pytest.raises(FileExistsError):
        save_ocr_cache(result, text, meta, cached)
    assert not meta.exists() and cached.read_bytes() == b"manual repair"
