"""Direct Tesseract TSV recognition with confidence-aware retry selection."""

from __future__ import annotations

import csv
import hashlib
import math
from copy import deepcopy
import io
import re
import subprocess
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable

from .components import InstalledComponent, TesseractRuntime
from .languages import OcrLanguage
from .render import PgsPreprocessedImage, RenderedPgsComposition, preprocessing_variants
from nyx_ai_translator.diagnostics import record_event, record_exception


class OcrRecognitionError(RuntimeError):
    """Raised when no Tesseract attempt produces a usable result."""


class OcrTimeout(OcrRecognitionError):
    """One attempt exceeded its deadline."""


class UnreadableCue(OcrRecognitionError):
    """No attempt yielded text. Keep failed attempts distinct from valid blanks."""

    def __init__(self, index: int, reasons: list[str]):
        self.reasons = reasons or ["ocr-empty"]
        super().__init__(f"all Tesseract attempts failed for cue {index} ({', '.join(self.reasons)})")


TRANSIENT_WARNINGS = frozenset({"ocr-timeout", "ocr-attempt-failed"})
OCR_RECOGNITION_VERSION = "nyx-tesseract-7"


@dataclass(frozen=True)
class TsvWord:
    text: str
    confidence: float
    block: int
    paragraph: int
    line: int
    word: int
    left: int
    top: int
    width: int
    height: int


@dataclass
class OcrAttempt:
    variant: str
    page_segmentation_mode: int
    text: str = ""
    mean_confidence: float | None = None
    min_confidence: float | None = None
    word_count: int = 0
    elapsed_seconds: float = 0.0
    score: float = float("-inf")
    error: str | None = None
    suspicious: list[str] = field(default_factory=list)


@dataclass
class TesseractCueResult:
    index: int
    start_ms: int
    end_ms: int | None
    text: str
    confidence: float
    min_confidence: float
    variant: str
    page_segmentation_mode: int
    elapsed_seconds: float
    attempts: list[OcrAttempt]
    position: Any
    forced: bool
    warnings: list[str] = field(default_factory=list)


def parse_tesseract_tsv(tsv: str) -> tuple[str, list[TsvWord]]:
    # Tesseract TSV is tab-delimited but its text field is not CSV-quoted.
    # A subtitle word beginning with a literal quote must not consume later
    # rows as a multiline quoted field.
    reader = csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
    required = {"level", "block_num", "par_num", "line_num", "word_num", "conf", "text"}
    if (not reader.fieldnames or not required.issubset(reader.fieldnames)
            or len(set(reader.fieldnames)) != len(reader.fieldnames)):
        raise OcrRecognitionError("Tesseract returned malformed TSV output")
    words: list[TsvWord] = []
    for row in reader:
        if None in row or None in row.values() or row["level"] not in {"1", "2", "3", "4", "5"}:
            raise OcrRecognitionError("Tesseract returned malformed TSV row")
        text = (row.get("text") or "").strip()
        if "\x00" in text or (text and row["level"] != "5"):
            raise OcrRecognitionError("Tesseract returned malformed TSV text")
        if row["level"] != "5":
            continue
        try:
            confidence = float(row.get("conf") or -1)
            word = TsvWord(
                text, confidence,
                int(row.get("block_num") or 0), int(row.get("par_num") or 0),
                int(row.get("line_num") or 0), int(row.get("word_num") or 0),
                int(row.get("left") or 0), int(row.get("top") or 0),
                int(row.get("width") or 0), int(row.get("height") or 0),
            )
        except (TypeError, ValueError):
            raise OcrRecognitionError("Tesseract TSV contains invalid numeric data") from None
        if not math.isfinite(confidence):
            raise OcrRecognitionError("Tesseract returned invalid word confidence")
        if not text:
            continue
        if not 0 <= confidence <= 100:
            raise OcrRecognitionError("Tesseract returned invalid word confidence")
        words.append(word)
    lines: dict[tuple[int, int, int], list[TsvWord]] = {}
    for word in words:
        lines.setdefault((word.block, word.paragraph, word.line), []).append(word)
    ordered_lines = []
    for key in sorted(lines):
        line_words = sorted(lines[key], key=lambda item: (item.word, item.left))
        ordered_lines.append(" ".join(item.text for item in line_words))
    return "\n".join(ordered_lines).strip(), words


