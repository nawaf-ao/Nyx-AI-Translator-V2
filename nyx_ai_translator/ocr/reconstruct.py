"""Auditable OCR text cleanup and UTF-8 SRT reconstruction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .models import OcrBoundingBox, OcrCue
from .tesseract import TRANSIENT_WARNINGS, TesseractCueResult, suspicious_ocr_text


OCR_RECONSTRUCTION_VERSION = "nyx-reconstruct-6"
_STANDALONE_PIPE = re.compile(r"(?<!\S)\|(?=(?:\s|[.,!?;:'\"…]|$))")
_SIMPLE_PIPE_SEPARATOR = re.compile(r"^[A-Z0-9]\s+\|\s+[A-Z0-9]$")


@dataclass(frozen=True)
class OcrTextCleanup:
    text: str
    repairs: tuple[str, ...]
    warnings: tuple[str, ...]


def clean_ocr_text(text: str, language_code: str = "eng") -> OcrTextCleanup:
    lines = []
    repair_count = 0
    english = language_code.strip().casefold() in {"en", "eng", "english"}
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = re.sub(r"[ \t]+", " ", line).strip()
        if line:
            # English PGS glyphs frequently render uppercase I as a bare
            # vertical stroke. Preserve an explicit three-token textual
            # separator (for example, "A | B") but repair subtitle prose.
            if english and not _SIMPLE_PIPE_SEPARATOR.fullmatch(line):
                line, count = _STANDALONE_PIPE.subn("I", line)
                repair_count += count
            lines.append(line)
    normalized = "\n".join(lines)
    repairs: list[str] = []
    if repair_count:
        repairs.append(f"standalone-pipe-to-I:{repair_count}")
    return OcrTextCleanup(normalized, tuple(repairs), tuple(suspicious_ocr_text(normalized)))


def ocr_results_to_cues(
    results: Iterable[TesseractCueResult],
    language_code: str = "eng",
) -> tuple[list[OcrCue], dict[int, tuple[str, ...]]]:
    cues: list[OcrCue] = []
    repairs: dict[int, tuple[str, ...]] = {}
    for result in results:
        if result.end_ms is None or result.end_ms <= result.start_ms:
            raise ValueError(f"OCR cue {result.index} has no valid end time")
        cleaned = clean_ocr_text(result.text, language_code)
        if not cleaned.text and result.variant != "unresolved":
            raise ValueError(f"OCR cue {result.index} is empty after cleanup")
        position = OcrBoundingBox(
            result.position.x, result.position.y,
            result.position.width, result.position.height,
        )
        cues.append(OcrCue(
            len(cues) + 1, result.start_ms, result.end_ms, cleaned.text,
            result.confidence if cleaned.text else None, position, result.forced,
            presentation_index=result.index,
            preprocessing_variant=result.variant,
            warnings=list(dict.fromkeys([*cleaned.warnings, *(
                w for w in result.warnings if w in TRANSIENT_WARNINGS
                or w in {"check-raw-line-recovery", "attempt-disagreement", "ocr-empty",
                         "undefined-palette", "object-clipped", "outside-canvas"}
                or w.startswith(("low-confidence:", "low-word-confidence:"))
            )])),
        ))
        if cleaned.repairs:
            repairs[len(cues)] = cleaned.repairs
    return cues, repairs


def _srt_time(milliseconds: int) -> str:
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def serialize_ocr_srt(cues: Iterable[OcrCue]) -> str:
    blocks: list[tuple[str, int, str, str]] = []
    previous_end = -1
    for expected_index, cue in enumerate(cues, 1):
        if cue.index != expected_index:
            raise ValueError(f"OCR cue sequence expected index {expected_index}, got {cue.index}")
        if cue.start_ms < previous_end:
            # Overlapping subtitles are legal; only ensure starts are monotonic.
            previous_start = blocks[-1][1] if blocks else -1
            if cue.start_ms < previous_start:
                raise ValueError(f"OCR cue {cue.index} starts before the previous cue")
        blocks.append((
            str(cue.index), cue.start_ms,
            f"{_srt_time(cue.start_ms)} --> {_srt_time(cue.end_ms)}",
            cue.text.strip(),
        ))
        previous_end = cue.end_ms
    return "\n\n".join(f"{index}\n{timing}\n{text}" for index, _start, timing, text in blocks) + "\n"


def write_ocr_srt(cues: Iterable[OcrCue], path: str | Path) -> Path:
    path = Path(path)
    from nyx_ai_translator.storage.ownership import write_output
    write_output(path, serialize_ocr_srt(cues).encode("utf-8"))
    return path
