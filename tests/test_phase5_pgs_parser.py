from __future__ import annotations

from io import BytesIO

import pytest

from nyx_ai_translator.ocr.pgs import (
    PgsCompositionState,
    PgsFormatError,
    PgsSegmentType,
    parse_pgs,
)
from nyx_ai_translator.media.extract import validate_extracted_subtitle
from nyx_ai_translator.models import SubtitleTrack


def segment(kind: int, pts_ms: int, payload: bytes = b"") -> bytes:
    ticks = pts_ms * 90
    return b"PG" + ticks.to_bytes(4, "big") * 2 + bytes([kind]) + len(payload).to_bytes(2, "big") + payload


def pcs(
    pts_ms: int,
    number: int,
    state: int,
    objects: list[bytes],
    palette_id: int = 0,
) -> bytes:
    payload = (
        (1920).to_bytes(2, "big") + (1080).to_bytes(2, "big") + b"\x10"
        + number.to_bytes(2, "big") + bytes([state, 0, palette_id, len(objects)])
        + b"".join(objects)
    )
    return segment(PgsSegmentType.PRESENTATION, pts_ms, payload)


def composition_object(
    object_id: int,
    window_id: int,
    x: int,
    y: int,
    *,
    forced: bool = False,
    crop: tuple[int, int, int, int] | None = None,
) -> bytes:
    flags = (0x40 if forced else 0) | (0x80 if crop else 0)
    data = object_id.to_bytes(2, "big") + bytes([window_id, flags]) + x.to_bytes(2, "big") + y.to_bytes(2, "big")
    if crop:
        data += b"".join(value.to_bytes(2, "big") for value in crop)
    return data


def wds(pts_ms: int, windows: list[tuple[int, int, int, int, int]]) -> bytes:
    payload = bytes([len(windows)])
    for window_id, x, y, width, height in windows:
        payload += bytes([window_id]) + b"".join(value.to_bytes(2, "big") for value in (x, y, width, height))
    return segment(PgsSegmentType.WINDOW, pts_ms, payload)


def pds(pts_ms: int, palette_id: int, version: int, entries: list[tuple[int, int, int, int, int]]) -> bytes:
    payload = bytes([palette_id, version]) + b"".join(bytes(entry) for entry in entries)
    return segment(PgsSegmentType.PALETTE, pts_ms, payload)


def ods(pts_ms: int, object_id: int, version: int, sequence: int, data: bytes) -> bytes:
    return segment(PgsSegmentType.OBJECT, pts_ms, object_id.to_bytes(2, "big") + bytes([version, sequence]) + data)


def end(pts_ms: int) -> bytes:
    return segment(PgsSegmentType.END, pts_ms)


def test_parser_resolves_multiple_windows_forced_crop_and_fragmented_object():
    obj = composition_object(7, 2, 100, 800, forced=True, crop=(2, 3, 40, 20))
    rle = b"\x01\x02\x03\x04\x05\x06"
    first = (len(rle) + 4).to_bytes(3, "big") + (40).to_bytes(2, "big") + (20).to_bytes(2, "big") + rle[:2]
    stream = b"".join([
        pcs(1000, 0, PgsCompositionState.EPOCH_START, [obj]),
        wds(1000, [(1, 0, 0, 1920, 1080), (2, 90, 790, 500, 120)]),
        pds(1000, 0, 1, [(0, 16, 128, 128, 0), (1, 235, 128, 128, 255)]),
        ods(1000, 7, 3, 0x80, first),
        ods(1000, 7, 3, 0x40, rle[2:]),
        end(1000),
        pcs(2500, 1, PgsCompositionState.NORMAL, []),
        wds(2500, []),
        end(2500),
    ])
    result = parse_pgs(BytesIO(stream))
    assert len(result.display_sets) == 2
    assert len(result.presentations) == 1
    assert (result.presentations[0].start_ms, result.presentations[0].end_ms) == (1000, 2500)
    display = result.display_sets[0]
    assert set(display.windows) == {1, 2}
    assert display.objects[7].rle_data == rle
    assert display.objects[7].width == 40
    item = display.composition.objects[0]
    assert item.forced is True
    assert item.crop and (item.crop.x, item.crop.width) == (2, 40)


