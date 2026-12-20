from __future__ import annotations

import pytest

from nyx_ai_translator.ocr.pgs import (
    PgsCompositionObject,
    PgsCompositionState,
    PgsCrop,
    PgsDisplaySet,
    PgsFormatError,
    PgsObjectDefinition,
    PgsPalette,
    PgsPaletteEntry,
    PgsPresentationComposition,
)
from nyx_ai_translator.ocr.render import (
    decode_rle_indices,
    palette_entry_to_rgba,
    preprocessing_variants,
    render_display_set,
)


def test_decode_rle_supports_literals_transparent_runs_and_eol():
    obj = PgsObjectDefinition(1, 0, 4, 2, b"\x01\x01\x01\x02\x00\x00\x00\x04\x00\x00")
    assert decode_rle_indices(obj) == bytes([1, 1, 1, 2, 0, 0, 0, 0])


def test_decode_rle_supports_long_colored_run_and_missing_final_eol():
    obj = PgsObjectDefinition(1, 0, 300, 1, b"\x00\xC1\x2C\x05")
    assert decode_rle_indices(obj) == bytes([5]) * 300


@pytest.mark.parametrize(
    "data",
    [
        b"\x00",
        b"\x00\x85",
        b"\x00\x05\x00\x00",
    ],
)
def test_decode_rle_rejects_truncated_or_overwide_data(data):
    obj = PgsObjectDefinition(9, 0, 4, 1, data)
    with pytest.raises(PgsFormatError):
        decode_rle_indices(obj)


def test_bt601_palette_conversion_handles_black_white_and_alpha():
    assert palette_entry_to_rgba(PgsPaletteEntry(16, 128, 128, 0)) == (0, 0, 0, 0)
    assert palette_entry_to_rgba(PgsPaletteEntry(235, 128, 128, 255)) == (255, 255, 255, 255)


def test_complete_composition_respects_position_crop_forced_and_variants():
    # Four white pixels on one line, then crop to the middle two.
    obj = PgsObjectDefinition(7, 0, 4, 1, b"\x01\x01\x01\x01")
    palette = PgsPalette(0, 0, {
        0: PgsPaletteEntry(16, 128, 128, 0),
        1: PgsPaletteEntry(235, 128, 128, 255),
    })
    composition = PgsPresentationComposition(
        100, 50, 0x10, 0, PgsCompositionState.EPOCH_START, False, 0,
        (PgsCompositionObject(7, 0, 10, 20, True, PgsCrop(1, 0, 2, 1)),),
    )
    display = PgsDisplaySet(0, 90_000, 90_000, composition, (), {0: object()}, {0: palette}, {7: obj})
    rendered = render_display_set(display, padding=0)
    assert rendered.image.mode == "RGBA"
    assert rendered.image.size == (2, 1)
    assert rendered.position == PgsCrop(10, 20, 2, 1)
    assert rendered.forced is True
    variants = preprocessing_variants(rendered, scale=3)
    assert [variant.variant for variant in variants] == ["color-dark", "grayscale-dark", "alpha-binary"]
    assert {variant.image.size for variant in variants} == {(6, 3)}
