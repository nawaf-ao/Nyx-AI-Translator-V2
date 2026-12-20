"""Pure-Python Blu-ray PGS/SUP segment and display-set parser.

This is a Nyx-owned implementation of the public PGS bitstream structure. Its
behavior was cross-checked against the independently licensed Suptext and
PGSRip projects, but it does not import or vendor either runtime.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import BinaryIO, Iterable, Iterator


PGS_CLOCK_HZ = 90_000
SEGMENT_HEADER_SIZE = 13
MAX_SUP_BYTES = 256 * 1024 * 1024
# Display sets retain the segment payloads and copies of the live decoder state.
MAX_SEGMENTS = 500_000
MAX_DISPLAY_SETS = 50_000
MAX_PIXELS = 16_777_216
MAX_OBJECTS = 64
MAX_WINDOWS = 2
MAX_PALETTES = 8
MAX_REFERENCES = 2


class PgsFormatError(ValueError):
    """Raised when a SUP stream is truncated or violates the PGS structure."""


class PgsLimitError(PgsFormatError):
    """A resource limit was exceeded, independently of stream validity."""


def check_limit(value: int, maximum: int, label: str) -> None:
    if value > maximum:
        raise PgsLimitError(f"PGS {label} exceeds the supported limit of {maximum}. Use a smaller track.")


def check_dimensions(width: int, height: int, label: str, maximum: int = MAX_PIXELS) -> None:
    if width <= 0 or height <= 0:
        raise PgsFormatError(f"PGS {label} has invalid dimensions {width} x {height}")
    check_limit(width * height, maximum, f"{label} pixels")


def sup_sha256(path: Path) -> str:
    check_limit(path.stat().st_size, MAX_SUP_BYTES, "bytes")
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(block)
            check_limit(size, MAX_SUP_BYTES, "bytes")
            digest.update(block)
    return digest.hexdigest()


class PgsSegmentType(IntEnum):
    PALETTE = 0x14
    OBJECT = 0x15
    PRESENTATION = 0x16
    WINDOW = 0x17
    END = 0x80


class PgsCompositionState(IntEnum):
    NORMAL = 0x00
    ACQUISITION_POINT = 0x40
    EPOCH_START = 0x80


def ticks_to_ms(ticks: int) -> int:
    return (ticks * 1000 + PGS_CLOCK_HZ // 2) // PGS_CLOCK_HZ


def _u16(data: bytes, offset: int = 0) -> int:
    return int.from_bytes(data[offset:offset + 2], "big")


def _u24(data: bytes, offset: int = 0) -> int:
    return int.from_bytes(data[offset:offset + 3], "big")


@dataclass(frozen=True)
class PgsSegment:
    type: PgsSegmentType
    pts_ticks: int
    dts_ticks: int
    payload: bytes
    offset: int

    @property
    def pts_ms(self) -> int:
        return ticks_to_ms(self.pts_ticks)


@dataclass(frozen=True)
class PgsCrop:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class PgsCompositionObject:
    object_id: int
    window_id: int
    x: int
    y: int
    forced: bool = False
    crop: PgsCrop | None = None


@dataclass(frozen=True)
class PgsPresentationComposition:
    width: int
    height: int
    frame_rate_code: int
    composition_number: int
    state: PgsCompositionState
    palette_update: bool
    palette_id: int
    objects: tuple[PgsCompositionObject, ...]


@dataclass(frozen=True)
class PgsWindow:
    id: int
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class PgsPaletteEntry:
    luminance: int
    red_difference: int
    blue_difference: int
    alpha: int


@dataclass(frozen=True)
class PgsPalette:
    id: int
    version: int
    entries: dict[int, PgsPaletteEntry]


@dataclass(frozen=True)
class PgsObjectDefinition:
    id: int
    version: int
    width: int
    height: int
    rle_data: bytes


@dataclass(frozen=True)
class PgsDisplaySet:
    index: int
    pts_ticks: int
    dts_ticks: int
    composition: PgsPresentationComposition
    segments: tuple[PgsSegment, ...]
    windows: dict[int, PgsWindow]
    palettes: dict[int, PgsPalette]
    objects: dict[int, PgsObjectDefinition]
    updated_window_ids: tuple[int, ...] = ()
    updated_palette_ids: tuple[int, ...] = ()
    updated_object_ids: tuple[int, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def pts_ms(self) -> int:
        return ticks_to_ms(self.pts_ticks)

    @property
    def visible(self) -> bool:
        return bool(self.composition.objects)


@dataclass(frozen=True)
class PgsPresentation:
    index: int
    start_ms: int
    end_ms: int | None
    display_set: PgsDisplaySet


@dataclass
class PgsParseResult:
    display_sets: list[PgsDisplaySet]
    segment_counts: dict[PgsSegmentType, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def presentations(self) -> list[PgsPresentation]:
        result: list[PgsPresentation] = []
        # First later display with a strictly greater timestamp, including
        # clears. Avoid copying the remainder of an episode for every cue.
        ends: list[int | None] = [None] * len(self.display_sets)
        pending: list[int] = []
        for i, display in enumerate(self.display_sets):
            while pending and self.display_sets[pending[-1]].pts_ticks < display.pts_ticks:
                ends[pending.pop()] = display.pts_ms
            pending.append(i)
        for index, display_set in enumerate(self.display_sets):
            if not display_set.visible:
                continue
            result.append(PgsPresentation(len(result) + 1, display_set.pts_ms, ends[index], display_set))
        return result


def _iter_stream_segments(stream: BinaryIO, expected_sha256: str | None) -> Iterator[PgsSegment]:
    offset = 0
    count = 0
    digest = hashlib.sha256() if expected_sha256 is not None else None
    while True:
        header = stream.read(SEGMENT_HEADER_SIZE)
        if not header:
            if digest is not None and digest.hexdigest() != expected_sha256:
                raise PgsFormatError("PGS source changed. Run OCR on the new track.")
            return
        count += 1
        check_limit(count, MAX_SEGMENTS, "segment count")
        if len(header) != SEGMENT_HEADER_SIZE:
            raise PgsFormatError(f"truncated PGS segment header at byte {offset}")
        if header[:2] != b"PG":
            raise PgsFormatError(f"invalid PGS magic at byte {offset}")
        try:
            segment_type = PgsSegmentType(header[10])
        except ValueError as exc:
            raise PgsFormatError(f"unsupported PGS segment type 0x{header[10]:02x} at byte {offset}") from exc
        payload_size = _u16(header, 11)
        check_limit(offset + SEGMENT_HEADER_SIZE + payload_size, MAX_SUP_BYTES, "bytes")
        payload = stream.read(payload_size)
        if len(payload) != payload_size:
            raise PgsFormatError(
                f"truncated {segment_type.name} payload at byte {offset}: "
                f"expected {payload_size} bytes, got {len(payload)}"
            )
        if digest is not None:
            digest.update(header)
            digest.update(payload)
        yield PgsSegment(
            segment_type,
            int.from_bytes(header[2:6], "big"),
            int.from_bytes(header[6:10], "big"),
            payload,
            offset,
        )
        offset += SEGMENT_HEADER_SIZE + payload_size


def iter_pgs_segments(
    source: str | Path | bytes | bytearray | BinaryIO, *, expected_sha256: str | None = None,
) -> Iterator[PgsSegment]:
    """Yield validated segments without loading a path-backed SUP fully into RAM."""
    if isinstance(source, (str, Path)):
        check_limit(Path(source).stat().st_size, MAX_SUP_BYTES, "bytes")
        with Path(source).open("rb") as stream:
            yield from _iter_stream_segments(stream, expected_sha256)
        return
    if isinstance(source, (bytes, bytearray)):
        from io import BytesIO
        check_limit(len(source), MAX_SUP_BYTES, "bytes")
        yield from _iter_stream_segments(BytesIO(source), expected_sha256)
        return
    yield from _iter_stream_segments(source, expected_sha256)


def _require(payload: bytes, size: int, label: str) -> None:
    if len(payload) < size:
        raise PgsFormatError(f"{label} payload is too short: expected at least {size}, got {len(payload)}")


def _parse_presentation(payload: bytes) -> PgsPresentationComposition:
    _require(payload, 11, "PCS")
    if payload[10] or (_u16(payload) and _u16(payload, 2)):
        check_dimensions(_u16(payload), _u16(payload, 2), "canvas")
    try:
        state = PgsCompositionState(payload[7])
    except ValueError as exc:
        raise PgsFormatError(f"invalid PCS composition state 0x{payload[7]:02x}") from exc
    count = payload[10]
    check_limit(count, MAX_REFERENCES, "composition object count")
    offset = 11
    objects: list[PgsCompositionObject] = []
    for _ in range(count):
        _require(payload[offset:], 8, "PCS composition object")
        flags = payload[offset + 3]
        crop = None
        object_id = _u16(payload, offset)
        window_id = payload[offset + 2]
        x = _u16(payload, offset + 4)
        y = _u16(payload, offset + 6)
        offset += 8
        if flags & 0x80:
            _require(payload[offset:], 8, "PCS crop")
            crop = PgsCrop(
                _u16(payload, offset), _u16(payload, offset + 2),
                _u16(payload, offset + 4), _u16(payload, offset + 6),
            )
            offset += 8
        objects.append(PgsCompositionObject(object_id, window_id, x, y, bool(flags & 0x40), crop))
    if offset != len(payload):
        raise PgsFormatError(f"PCS has {len(payload) - offset} unexpected trailing byte(s)")
    return PgsPresentationComposition(
        _u16(payload), _u16(payload, 2), payload[4], _u16(payload, 5), state,
        bool(payload[8]), payload[9], tuple(objects),
    )


def _parse_windows(payload: bytes) -> list[PgsWindow]:
    _require(payload, 1, "WDS")
    count = payload[0]
    check_limit(count, MAX_WINDOWS, "window count")
    expected = 1 + count * 9
    if len(payload) != expected:
        raise PgsFormatError(f"WDS declares {count} window(s) but has {len(payload)} bytes; expected {expected}")
    windows = []
    for index in range(count):
        offset = 1 + index * 9
        windows.append(PgsWindow(
            payload[offset], _u16(payload, offset + 1), _u16(payload, offset + 3),
            _u16(payload, offset + 5), _u16(payload, offset + 7),
        ))
    return windows


def _parse_palette(payload: bytes, previous: PgsPalette | None) -> PgsPalette:
    _require(payload, 2, "PDS")
    if (len(payload) - 2) % 5:
        raise PgsFormatError("PDS palette entries are not aligned to five-byte records")
    entries = dict(previous.entries) if previous is not None else {}
    for offset in range(2, len(payload), 5):
        entries[payload[offset]] = PgsPaletteEntry(*payload[offset + 1:offset + 5])
    return PgsPalette(payload[0], payload[1], entries)


@dataclass
class _PartialObject:
    id: int
    version: int
    width: int
    height: int
    expected_size: int
    data: bytearray


def _consume_object_fragment(
    payload: bytes,
    partials: dict[tuple[int, int], _PartialObject],
) -> PgsObjectDefinition | None:
    _require(payload, 4, "ODS")
    object_id = _u16(payload)
    version = payload[2]
    sequence = payload[3]
    first = bool(sequence & 0x80)
    last = bool(sequence & 0x40)
    key = (object_id, version)
    partial: _PartialObject | None
    if first:
        _require(payload, 11, "first ODS fragment")
        check_limit(_u16(payload, 7) * _u16(payload, 9), MAX_PIXELS, "object pixels")
        if key not in partials:
            check_limit(len(partials) + 1, MAX_OBJECTS, "incomplete object count")
        declared_size = _u24(payload, 4)
        if declared_size < 4:
            raise PgsFormatError(f"ODS object {object_id} declares invalid data length {declared_size}")
        partial = _PartialObject(
            object_id, version, _u16(payload, 7), _u16(payload, 9),
            declared_size - 4, bytearray(payload[11:]),
        )
        partials[key] = partial
    else:
        partial = partials.get(key)
        if partial is None:
            raise PgsFormatError(f"ODS continuation for object {object_id} version {version} has no first fragment")
        if len(partial.data) + len(payload) - 4 > partial.expected_size:
            raise PgsFormatError(f"ODS object {object_id} exceeds its declared RLE size")
        partial.data.extend(payload[4:])
    if partial is None:  # Defensive guard for static analysis and corrupt streams.
        raise PgsFormatError(f"ODS object {object_id} could not be assembled")
    if len(partial.data) > partial.expected_size:
        raise PgsFormatError(
            f"ODS object {object_id} version {version} exceeds its declared RLE size "
            f"({len(partial.data)} > {partial.expected_size})"
        )
    if not last:
        return None
    if len(partial.data) != partial.expected_size:
        raise PgsFormatError(
            f"ODS object {object_id} version {version} ended with {len(partial.data)} RLE bytes; "
            f"expected {partial.expected_size}"
        )
    partials.pop(key, None)
    return PgsObjectDefinition(
        partial.id, partial.version, partial.width, partial.height, bytes(partial.data),
    )


def _group_display_sets(segments: Iterable[PgsSegment]) -> Iterator[tuple[PgsSegment, ...]]:
    current: list[PgsSegment] = []
    for segment in segments:
        current.append(segment)
        if segment.type is PgsSegmentType.END:
            yield tuple(current)
            current = []
    if current:
        raise PgsFormatError("PGS stream ended before an END segment completed the display set")


def parse_pgs(
    source: str | Path | bytes | bytearray | BinaryIO, *, expected_sha256: str | None = None,
) -> PgsParseResult:
    """Parse a SUP stream and resolve persistent PGS decoder state per display set."""
    display_sets: list[PgsDisplaySet] = []
    counts: dict[PgsSegmentType, int] = {}
    warnings: list[str] = []
    windows: dict[int, PgsWindow] = {}
    palettes: dict[int, PgsPalette] = {}
    objects: dict[int, PgsObjectDefinition] = {}
    partials: dict[tuple[int, int], _PartialObject] = {}

    stream = iter_pgs_segments(source, expected_sha256=expected_sha256)
    for index, segments in enumerate(_group_display_sets(stream)):
        check_limit(index + 1, MAX_DISPLAY_SETS, "display set count")
        for segment in segments:
            counts[segment.type] = counts.get(segment.type, 0) + 1
        pcs_segments = [segment for segment in segments if segment.type is PgsSegmentType.PRESENTATION]
        if len(pcs_segments) != 1:
            raise PgsFormatError(f"display set {index} contains {len(pcs_segments)} PCS segments; expected one")
        pcs_segment = pcs_segments[0]
        composition = _parse_presentation(pcs_segment.payload)
        if composition.state is PgsCompositionState.EPOCH_START:
            windows.clear()
            palettes.clear()
            objects.clear()
            partials.clear()

        updated_windows: list[int] = []
        updated_palettes: list[int] = []
        updated_objects: list[int] = []
        set_warnings: list[str] = []
        for segment in segments:
            if segment.type is PgsSegmentType.WINDOW:
                for window in _parse_windows(segment.payload):
                    windows[window.id] = window
                    check_limit(len(windows), MAX_WINDOWS, "live window count")
                    updated_windows.append(window.id)
            elif segment.type is PgsSegmentType.PALETTE:
                palette_id = segment.payload[0] if segment.payload else -1
                palette = _parse_palette(segment.payload, palettes.get(palette_id))
                palettes[palette.id] = palette
                check_limit(len(palettes), MAX_PALETTES, "live palette count")
                updated_palettes.append(palette.id)
            elif segment.type is PgsSegmentType.OBJECT:
                completed = _consume_object_fragment(segment.payload, partials)
                if completed is not None:
                    objects[completed.id] = completed
                    check_limit(len(objects), MAX_OBJECTS, "live object count")
                    updated_objects.append(completed.id)
            elif segment.type is PgsSegmentType.END and segment.payload:
                set_warnings.append(f"display set {index} END segment has a non-empty payload")

        if composition.objects and composition.palette_id not in palettes:
            set_warnings.append(f"display set {index} references missing palette {composition.palette_id}")
        for item in composition.objects:
            if item.object_id not in objects:
                set_warnings.append(f"display set {index} references missing object {item.object_id}")
            if item.window_id not in windows:
                set_warnings.append(f"display set {index} references missing window {item.window_id}")
        warnings.extend(set_warnings)
        display_sets.append(PgsDisplaySet(
            index, pcs_segment.pts_ticks, pcs_segment.dts_ticks, composition, segments,
            dict(windows), dict(palettes), dict(objects), tuple(updated_windows),
            tuple(updated_palettes), tuple(updated_objects), tuple(set_warnings),
        ))

    if not display_sets:
        raise PgsFormatError("PGS stream contains no complete display sets")
    if partials:
        unfinished = ", ".join(f"{object_id}/v{version}" for object_id, version in partials)
        raise PgsFormatError(f"PGS stream ended with unfinished ODS object fragment(s): {unfinished}")
    return PgsParseResult(display_sets, counts, warnings)


def ocr_timeline(path: Path, source_sha256: str) -> tuple[list[PgsPresentation], PgsPresentation | None]:
    """Check the whole timeline before recognizing even the first image."""
    items = parse_pgs(path, expected_sha256=source_sha256).presentations
    if not items:
        raise PgsFormatError("PGS stream contains no visible presentations")
    previous = -1
    for item in items:
        if item.start_ms < previous:
            raise PgsFormatError(f"PGS presentation {item.index} starts before the previous presentation")
        if item.end_ms is None:
            if item is items[-1] and len(items) > 1:
                return items[:-1], item
            raise PgsFormatError(f"PGS presentation {item.index} has no end time. Supply a timed track.")
        if item.end_ms <= item.start_ms:
            raise PgsFormatError(f"PGS presentation {item.index} has no positive duration")
        previous = item.start_ms
    return items, None


def validate_pgs_file(path: str | Path) -> PgsParseResult:
    result = parse_pgs(path)
    if not result.presentations:
        raise PgsFormatError("PGS stream contains no visible presentations")
    return result
