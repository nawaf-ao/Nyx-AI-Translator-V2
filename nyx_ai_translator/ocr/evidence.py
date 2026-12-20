"""Look up one original bitmap by its OCR identity, never by text similarity."""
from __future__ import annotations

import base64
import hashlib
import io

from .pgs import PgsFormatError, PgsLimitError, parse_pgs
from .render import render_presentation


def cue_evidence(result, index: int) -> dict:
    if type(index) is not int or not 1 <= index <= len(result.cues):
        raise ValueError("OCR cue not found")
    cue = result.cues[index - 1]
    path = result.request.source_path
    if not result.source_sha256:
        raise ValueError("Bitmap source is unverified")
    try:
        presentations = parse_pgs(path, expected_sha256=result.source_sha256).presentations
    except PgsLimitError:
        raise
    except PgsFormatError as exc:
        raise ValueError("Bitmap source changed or invalid. Run OCR on the new track.") from exc
    original = getattr(cue, "presentation_index", None) or cue.index
    if cue.index != index or not 1 <= original <= len(presentations):
        raise ValueError("OCR cue is not aligned with the bitmap source")
    item = presentations[original - 1]
    if (original, cue.start_ms, cue.end_ms) != (item.index, item.start_ms, item.end_ms):
        raise ValueError("OCR cue is not aligned with the bitmap source")
    im = render_presentation(item).image
    image_hash = hashlib.sha256(f"{im.mode}:{im.size}:".encode() + im.tobytes()).hexdigest()
    im.thumbnail((1000, 320))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return dict(index=index, presentation_index=original, start_ms=cue.start_ms, end_ms=cue.end_ms,
                language=result.request.language, model=result.language_model,
                confidence=cue.confidence, warnings=cue.warnings, recognized=cue.text,
                source_sha256=result.source_sha256, image_sha256=image_hash,
                preview="data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii"))
