"""End-to-end native PGS OCR orchestration before translation."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from . import managed
from .components import ensure_tesseract_runtime, resolve_language_model
from .config import default_component_dir
from .cache import cache_identity, cache_paths, load_ocr_cache, ocr_cache_key, save_ocr_cache
from .languages import resolve_ocr_language
from .models import OcrRequest, OcrResult
from .pgs import ocr_timeline, sup_sha256
from .reconstruct import ocr_results_to_cues, write_ocr_srt
from .render import iter_rendered_presentations
from .tesseract import TRANSIENT_WARNINGS, recognize_rendered_cues
from nyx_ai_translator.diagnostics import record_event, record_exception
from nyx_ai_translator.storage.leases import lease


def native_ocr_srt_path(output_base: Path, language_code: str) -> Path:
    return output_base.with_name(f"{output_base.stem}.ocr.{language_code}.srt")


def _run_native_pgs_ocr_impl(
    source_sup: Path,
    output_base: Path,
    track: Any,
    ocr_config: dict[str, Any],
    *,
    progress: Callable[[str], None] | None = None,
) -> OcrResult:
    started = time.perf_counter()
    language = resolve_ocr_language(ocr_config.get("language", "auto"), getattr(track, "language", "und"))
    components_dir = Path(ocr_config["components_dir"]).expanduser()
    allow_download = ocr_config.get("allow_download") is True
    runtime = ensure_tesseract_runtime(
        components_dir,
        allow_download=allow_download,
        allow_install=ocr_config.get("install_confirmed") is True,
    )
    model = resolve_language_model(
        language, components_dir, runtime,
        allow_download=allow_download,
    )
    if progress:
        progress(f"OCR runtime: {runtime.version}; language model: {language.tesseract_code}")
    source_hash = sup_sha256(source_sup)
    output_path = native_ocr_srt_path(output_base, language.code)
    request = OcrRequest(
        source_sup, language.tesseract_code, "tesseract", track,
        output_path=output_path, work_dir=output_path.parent,
        keep_intermediate=bool(ocr_config.get("keep_intermediate", True)),
    )
    identity = cache_identity(
        source_sha256=source_hash, track=track, runtime_version=runtime.version,
        model_sha256=model.sha256, language=language.tesseract_code,
        confidence_threshold=float(ocr_config.get("confidence_threshold", 70.0)),
    )
    key = ocr_cache_key(identity)
    legacy = cache_paths(components_dir, key)
    with managed.serialize(managed.resource(components_dir, "cache") / key, "cache"):
        candidates = [legacy]
        if components_dir != default_component_dir():
            # Read-only lookup follows the same binding checks as legacy storage.
            # Only cache_folder and cleanup need local ownership records.
            current = managed.resource(components_dir, "cache") / "pgs" / key[:2]
            candidates.insert(0, (current / f"{key}.json", current / f"{key}.srt"))
        for entry in candidates[0]:
            managed.reconcile(entry)
        for metadata, text in candidates:
            cached = load_ocr_cache(
                request, metadata, text, output_path, source_sha256=source_hash,
                runtime_version=runtime.version, language_model=model.spec.name,
            )
            if cached is not None:
                cached.artifacts["language_model"] = model.path
                if progress:
                    progress(f"OCR cache hit: {output_path} ({len(cached.cues)} cues)")
                return cached

        presentations, tail = ocr_timeline(source_sup, source_hash)
        omitted = 0

        def transparent(index: int) -> None:
            nonlocal omitted
            omitted += 1
            if progress:
                progress(f"OCR cue {index}: transparent")

        recognized = recognize_rendered_cues(
            iter_rendered_presentations(presentations, on_transparent=transparent), runtime, model, language,
            confidence_threshold=float(ocr_config.get("confidence_threshold", 70.0)),
            timeout_seconds=float(ocr_config.get("cue_timeout_seconds", 20.0)),
            progress=progress,
        )
        cues, repairs = ocr_results_to_cues(recognized, language.tesseract_code)
        if progress:
            if tail is not None:
                progress(f"OCR cue {tail.index}: missing end time")
            progress("Preparing OCR subtitle")
        write_ocr_srt(cues, output_path)
        result = OcrResult(
            request, cues, "tesseract", runtime.version, model.spec.name,
            source_sha256=source_hash,
            missing_end=(tail.index, tail.start_ms) if tail else None, transparent_count=omitted,
            elapsed_seconds=time.perf_counter() - started,
            artifacts={"source_srt": output_path, "language_model": model.path},
            warnings=[f"cue-{index}:{repair}" for index, values in repairs.items() for repair in values],
        )
        if any(not TRANSIENT_WARNINGS.isdisjoint(cue.warnings) for cue in cues):
            return result
        if progress:
            progress("Preparing OCR cache")
        try:
            destination = managed.cache_folder(components_dir, key)
            metadata_path, cached_srt = destination / f"{key}.json", destination / f"{key}.srt"
            save_ocr_cache(result, output_path, metadata_path, cached_srt)
            result.artifacts["cache_metadata"] = metadata_path
        except (OSError, ValueError):
            # An occupied entry or unavailable cache cannot invalidate recognition.
            result.warnings.append("OCR cache was not updated.")
        if progress:
            progress(
                f"Saved OCR source subtitle: {output_path} "
                f"({len(cues)} cues, {result.elapsed_seconds:.2f}s)"
            )
        return result


def run_native_pgs_ocr(
    source_sup: Path,
    output_base: Path,
    track: Any,
    ocr_config: dict[str, Any],
    *,
    progress: Callable[[str], None] | None = None,
) -> OcrResult:
    """Run native PGS OCR with one correlated content-free stage envelope."""
    requested_language = str(ocr_config.get("language", "auto") or "auto")
    record_event(
        "ocr",
        "ocr.pipeline.started",
        stage="ocr",
        status="started",
        language=requested_language,
        format=source_sup.suffix.casefold(),
    )
    started = time.perf_counter()
    try:
        root = Path(ocr_config.get("components_dir") or default_component_dir())
        with managed.policy(ocr_config), lease(managed.resource(root, "cache")):
            result = _run_native_pgs_ocr_impl(
                source_sup, output_base, track, ocr_config, progress=progress,
            )
    except Exception as exc:
        record_exception(
            "ocr",
            "ocr.pipeline.failed",
            exc,
            stage="ocr",
            language=requested_language,
            format=source_sup.suffix.casefold(),
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        raise
    record_event(
        "ocr",
        "ocr.pipeline.completed",
        stage="ocr",
        status="completed",
        language=result.request.language,
        format=source_sup.suffix.casefold(),
        cue_count=len(result.cues),
        warning_count=len(result.warnings),
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    return result


class OcrReviewRequired(ValueError):
    def __init__(self, message: str, review_path: Path | None) -> None:
        super().__init__(message)
        self.review_path = review_path


def prepare_translation_ocr(
    extracted: Path, base: Path, workspace: Path, track: Any,
    settings: dict[str, Any], review_csv: bool | Path,
    progress: Callable[[str], None] | None, trace: dict[str, Any] | None,
) -> Path:
    from nyx_ai_translator.core import _check_review_path, _retain_ocr_source

    def report(message: str) -> None:
        if progress and str(workspace) not in message:
            progress(message)

    result = run_native_pgs_ocr(
        extracted, workspace / base.name, track, settings, progress=report if progress else None,
    )
    working = result.artifacts.pop("source_srt")
    if working.parent != workspace or working.is_symlink() or not working.is_file():
        raise ValueError("OCR must produce a private working subtitle")
    count = getattr(result, "unresolved_count", 0)
    # Retention checks every actual candidate, including numbered review copies.
    if not count and settings.get("keep_intermediate", True) is not True:
        _check_review_path(review_csv, base.with_name(working.name))
    if settings.get("keep_intermediate", True) is True:
        if progress:
            progress("Preparing retained OCR subtitle")
        retained = _retain_ocr_source(working, base, review_csv, review_only=bool(count))
        result.artifacts["source_srt"] = retained
        if progress:
            progress(f"Saved OCR review copy: {retained}" if count else f"Saved OCR source subtitle: {retained}")
    if trace is not None:
        details = result.as_dict()
        if extracted != base:
            details.pop("source_path", None)
        details["artifacts"] = {
            key: str(value) for key, value in result.artifacts.items()
            if value.is_file() and not value.resolve().is_relative_to(workspace)
        }
        for cue in details.get("cues", []):
            cue.pop("image_path", None)
        trace["ocr"] = details
    if count:
        ids = [str(c.index) for c in result.cues if not c.text]
        message = f"OCR review required ({count} unresolved). "
        if ids:
            message += "Fill blank cues " + ", ".join(ids[:20]) + ("…" if len(ids) > 20 else "") + ". "
        if result.missing_end:
            index, start = result.missing_end
            message += f"Add presentation {index} at {start} ms manually with its missing end time. "
        if any("ocr-timeout" in c.warnings for c in result.cues):
            message += "For timeouts, increase the cue timeout and retry. "
        if any("ocr-attempt-failed" in c.warnings for c in result.cues):
            message += "Check Tesseract and the language model before retrying. "
        if "source_srt" in result.artifacts:
            message += f"Correct and select the review copy for translation: {result.artifacts['source_srt']}"
        else:
            message += "Enable Keep OCR intermediate (--keep-ocr-intermediate) and rerun to get an editable copy."
        raise OcrReviewRequired(message, result.artifacts.get("source_srt"))
    return working