def test_normal_display_set_reuses_palette_window_and_object_state():
    obj = composition_object(1, 0, 100, 900)
    rle = b"\x01\x00\x00"
    first_last = (len(rle) + 4).to_bytes(3, "big") + (1).to_bytes(2, "big") + (1).to_bytes(2, "big") + rle
    stream = b"".join([
        pcs(100, 0, PgsCompositionState.EPOCH_START, [obj]),
        wds(100, [(0, 0, 0, 1920, 1080)]),
        pds(100, 0, 0, [(1, 235, 128, 128, 255)]),
        ods(100, 1, 0, 0xC0, first_last), end(100),
        pcs(200, 1, PgsCompositionState.NORMAL, [obj]), end(200),
        pcs(300, 2, PgsCompositionState.NORMAL, []), end(300),
    ])
    result = parse_pgs(stream)
    assert len(result.presentations) == 2
    assert result.display_sets[1].objects[1].rle_data == rle
    assert result.display_sets[1].palettes[0].entries[1].alpha == 255
    assert not result.warnings


def test_palette_updates_merge_and_acquisition_point_keeps_decoder_state():
    obj = composition_object(1, 0, 100, 900)
    rle = b"\x01\x00\x00"
    first_last = (len(rle) + 4).to_bytes(3, "big") + (1).to_bytes(2, "big") + (1).to_bytes(2, "big") + rle
    stream = b"".join([
        pcs(100, 0, PgsCompositionState.EPOCH_START, [obj]),
        wds(100, [(0, 0, 0, 1920, 1080)]),
        pds(100, 0, 1, [(1, 235, 128, 128, 255)]),
        ods(100, 1, 0, 0xC0, first_last), end(100),
        pcs(200, 1, PgsCompositionState.ACQUISITION_POINT, [obj]),
        pds(200, 0, 2, [(2, 16, 128, 128, 128)]), end(200),
        pcs(300, 2, PgsCompositionState.NORMAL, []), end(300),
    ])
    result = parse_pgs(stream)
    updated = result.display_sets[1]
    assert set(updated.palettes[0].entries) == {1, 2}
    assert updated.palettes[0].version == 2
    assert updated.objects[1].rle_data == rle
    assert updated.windows[0].width == 1920


def test_epoch_start_resets_old_state_and_reports_unresolved_references():
    obj = composition_object(1, 0, 100, 900)
    rle = b"\x01"
    first_last = (len(rle) + 4).to_bytes(3, "big") + (1).to_bytes(2, "big") + (1).to_bytes(2, "big") + rle
    stream = b"".join([
        pcs(100, 0, PgsCompositionState.EPOCH_START, [obj]),
        wds(100, [(0, 0, 0, 1920, 1080)]), pds(100, 0, 0, []),
        ods(100, 1, 0, 0xC0, first_last), end(100),
        pcs(200, 1, PgsCompositionState.EPOCH_START, [obj]), end(200),
    ])
    result = parse_pgs(stream)
    assert result.display_sets[1].objects == {}
    assert any("missing palette" in warning for warning in result.warnings)
    assert any("missing object" in warning for warning in result.warnings)
    assert any("missing window" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    ("stream", "message"),
    [
        (b"not-pgs-at-all", "invalid PGS magic"),
        (b"PG\x00", "truncated PGS segment header"),
        (segment(PgsSegmentType.PRESENTATION, 0, b"\x00"), "before an END"),
    ],
)
def test_malformed_streams_are_rejected(stream, message):
    with pytest.raises(PgsFormatError, match=message):
        parse_pgs(stream)


def test_orphaned_ods_continuation_is_rejected():
    stream = b"".join([
        pcs(0, 0, PgsCompositionState.EPOCH_START, []),
        ods(0, 4, 1, 0x40, b"abc"),
        end(0),
    ])
    with pytest.raises(PgsFormatError, match="has no first fragment"):
        parse_pgs(stream)


def test_media_extraction_validation_rejects_malformed_sup(tmp_path):
    source = tmp_path / "broken.sup"
    source.write_bytes(b"not a PGS stream")
    track = SubtitleTrack(2, 0, None, "hdmv_pgs_subtitle", "eng")
    with pytest.raises(RuntimeError, match="could not be parsed"):
        validate_extracted_subtitle(source, track)