def _confidence(words: list[TsvWord]) -> tuple[float, float]:
    if not words:
        return 0.0, 0.0
    weights = [max(1, len(re.sub(r"\W", "", word.text, flags=re.UNICODE))) for word in words]
    weighted = sum(word.confidence * weight for word, weight in zip(words, weights)) / sum(weights)
    return weighted, min(word.confidence for word in words)


def suspicious_ocr_text(text: str) -> list[str]:
    warnings: list[str] = []
    if not text.strip():
        warnings.append("empty")
    if not any(character.isalpha() for character in text):
        warnings.append("no-letters")
    else:
        for line in (value.strip() for value in text.splitlines()):
            if not line:
                continue
            compact = [character for character in line if not character.isspace()]
            letters = sum(character.isalpha() for character in compact)
            if letters == 0:
                warnings.append("no-letter-line")
                break
            if letters == 1 and len(compact) >= 4 and letters / len(compact) < 0.35:
                warnings.append("symbol-heavy-line")
                break
    if "�" in text:
        warnings.append("replacement-character")
    if re.search(r"(?:^|\s)\|(?:\s|$)", text):
        warnings.append("standalone-pipe")
    if "™" in text:
        warnings.append("unexpected-symbol")
    if re.search(r"\b[A-Za-z]{2,}!\s+[a-z]", text):
        warnings.append("mid-sentence-exclamation")
    if re.search(r"(.)\1{5,}", text):
        warnings.append("repeated-character")
    return warnings


