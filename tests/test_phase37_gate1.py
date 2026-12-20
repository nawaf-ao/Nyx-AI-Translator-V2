"""Synthetic SUP and cache cases. No engine, media, or provider access."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from nyx_ai_translator.media.extract import validate_extracted_subtitle
from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.ocr import cache, evidence, pgs, pipeline, render, tesseract
from nyx_ai_translator.ocr.models import OcrCue, OcrRequest, OcrResult
from nyx_ai_translator.ocr.reconstruct import serialize_ocr_srt
from test_phase5_pgs_parser import composition_object, end, ods, pcs, pds, wds


REF = composition_object(60000, 42, 0, 0)
PIXEL = b"\0\0\x05\0\x01\0\x01\x01"
START = (pcs(100, 0, 128, [REF]) + wds(100, [(42, 0, 0, 1, 1)])
         + pds(100, 0, 0, [(1, 235, 128, 128, 255)]) + ods(100, 60000, 0, 192, PIXEL) + end(100))
CLEAR = pcs(300, 2, 0, []) + end(300)
SUP = START + CLEAR
HUGE = START[:13] + b"\xff" * 4 + SUP[17:]
TRACK = SubtitleTrack(2, 0, None, "hdmv_pgs_subtitle", "eng")


def test_canvas_limit_in_parser_extraction_and_review(tmp_path):
    path = tmp_path / "huge.sup"
    path.write_bytes(HUGE)
    for source in (path, BytesIO(HUGE), HUGE):
        with pytest.raises(pgs.PgsFormatError, match="limit"):
            pgs.parse_pgs(source)
    with pytest.raises(RuntimeError, match="limit") as error:
        validate_extracted_subtitle(path, TRACK)
    assert "could not be parsed" not in str(error.value)
    result = OcrResult(OcrRequest(path, "eng"), [OcrCue(1, 100, 300)], "tesseract",
                       source_sha256=sha256(HUGE).hexdigest())
    with pytest.raises(ValueError, match="limit"):
        evidence.cue_evidence(result, 1)


@pytest.mark.parametrize("kind", ["canvas", "crop", "object", "scale"])
def test_no_large_allocations_or_decode_before_validation(monkeypatch, kind):
    display = pgs.parse_pgs(SUP).display_sets[0]
    comp = display.composition
    rendered = render.render_display_set(display)
    monkeypatch.setattr(Image, "new", lambda *a, **k: pytest.fail("allocated canvas"))
    monkeypatch.setattr(Image.Image, "convert", lambda *a, **k: pytest.fail("converted image"))
    monkeypatch.setattr(render, "bytearray", lambda: pytest.fail("expanded RLE"), raising=False)
    with pytest.raises(pgs.PgsFormatError, match="limit|crop"):
        if kind == "object":
            render.decode_rle_indices(pgs.PgsObjectDefinition(1, 0, 65535, 65535, b"\0\0"))
        elif kind == "scale":
            render.preprocessing_variants(rendered, scale=65535)
        else:
            if kind == "crop":
                comp = replace(comp, objects=(replace(comp.objects[0], crop=pgs.PgsCrop(1, 0, 1, 1)),))
            else:
                comp = replace(comp, width=65535, height=65535)
            render.render_display_set(replace(display, composition=comp))


@pytest.mark.parametrize("segments", [
    pcs(200, 1, 0, [REF] * 3),
    pcs(200, 1, 0, []) + wds(200, [(1, 0, 0, 1, 1), (2, 0, 0, 1, 1)]),
    pcs(200, 1, 0, []) + b"".join(pds(200, i, 0, []) for i in range(1, 9)),
    pcs(200, 1, 0, []) + b"".join(ods(200, i, 0, 192, PIXEL) for i in range(64)),
    pcs(200, 1, 0, []) + b"".join(ods(200, 9, i, 128, PIXEL[:-1]) for i in range(65)),
    pcs(200, 1, 0, []) + ods(200, 7, 0, 128, PIXEL[:3] + b"\xff" * 4),
], ids=["references", "windows", "palettes", "objects", "fragments", "dimensions"])
def test_epoch_limits(segments):
    with pytest.raises(pgs.PgsFormatError, match="limit"):
        pgs.parse_pgs(START + segments + end(200))


@pytest.mark.parametrize(("limit", "count"), [
    ("MAX_SUP_BYTES", len(SUP)), ("MAX_SEGMENTS", 7), ("MAX_DISPLAY_SETS", 2),
])
def test_stream_retention_limits(monkeypatch, limit, count):
    monkeypatch.setattr(pgs, limit, count, raising=False)
    assert len(pgs.parse_pgs(BytesIO(SUP)).presentations) == 1
    with pytest.raises(pgs.PgsFormatError, match="limit"):
        pgs.parse_pgs(BytesIO(SUP + CLEAR))


def test_uhd_sparse_ids_fragments_and_epoch_reset():
    uhd = b"\x0f\x00\x08\x70"
    head = pcs(0, 0, 128, [REF, REF])
    epoch = (head[:13] + uhd + head[17:] + wds(0, [(42, 0, 0, 1, 1), (255, 0, 0, 1, 1)])
             + b"".join(pds(0, i, 0, []) for i in range(8))
             + b"".join(ods(0, i, 0, 192, PIXEL) for i in range(63))
             + ods(0, 60000, 0, 128, PIXEL[:-1]) + ods(0, 60000, 0, 64, PIXEL[-1:]) + end(0))
    parsed = pgs.parse_pgs(START + epoch + CLEAR)
    assert len(parsed.display_sets[1].objects) == 64
    assert parsed.display_sets[1].objects[60000].rle_data == b"\x01"


@pytest.fixture
def native(tmp_path, monkeypatch):
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    path = tmp_path / "in.sup"
    path.write_bytes(SUP)
    model = SimpleNamespace(path=tmp_path / "model", sha256="model", spec=SimpleNamespace(name="eng"))
    monkeypatch.setattr(pipeline, "ensure_tesseract_runtime", lambda *a, **kw: SimpleNamespace(version="5"))
    monkeypatch.setattr(pipeline, "resolve_language_model", lambda *a, **kw: model)

    def recognize(frame, *a, **kw):
        return SimpleNamespace(index=frame.index, start_ms=frame.start_ms, end_ms=frame.end_ms,
                               position=frame.position, forced=False, variant="original", warnings=[],
                               text="مرحبا 12!", confidence=91)

    calls = Mock(side_effect=recognize)
    monkeypatch.setattr(tesseract, "recognize_rendered_cue", calls)
    config = dict(components_dir=pipeline.default_component_dir(), language="English", allow_download=False)
    return path, calls, lambda name: pipeline.run_native_pgs_ocr(path, tmp_path / name, TRACK, config)


@pytest.mark.parametrize("data", [
    START, START + pcs(100, 1, 0, [REF]) + end(100),
    START + pcs(50, 1, 0, [REF]) + end(50) + CLEAR,
    START + CLEAR[:2] + (9001).to_bytes(4, "big") + CLEAR[6:], CLEAR,
], ids=["untimed-only", "interior", "backwards", "rounded-zero", "no-visible"])
def test_bad_timeline_fails_before_recognition(native, data):
    path, calls, run = native
    path.write_bytes(data)
    with pytest.raises(ValueError, match="presentation [12]|no visible"):
        run("out")
    calls.assert_not_called()


def test_unterminated_tail_preserves_prefix_without_publishing(native):
    from nyx_ai_translator import core
    from phase31_support import estimate_guard

    path, calls, _ = native
    path.write_bytes(START + pcs(200, 1, 0, [REF]) + end(200))
    cfg = core.default_config()
    cfg["ocr"].update(enabled=True, language="English", allow_download=False, install_confirmed=False)
    translate = core.translate_external_image_subtitle
    with estimate_guard(), pytest.raises(ValueError, match="presentation 2 at 200 ms"):
        translate(path, "en", "ar", "openrouter", cfg)
    calls.assert_called_once()
    assert not list(path.parent.glob("*.ocr.en.srt"))
    review, = path.parent.glob("*.review.srt")
    assert "00:00:00,100 --> 00:00:00,200" in review.read_text(encoding="utf-8")


def test_hash_limits_and_no_whole_source_read(native, monkeypatch):
    path, calls, run = native
    monkeypatch.setattr(pgs, "MAX_SUP_BYTES", len(SUP) - 1, raising=False)
    original = type(path).read_bytes
    monkeypatch.setattr(type(path), "read_bytes", lambda p: pytest.fail("whole SUP read") if p == path else original(p))
    with pytest.raises(ValueError, match="limit"):
        run("out")
    calls.assert_not_called()


def test_source_change_between_digest_and_parse(native, monkeypatch):
    path, calls, run = native
    before = path.stat()
    original = pipeline.load_ocr_cache

    def replace_source(*args, **kwargs):
        path.write_bytes(SUP.replace(b"\xeb\x80\x80", b"\xec\x80\x80"))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return original(*args, **kwargs)

    monkeypatch.setattr(pipeline, "load_ocr_cache", replace_source)
    with pytest.raises(ValueError, match="changed"):
        run("out")
    calls.assert_not_called()
    assert not list(path.parent.rglob("*.srt"))


@pytest.mark.parametrize("fault", ["srt", "utf8", "language", "engine", "index", "duplicate", "timing", "legacy",
                                   "count", "type", "warnings", "confidence", "oversize", "half", "valid"])
def test_inconsistent_cache_is_miss_without_output(tmp_path, monkeypatch, fault):
    source = tmp_path / "in.sup"
    source.write_bytes(SUP)
    request = OcrRequest(source, "eng")
    cues = [OcrCue(1, 100, 300, "مرحبا 12!", 90)]
    result = OcrResult(request, cues, "tesseract", "5", "eng", sha256(SUP).hexdigest())
    meta, text = cache.cache_paths(tmp_path, "a" * 64)
    meta.parent.mkdir(parents=True)
    data = dict(result.as_dict(), cache_schema=cache.OCR_CACHE_SCHEMA, cache_key=meta.stem)
    text.write_bytes(serialize_ocr_srt(cues).encode())
    if fault == "srt":
        text.write_bytes(text.read_bytes().replace(b"12!", b"13!"))
    elif fault == "utf8":
        text.write_bytes(b"\xff")
    elif fault == "index":
        data["cues"][0]["index"] = 2
    elif fault == "duplicate":
        data["cues"] *= 2
        data["cue_count"] = 2
        text.write_bytes(text.read_bytes() + b"\n" + text.read_bytes())
    elif fault == "timing":
        data["cues"][0]["end_ms"] = 100
        text.write_bytes(text.read_bytes().replace(b",300", b",100"))
    elif fault == "count":
        data["cue_count"] = 2
    elif fault == "type":
        data["cues"][0]["forced"] = "false"
    elif fault == "warnings":
        data["warnings"] = "not a list"
    elif fault == "confidence":
        data["cues"][0]["confidence"] = True
    elif fault == "oversize":
        monkeypatch.setattr(cache, "MAX_METADATA_BYTES", 8, raising=False)
    elif fault == "half":
        text.unlink()
    elif fault == "legacy":
        del data["cache_key"]
    elif fault != "valid":
        data[fault] = "different"
    meta.write_text(json.dumps(data), encoding="utf-8")
    output = tmp_path / "copy.srt"
    restored = cache.load_ocr_cache(request, meta, text, output)
    if fault == "valid":
        assert restored and restored.cues == cues and output.read_bytes() == text.read_bytes()
        return
    assert restored is None
    assert not output.exists()


def test_wrong_identity_runs_recognition_without_replacing_cache(native):
    _, calls, run = native
    meta = run("out").artifacts["cache_metadata"]
    original = json.loads(meta.read_bytes())
    for field in ("source_sha256", "engine_version", "language_model", "cache_key"):
        before = json.dumps({**original, field: "wrong"}).encode()
        meta.write_bytes(before)
        assert not run(field).cache_hit
        assert meta.read_bytes() == before
    assert calls.call_count == 5


def test_restore_creates_parent_and_propagates_write_error(native):
    path, calls, run = native
    first = run("out")
    hit = run("session/copy")
    assert hit.cache_hit and hit.artifacts["source_srt"].read_bytes() == first.artifacts["source_srt"].read_bytes()
    blocked = path.parent / "blocked"
    blocked.write_bytes(b"occupied")
    with pytest.raises(OSError):
        run("blocked/copy")
    calls.assert_called_once()
    assert blocked.read_bytes() == b"occupied"
    target = hit.artifacts["source_srt"]
    target.write_bytes(b"manual edit")
    with pytest.raises(FileExistsError):
        run("session/copy")
    calls.assert_called_once()
    assert target.read_bytes() == b"manual edit"
