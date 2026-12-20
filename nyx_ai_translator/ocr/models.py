"""Provider-neutral OCR request, cue, and result models."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nyx_ai_translator.models import SubtitleTrack


@dataclass(frozen=True)
class OcrBoundingBox:
    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        if min(self.x, self.y, self.width, self.height) < 0:
            raise ValueError("OCR bounding-box values cannot be negative")


@dataclass
class OcrCue:
    index: int
    start_ms: int
    end_ms: int
    text: str = ""
    confidence: float | None = None
    position: OcrBoundingBox | None = None
    forced: bool = False
    image_path: Path | None = None
    preprocessing_variant: str = "original"
    warnings: list[str] = field(default_factory=list)

    presentation_index: int | None = None

    def __post_init__(self) -> None:
        if self.presentation_index is None:
            self.presentation_index = self.index
        if self.index < 1:
            raise ValueError("OCR cue indexes start at 1")
        if self.start_ms < 0 or self.end_ms <= self.start_ms:
            raise ValueError("OCR cue end time must be greater than its non-negative start time")
        if self.confidence is not None and not 0.0 <= self.confidence <= 100.0:
            raise ValueError("OCR confidence must be between 0 and 100")

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "presentation_index": self.presentation_index,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "text": self.text,
            "confidence": self.confidence,
            "position": vars(self.position) if self.position else None,
            "forced": self.forced,
            "image_path": str(self.image_path) if self.image_path else None,
            "preprocessing_variant": self.preprocessing_variant,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class OcrRequest:
    source_path: Path
    language: str
    engine: str = "auto"
    track: SubtitleTrack | None = None
    output_path: Path | None = None
    work_dir: Path | None = None
    keep_intermediate: bool = True


@dataclass
class OcrResult:
    request: OcrRequest
    cues: list[OcrCue]
    engine: str
    engine_version: str | None = None
    language_model: str | None = None
    source_sha256: str | None = None
    elapsed_seconds: float = 0.0
    cache_hit: bool = False
    artifacts: dict[str, Path] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    missing_end: tuple[int, int] | None = None
    transparent_count: int = 0

    @property
    def unresolved_count(self) -> int:
        return sum(not c.text for c in self.cues) + int(self.missing_end is not None)

    def as_dict(self) -> dict[str, Any]:
        return {
            "missing_end": self.missing_end,
            "transparent_count": self.transparent_count,
            "unresolved_count": self.unresolved_count,
            "source_path": str(self.request.source_path),
            "language": self.request.language,
            "engine": self.engine,
            "engine_version": self.engine_version,
            "language_model": self.language_model,
            "source_sha256": self.source_sha256,
            "elapsed_seconds": round(max(0.0, self.elapsed_seconds), 6),
            "cache_hit": self.cache_hit,
            "cue_count": len(self.cues),
            "cues": [cue.as_dict() for cue in self.cues],
            "artifacts": {key: str(path) for key, path in self.artifacts.items()},
            "warnings": list(self.warnings),
        }