def _png_bytes(image: Any) -> bytes:
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def run_tesseract_tsv(
    image: Any,
    runtime: TesseractRuntime,
    model: InstalledComponent,
    language: OcrLanguage,
    *,
    page_segmentation_mode: int,
    timeout_seconds: float,
    runner: Callable[..., Any] = subprocess.run,
) -> tuple[str, list[TsvWord], float]:
    command = [
        str(runtime.executable), "stdin", "stdout",
        "--tessdata-dir", str(model.path.parent),
        "-l", language.tesseract_code,
        "--oem", "1", "--psm", str(page_segmentation_mode),
        "-c", "tessedit_create_tsv=1",
    ]
    started = time.perf_counter()
    record_event(
        "ocr",
        "ocr.tesseract.started",
        stage="ocr-recognition",
        status="started",
        tool="tesseract",
        language=language.display_name,
        attempt=page_segmentation_mode,
    )
    try:
        completed = runner(
            command, input=_png_bytes(image), capture_output=True,
            timeout=timeout_seconds, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        failure: OcrRecognitionError = OcrTimeout(f"Tesseract timed out after {timeout_seconds:g} seconds")
        record_exception(
            "ocr", "ocr.tesseract.failed", failure,
            stage="ocr-recognition", tool="tesseract",
            language=language.display_name, attempt=page_segmentation_mode,
        )
        raise failure from exc
    elapsed = time.perf_counter() - started
    if completed.returncode != 0:
        failure = OcrRecognitionError(f"Tesseract exited with code {completed.returncode}")
        record_exception(
            "ocr", "ocr.tesseract.failed", failure,
            stage="ocr-recognition", tool="tesseract",
            language=language.display_name, attempt=page_segmentation_mode,
            exit_code=completed.returncode,
        )
        raise failure
    try:
        stdout = completed.stdout or ""
        text, words = parse_tesseract_tsv(stdout.decode("utf-8") if isinstance(stdout, bytes) else stdout)
    except (UnicodeError, csv.Error):
        raise OcrRecognitionError("Tesseract returned malformed UTF-8 TSV") from None
    record_event(
        "ocr",
        "ocr.tesseract.completed",
        stage="ocr-recognition",
        status="completed",
        tool="tesseract",
        language=language.display_name,
        attempt=page_segmentation_mode,
        cue_count=1,
        output_count=len(words),
        duration_ms=int(elapsed * 1000),
    )
    return text, words, elapsed


def _attempt_plan(
    variants: tuple[PgsPreprocessedImage, ...],
    rendered: RenderedPgsComposition,
) -> list[tuple[PgsPreprocessedImage, int]]:
    by_name = {variant.variant: variant for variant in variants}
    # Always compare the color and alpha-binary renderings. High-confidence
    # color OCR can still omit or corrupt an entire dialogue line; the binary
    # attempt is cheap independent evidence before early acceptance.
    plan = [(by_name[name], 6) for name in ("color-dark", "alpha-binary", "grayscale-dark") if name in by_name]
    # PSM 7 is a valuable fallback for geometrically single-line subtitle cues.
    if rendered.image.width >= rendered.image.height * 4:
        plan.extend((by_name[name], 7) for name in ("color-dark", "grayscale-dark") if name in by_name)
    return plan


def recognize_rendered_cue(
    rendered: RenderedPgsComposition,
    runtime: TesseractRuntime,
    model: InstalledComponent,
    language: OcrLanguage,
    *,
    confidence_threshold: float = 70.0,
    timeout_seconds: float = 20.0,
    runner: Callable[..., Any] = subprocess.run,
) -> TesseractCueResult:
    attempts: list[OcrAttempt] = []
    failures: list[str] = []
    total_elapsed = 0.0
    variants = preprocessing_variants(rendered)
    def candidates():
        yield from _attempt_plan(variants, rendered)
        # Arabic's connected script can be discarded as a non-text component.
        # Raw-line recognition must not override any normal reading or mask a
        # runtime failure. Trim transparent padding, not subtitle strokes.
        if language.tesseract_code != "ara" or any(a.text or a.error for a in attempts):
            return
        from PIL import ImageOps

        alpha = rendered.image.convert("RGBA").getchannel("A")
        bounds = alpha.getbbox()
        if not bounds:
            return
        ink = alpha.crop(bounds)
        if ink.height < 6 or ink.width < 4 * ink.height or ink.getextrema()[0] == ink.getextrema()[1]:
            return
        mask = ImageOps.expand(ImageOps.invert(ink), border=10, fill=255)
        yield PgsPreprocessedImage("alpha-raw-line", mask, 1), 13

    for attempt_index, (variant, psm) in enumerate(candidates()):
        attempt = OcrAttempt(variant.variant, psm)
        try:
            text, words, elapsed = run_tesseract_tsv(
                variant.image, runtime, model, language,
                page_segmentation_mode=psm, timeout_seconds=timeout_seconds,
                runner=runner,
            )
            mean_confidence, min_confidence = _confidence(words)
            suspicious = suspicious_ocr_text(text)
            attempt.text = text
            attempt.mean_confidence = mean_confidence
            attempt.min_confidence = min_confidence
            attempt.word_count = len(words)
            attempt.elapsed_seconds = elapsed
            attempt.suspicious = suspicious
            warning_penalty = sum(30 if warning == "unexpected-symbol" else 12 for warning in suspicious)
            attempt.score = mean_confidence - warning_penalty + min(8, len(text) / 20)
            total_elapsed += elapsed
        except OcrRecognitionError as exc:
            attempt.error = str(exc)
            reason = "ocr-timeout" if isinstance(exc, OcrTimeout) else "ocr-attempt-failed"
            if reason not in failures:
                failures.append(reason)
        attempts.append(attempt)
        # Do not let the geometrically-wide PSM 7 fallback flatten a dialogue
        # cue after the base variants have already recovered multiple lines.
        # Repairable glyph warnings (notably English I rendered as |) are not
        # evidence that the cue is actually single-line.
        if attempt_index >= 2 and any("\n" in value.text for value in attempts if value.error is None):
            break
        if (
            attempt_index >= 1
            and attempt.error is None
            and attempt.text
            and not attempt.suspicious
            and (attempt.mean_confidence or 0) >= confidence_threshold
        ):
            break

    usable = [attempt for attempt in attempts if attempt.error is None and attempt.text]
    if not usable:
        raise UnreadableCue(rendered.index, failures)
    best = max(usable, key=lambda attempt: (attempt.score, attempt.mean_confidence or 0, len(attempt.text)))
    warnings = list(best.suspicious)
    lengths = {tuple(len(line.split()) for line in a.text.splitlines() if line.strip())
               for a in usable if (a.mean_confidence or 0) >= confidence_threshold}
    if len(lengths) > 1:
        warnings.append("attempt-disagreement")
    warnings.extend(failures)
    if best.variant == "alpha-raw-line":
        warnings.append("check-raw-line-recovery")
    if (best.mean_confidence or 0) < confidence_threshold:
        warnings.append(f"low-confidence:{best.mean_confidence or 0:.1f}")
    if best.min_confidence is not None and best.min_confidence < 40:
        warnings.append(f"low-word-confidence:{best.min_confidence:.1f}")
    return TesseractCueResult(
        rendered.index, rendered.start_ms, rendered.end_ms, best.text,
        best.mean_confidence or 0.0, best.min_confidence or 0.0,
        best.variant, best.page_segmentation_mode, total_elapsed,
        attempts, rendered.position, rendered.forced, warnings,
    )


def recognize_rendered_cues(
    rendered_cues: Iterable[RenderedPgsComposition],
    runtime: TesseractRuntime,
    model: InstalledComponent,
    language: OcrLanguage,
    *,
    confidence_threshold: float = 70.0,
    timeout_seconds: float = 20.0,
    progress: Callable[[str], None] | None = None,
) -> list[TesseractCueResult]:
    results: list[TesseractCueResult] = []
    # One invocation has a fixed model, language, threshold and attempt plan.
    seen: dict[bytes, TesseractCueResult] = {}
    for rendered in rendered_cues:
        image = rendered.image
        digest = hashlib.sha256(f"{image.mode}:{image.size}:".encode())
        digest.update(image.tobytes())
        key = digest.digest()
        if "outside-canvas" in rendered.warnings:
            result = TesseractCueResult(
                rendered.index, rendered.start_ms, rendered.end_ms, "", 0, 0, "unresolved",
                0, 0, [], rendered.position, rendered.forced, ["ocr-empty"],
            )
        elif key in seen:
            prior = seen[key]
            result = replace(
                prior, index=rendered.index, start_ms=rendered.start_ms, end_ms=rendered.end_ms,
                position=rendered.position, forced=rendered.forced, elapsed_seconds=0,
                warnings=prior.warnings.copy(), attempts=deepcopy(prior.attempts),
            )
        else:
            try:
                result = recognize_rendered_cue(
                    rendered, runtime, model, language,
                    confidence_threshold=confidence_threshold, timeout_seconds=timeout_seconds,
                )
            except UnreadableCue as exc:
                if results and not results[-1].text and TRANSIENT_WARNINGS.intersection(results[-1].warnings):
                    if "ocr-attempt-failed" in exc.reasons:
                        raise OcrRecognitionError("Repeated OCR failures. Check Tesseract and the language model.") from exc
                    if "ocr-timeout" in exc.reasons:
                        raise OcrTimeout("Repeated OCR timeouts. Increase the cue timeout and retry.") from exc
                result = TesseractCueResult(
                    rendered.index, rendered.start_ms, rendered.end_ms, "", 0, 0, "unresolved",
                    0, 0, [], rendered.position, rendered.forced, exc.reasons,
                )
            if TRANSIENT_WARNINGS.isdisjoint(result.warnings):
                if len(seen) >= 256:
                    seen.pop(next(iter(seen)))
                seen[key] = result
        # Only recognition belongs to the pixel key. Geometry and palette findings are per display.
        if rendered.warnings:
            result = replace(result, warnings=[*result.warnings, *rendered.warnings])
        results.append(result)
        if progress:
            progress(f"OCR cue {rendered.index}: {result.confidence:.1f}% ({result.variant})")
    if not any(r.text for r in results):
        raise OcrRecognitionError("No readable OCR cues. Check the selected language, track and timeout.")
    return results
