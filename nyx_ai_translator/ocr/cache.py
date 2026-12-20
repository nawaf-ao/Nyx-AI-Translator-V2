"""Provider-independent native OCR cache identity and persistence."""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any

from . import managed
from .models import OcrBoundingBox, OcrCue, OcrRequest, OcrResult
from .pgs import MAX_DISPLAY_SETS, check_dimensions, sup_sha256
from .reconstruct import OCR_RECONSTRUCTION_VERSION, serialize_ocr_srt
from .tesseract import OCR_RECOGNITION_VERSION, TRANSIENT_WARNINGS


MAX_METADATA_BYTES = 16 * 1024 * 1024
MAX_SRT_BYTES = 8 * 1024 * 1024
OCR_CACHE_SCHEMA = 3
PGS_PARSER_VERSION = "nyx-pgs-1"


def ocr_cache_key(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def cache_identity(
    *,
    source_sha256: str,
    track: Any,
    runtime_version: str,
    model_sha256: str,
    language: str,
    confidence_threshold: float,
) -> dict[str, Any]:
    return {
        "schema": OCR_CACHE_SCHEMA,
        "parser": PGS_PARSER_VERSION,
        "reconstruction": OCR_RECONSTRUCTION_VERSION,
        "recognition": OCR_RECOGNITION_VERSION,
        "source_sha256": source_sha256,
        "track": {
            "global_index": getattr(track, "global_index", None),
            "subtitle_ordinal": getattr(track, "subtitle_ordinal", None),
            "matroska_track_id": getattr(track, "matroska_track_id", None),
            "codec": getattr(track, "codec", None),
        },
        "runtime_version": runtime_version,
        "model_sha256": model_sha256,
        "language": language,
        "confidence_threshold": float(confidence_threshold),
        "preprocessing": ["color-dark@2x", "grayscale-dark@2x", "alpha-binary@2x"],
    }


def cache_paths(components_dir: Path, key: str) -> tuple[Path, Path]:
    root = components_dir / "cache" / "pgs" / key[:2]
    return root / f"{key}.json", root / f"{key}.srt"


def save_ocr_cache(result: OcrResult, source_srt: Path, metadata_path: Path, cached_srt: Path) -> None:
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    # Callers serialize the entire miss/recognize/publish cycle. Never replace
    # an occupied name, even when an earlier publication left a half-pair.
    if os.path.lexists(metadata_path) or os.path.lexists(cached_srt):
        raise FileExistsError("OCR cache entry already exists")
    subtitle = _read_limited(source_srt, MAX_SRT_BYTES).decode("utf-8").replace("\r\n", "\n").encode("utf-8")
    payload = result.as_dict()
    # Cache only reusable recognition data. A caller's source, output and
    # extracted images can disappear before the next cache hit. The loader
    # already binds artifacts to the current request, including for old entries.
    payload.pop("source_path")
    payload.pop("artifacts")
    for cue in payload["cues"]:
        cue.pop("image_path")
    payload["cache_schema"] = OCR_CACHE_SCHEMA
    payload["cache_key"] = metadata_path.stem
    metadata = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(metadata) > MAX_METADATA_BYTES:
        raise ValueError("OCR cache metadata exceeds size limit")
    managed.publish(cached_srt, subtitle)
    managed.publish(metadata_path, metadata)


def _read_limited(path: Path, maximum: int) -> bytes:
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > maximum:
            raise ValueError("OCR cache file exceeds size limit")
        data = stream.read(size + 1)
        if len(data) != size:
            raise ValueError("OCR cache file changed while reading")
        return data


def _warnings(values: Any) -> list[str]:
    if not isinstance(values, list) or not all(isinstance(w, str) for w in values):
        raise ValueError("Invalid OCR warnings")
    return values


def _cached_cue(item: dict[str, Any]) -> OcrCue:
    # Do not coerce booleans, numeric strings or nulls into apparently valid cues.
    position = item.get("position")
    if position is not None:
        if not isinstance(position, dict) or any(type(v) is not int for v in position.values()):
            raise ValueError("Invalid OCR position")
        position = OcrBoundingBox(**position)
        check_dimensions(position.width, position.height, "cached object")
    confidence = item.get("confidence")
    text = item["text"]
    if (any(type(item[k]) is not int for k in ("index", "presentation_index", "start_ms", "end_ms"))
            or not isinstance(text, str) or text != text.strip()
            or "\r" in text or (text and any(not line.strip() for line in text.split("\n")))
            or (not text) != (item["preprocessing_variant"] == "unresolved")
            or (not text) != ("ocr-empty" in _warnings(item["warnings"]))
            or (not text and confidence is not None) or not TRANSIENT_WARNINGS.isdisjoint(item["warnings"])
            or (confidence is not None and type(confidence) not in (int, float))
            or type(item["forced"]) is not bool or not isinstance(item["preprocessing_variant"], str)):
        raise ValueError("Invalid OCR cue")
    return OcrCue(
        item["index"], item["start_ms"], item["end_ms"], text, confidence, position, item["forced"],
        presentation_index=item["presentation_index"], preprocessing_variant=item["preprocessing_variant"], warnings=_warnings(item["warnings"]),
    )


def load_ocr_cache(
    request: OcrRequest,
    metadata_path: Path,
    cached_srt: Path,
    output_path: Path,
    *,
    source_sha256: str | None = None,
    runtime_version: str | None = None,
    language_model: str | None = None,
) -> OcrResult | None:
    if not metadata_path.is_file() or not cached_srt.is_file():
        return None
    from nyx_ai_translator.storage import ownership
    try:
        ownership.binding(metadata_path.parent.absolute())
        ownership.stamp(metadata_path.lstat())
        ownership.stamp(cached_srt.lstat())
        payload = json.loads(_read_limited(metadata_path, MAX_METADATA_BYTES).decode("utf-8"))
        if (not isinstance(payload, dict) or type(payload["cache_schema"]) is not int
                or payload["cache_schema"] != OCR_CACHE_SCHEMA or payload["cache_key"] != metadata_path.stem
                or cached_srt != metadata_path.with_suffix(".srt")
                or payload["language"] != request.language or payload["engine"] != "tesseract"
                or request.engine not in ("auto", "tesseract")
                or payload["source_sha256"] != (source_sha256 or sup_sha256(request.source_path))
                or not isinstance(payload["engine_version"], str) or not isinstance(payload["language_model"], str)
                or (runtime_version is not None and payload["engine_version"] != runtime_version)
                or (language_model is not None and payload["language_model"] != language_model)):
            return None
        items = payload["cues"]
        elapsed = payload["elapsed_seconds"]
        if (not isinstance(items, list) or not 0 < len(items) <= MAX_DISPLAY_SETS
                or type(payload["cue_count"]) is not int or payload["cue_count"] != len(items)
                or type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0
                or not all(isinstance(item, dict) for item in items)):
            return None
        cues = [_cached_cue(item) for item in items]
        omitted = payload["transparent_count"]
        tail = payload["missing_end"]
        if type(omitted) is not int or not 0 <= omitted <= MAX_DISPLAY_SETS - len(items) - int(tail is not None):
            return None
        previous = 0
        for item in items:
            if not previous < item["presentation_index"] <= len(items) + omitted:
                return None
            previous = item["presentation_index"]
        if tail is not None and (not isinstance(tail, list) or len(tail) != 2
                                 or any(type(v) is not int for v in tail)
                                 or tail[0] != len(items) + omitted + 1 or tail[1] < cues[-1].start_ms):
            return None
        data = _read_limited(cached_srt, MAX_SRT_BYTES)
        if serialize_ocr_srt(cues).encode("utf-8") != data:
            return None
        result = OcrResult(
            request, cues, payload["engine"], payload["engine_version"], payload["language_model"],
            payload["source_sha256"], elapsed, True, {"source_srt": output_path, "cache_metadata": metadata_path},
            _warnings(payload["warnings"]), (tail[0], tail[1]) if tail else None, omitted,
        )
        if (type(payload["unresolved_count"]) is not int or payload["unresolved_count"] != result.unresolved_count
                or not any(c.text for c in cues)):
            return None
    except (KeyError, TypeError, ValueError, OverflowError, OSError, RecursionError):
        return None
    # A broken destination will still be broken after another recognition pass.
    ownership.write_output(output_path, data)
    return result
