"""Typed contracts for the local playback-review workspace."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nyx_ai_translator.models import SubtitleTrack


@dataclass
class SubtitleCandidate:
    """One embedded, sidecar, manual, or OCR-derived subtitle track."""

    id: str
    origin: str
    source_ref: str
    language: str
    language_label: str
    title: str
    codec: str
    format: str
    kind: str
    default: bool = False
    forced: bool = False
    hearing_impaired: bool = False
    editable: bool = False
    needs_ocr: bool = False
    state: str = "ready"
    recommended_score: int = 0
    reasons: list[str] = field(default_factory=list)
    path: Path | None = field(default=None, repr=False)
    track: SubtitleTrack | None = field(default=None, repr=False)
    derived_from: str | None = None
    dirty: bool = False
    # Stable across sessions for draft recovery. The public track ID is session-specific.
    manual_ocr_identity: str | None = field(default=None, repr=False)

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "origin": self.origin,
            "source_id": self.source_ref,
            "filename": self.path.name if self.path is not None else "",
            "language": self.language,
            "language_label": self.language_label,
            "title": self.title,
            "codec": self.codec,
            "format": self.format,
            "kind": self.kind,
            "default": self.default,
            "forced": self.forced,
            "hearing_impaired": self.hearing_impaired,
            "editable": self.editable,
            "needs_ocr": self.needs_ocr,
            "state": self.state,
            "recommended_score": self.recommended_score,
            "reasons": list(self.reasons),
            "derived_from": self.derived_from,
            "dirty": self.dirty,
        }


@dataclass(frozen=True)
class PreparationSnapshot:
    route: str
    state: str
    progress: float
    message: str
    ready: bool
    cancellable: bool
    estimated_bytes: int | None = None
    error: str = ""

    def public(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "state": self.state,
            "progress": round(max(0.0, min(1.0, self.progress)), 4),
            "message": self.message,
            "ready": self.ready,
            "cancellable": self.cancellable,
            "estimated_bytes": self.estimated_bytes,
            "error": self.error,
        }
