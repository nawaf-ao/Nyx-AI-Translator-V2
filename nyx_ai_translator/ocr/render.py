"""PGS object decoding, composition rendering, and OCR image variants."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterator

from .pgs import (
    MAX_PIXELS,
    MAX_REFERENCES,
    PgsCrop,
    PgsDisplaySet,
    PgsFormatError,
    PgsObjectDefinition,
    PgsPalette,
    PgsPaletteEntry,
    PgsParseResult,
    PgsPresentation,
    check_dimensions,
    check_limit,
)


def _pillow() -> tuple[Any, Any]:
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise RuntimeError(
            "Native OCR image rendering requires Pillow. Install SubNyx with: "
            "python -m pip install 'nyx-ai-translator[ocr]'"
        ) from exc
    return Image, ImageOps


def decode_rle_indices(obj: PgsObjectDefinition) -> bytes:
    """Expand Blu-ray PGS run-length data to one palette index per pixel."""
    check_dimensions(obj.width, obj.height, "object")
    data = obj.rle_data
    pixels = bytearray()
    offset = 0
    x = 0
    y = 0

    def next_byte(label: str) -> int:
        nonlocal offset
        if offset >= len(data):
            raise PgsFormatError(f"object {obj.id} has truncated RLE {label}")
        value = data[offset]
        offset += 1
        return value

    while offset < len(data):
        if y >= obj.height:
            raise PgsFormatError(f"object {obj.id} has RLE data after its declared {obj.height} rows")
        first = next_byte("command")
        if first:
            run_length, color = 1, first
        else:
            control = next_byte("control")
            if control == 0:
                if x > obj.width:
                    raise PgsFormatError(f"object {obj.id} row {y} exceeds its declared width")
                pixels.extend(b"\x00" * (obj.width - x))
                y += 1
                x = 0
                continue
            if control & 0x40:
                run_length = ((control & 0x3F) << 8) | next_byte("extended run length")
            else:
                run_length = control & 0x3F
            color = next_byte("color") if control & 0x80 else 0
            if run_length == 0:
                raise PgsFormatError(f"object {obj.id} contains a zero-length RLE run")
        if x + run_length > obj.width:
            raise PgsFormatError(
                f"object {obj.id} row {y} RLE run exceeds width "
                f"({x} + {run_length} > {obj.width})"
            )
        pixels.extend(bytes([color]) * run_length)
        x += run_length

    # Some encoders omit only the final EOL marker when the last row is full.
    if y == obj.height - 1 and x == obj.width:
        y += 1
        x = 0
    if y != obj.height or x:
        raise PgsFormatError(
            f"object {obj.id} RLE decoded to {y} complete row(s) and {x} pixel(s); "
            f"expected {obj.height} row(s) of width {obj.width}"
        )
    expected = obj.width * obj.height
    if len(pixels) != expected:
        raise PgsFormatError(f"object {obj.id} decoded to {len(pixels)} pixels; expected {expected}")
    return bytes(pixels)


def palette_entry_to_rgba(entry: PgsPaletteEntry) -> tuple[int, int, int, int]:
    """Convert limited-range ITU-R BT.601 YCbCr values used by PGS to RGBA."""
    c = max(0, entry.luminance - 16)
    d = entry.blue_difference - 128
    e = entry.red_difference - 128

    def clamp(value: int) -> int:
        return max(0, min(255, value))

    red = clamp((298 * c + 409 * e + 128) >> 8)
    green = clamp((298 * c - 100 * d - 208 * e + 128) >> 8)
    blue = clamp((298 * c + 516 * d + 128) >> 8)
    return red, green, blue, entry.alpha


class TransparentPresentation(PgsFormatError):
    """All pixels in a valid composition have zero alpha."""


def render_pgs_object(
    obj: PgsObjectDefinition, palette: PgsPalette, *, findings: set[str] | None = None,
) -> Any:
    Image, _ = _pillow()
    rgba = bytearray()
    converted = {index: palette_entry_to_rgba(entry) for index, entry in palette.entries.items()}
    indices = decode_rle_indices(obj)
    # Index 255 is the reserved transparent color. Undefined data cannot
    # establish that a presentation is a fade.
    converted.setdefault(255, (0, 0, 0, 0))
    missing = set(indices).difference(converted)
    if missing:
        converted.update(dict.fromkeys(missing, (0, 0, 0, 0)))
        if findings is not None:
            findings.add("undefined-palette")
    for index in indices:
        rgba.extend(converted[index])
    return Image.frombytes("RGBA", (obj.width, obj.height), bytes(rgba))


@dataclass(frozen=True)
class RenderedPgsComposition:
    index: int
    start_ms: int
    end_ms: int | None
    image: Any
    position: PgsCrop
    canvas_width: int
    canvas_height: int
    forced: bool
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PgsPreprocessedImage:
    variant: str
    image: Any
    scale: int


def render_display_set(
    display_set: PgsDisplaySet,
    *,
    presentation_index: int = 1,
    end_ms: int | None = None,
    padding: int = 4,
) -> RenderedPgsComposition:
    """Resolve and alpha-composite every PCS object, then crop to visible pixels."""
    if not display_set.visible:
        raise PgsFormatError(f"display set {display_set.index} contains no visible objects")
    Image, _ = _pillow()
    composition = display_set.composition
    palette = display_set.palettes.get(composition.palette_id)
    if palette is None:
        raise PgsFormatError(f"display set {display_set.index} has no resolved palette {composition.palette_id}")
    check_dimensions(composition.width, composition.height, "canvas")
    check_limit(len(composition.objects), MAX_REFERENCES, "composition object count")
    for item in composition.objects:
        obj = display_set.objects.get(item.object_id)
        if obj is None:
            raise PgsFormatError(f"display set {display_set.index} has no resolved object {item.object_id}")
        check_dimensions(obj.width, obj.height, "object")
        if item.crop is not None:
            crop = item.crop
            if crop.x < 0 or crop.y < 0 or crop.width <= 0 or crop.height <= 0:
                raise PgsFormatError(f"display set {display_set.index} object {item.object_id} has an empty crop")
            if crop.x + crop.width > obj.width or crop.y + crop.height > obj.height:
                raise PgsFormatError(f"display set {display_set.index} object {item.object_id} crop exceeds object bounds")
    canvas = Image.new("RGBA", (composition.width, composition.height), (0, 0, 0, 0))
    forced = False
    findings: set[str] = set()
    clipped = None
    for item in composition.objects:
        image = render_pgs_object(display_set.objects[item.object_id], palette, findings=findings)
        if item.crop is not None:
            crop = item.crop
            image = image.crop((crop.x, crop.y, crop.x + crop.width, crop.y + crop.height))
        if item.x + image.width > composition.width or item.y + image.height > composition.height:
            findings.add("object-clipped")
            if image.getchannel("A").getbbox():
                clipped = (image, item.x, item.y)
        if item.x < composition.width and item.y < composition.height:
            canvas.alpha_composite(image, (item.x, item.y))
        forced = forced or item.forced

    alpha_box = canvas.getchannel("A").getbbox()
    if alpha_box is None:
        if "undefined-palette" in findings:
            raise PgsFormatError(f"display set {display_set.index} has no visible pixels and a missing palette entry")
        if clipped is None:
            raise TransparentPresentation(f"display set {display_set.index} rendered no visible pixels")
        # Keep the original object available for inspection, never OCR invisible dialogue.
        image, x, y = clipped
        return RenderedPgsComposition(
            presentation_index, display_set.pts_ms, end_ms, image, PgsCrop(x, y, image.width, image.height),
            composition.width, composition.height, forced, ("outside-canvas",),
        )
    left = max(0, alpha_box[0] - max(0, padding))
    top = max(0, alpha_box[1] - max(0, padding))
    right = min(composition.width, alpha_box[2] + max(0, padding))
    bottom = min(composition.height, alpha_box[3] + max(0, padding))
    return RenderedPgsComposition(
        presentation_index,
        display_set.pts_ms,
        end_ms,
        canvas.crop((left, top, right, bottom)),
        PgsCrop(left, top, right - left, bottom - top),
        composition.width,
        composition.height,
        forced, tuple(sorted(findings)),
    )


def render_presentation(presentation: PgsPresentation, *, padding: int = 4) -> RenderedPgsComposition:
    return render_display_set(
        presentation.display_set,
        presentation_index=presentation.index,
        end_ms=presentation.end_ms,
        padding=padding,
    )


def iter_rendered_presentations(
    result: PgsParseResult | list[PgsPresentation], *, padding: int = 4,
    on_transparent: Callable[[int], None] | None = None,
) -> Iterator[RenderedPgsComposition]:
    presentations = result.presentations if isinstance(result, PgsParseResult) else result
    for presentation in presentations:
        try:
            yield render_presentation(presentation, padding=padding)
        except TransparentPresentation:
            if on_transparent is None:
                raise
            on_transparent(presentation.index)


def preprocessing_variants(
    rendered: RenderedPgsComposition,
    *,
    scale: int = 2,
) -> tuple[PgsPreprocessedImage, ...]:
    """Create deterministic color, grayscale, and alpha-binary OCR inputs."""
    if scale < 1:
        raise ValueError("OCR preprocessing scale must be at least 1")
    Image, ImageOps = _pillow()
    check_dimensions(rendered.image.width, rendered.image.height, "OCR input")
    target_size = (rendered.image.width * scale, rendered.image.height * scale)
    check_dimensions(*target_size, "scaled OCR input", 4 * MAX_PIXELS)
    rgba = rendered.image.convert("RGBA")
    resampling = getattr(Image, "Resampling", Image).LANCZOS

    black = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
    black.alpha_composite(rgba)
    color_dark = black.convert("RGB").resize(target_size, resampling)
    grayscale = ImageOps.grayscale(color_dark)

    alpha = rgba.getchannel("A").resize(target_size, resampling)
    alpha_binary = alpha.point(lambda value: 0 if value >= 32 else 255, mode="1")
    return (
        PgsPreprocessedImage("color-dark", color_dark, scale),
        PgsPreprocessedImage("grayscale-dark", grayscale, scale),
        PgsPreprocessedImage("alpha-binary", alpha_binary, scale),
    )
