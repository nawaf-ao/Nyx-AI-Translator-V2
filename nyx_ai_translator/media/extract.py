"""Collision-safe embedded subtitle extraction and validation."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Callable

from nyx_ai_translator.media.probe import (
    codec_to_ext, select_subtitle_track, selection_explanation, source_matches, source_tracks,
)
from nyx_ai_translator.media.tools import find_executable, run_command
from nyx_ai_translator.models import SubtitleTrack, TrackSelection
from nyx_ai_translator.subtitles import checked_document
from nyx_ai_translator.subtitle_encoding import SubtitleEncodingError, embedded_encoding, read_subtitle_text
from nyx_ai_translator.diagnostics import record_event, record_exception

SUPPORTED_SUBTITLES = {".srt", ".ass", ".ssa", ".vtt", ".webvtt"}


def extraction_timeout_seconds(input_size_bytes: int) -> int:
    """Allow slow/network media to be scanned without making hangs unbounded."""
    minimum = 180
    maximum = 6 * 60 * 60
    assumed_bytes_per_second = 8 * 1024 * 1024
    size_budget = (max(0, input_size_bytes) + assumed_bytes_per_second - 1) // assumed_bytes_per_second
    return min(maximum, max(minimum, int(size_budget) + 60))

def prepare_track(extract, video, selected, workspace, cfg) -> tuple[Path, str]:
    choice = (cfg.get("_runtime") or {}).get("encoding_choice")
    options = {"choice": choice} if choice and choice != "auto" and selected.kind == "text" else {}
    path = extract(video, selected, workspace, **options)
    return path, embedded_encoding(path, choice) if options else "auto"


def validate_extracted_subtitle(path: Path, track: SubtitleTrack, *, choice: str | None = None) -> None:
    if not path.exists() or path.stat().st_size == 0:
        raise RuntimeError(f"extraction produced an empty or missing file: {path}")
    if track.kind == "text":
        if path.suffix.lower() not in SUPPORTED_SUBTITLES:
            raise RuntimeError(f"text subtitle extracted with unsupported extension: {path.suffix}")
        try:
            decision = read_subtitle_text(path, override=embedded_encoding(path, choice))
            doc = checked_document(decision, path.suffix)
        except SubtitleEncodingError:
            raise
        except Exception as exc:
            raise RuntimeError(f"extracted subtitle could not be parsed: {exc}") from exc
        if not doc.units:
            raise RuntimeError("extracted subtitle contains no useful text units")
    elif track.kind == "image" and path.suffix.lower() == ".idx":
        companion = path.with_suffix(".sub")
        if not companion.exists() or companion.stat().st_size == 0:
            raise RuntimeError("VobSub extraction requires a non-empty .idx/.sub pair")
    elif track.kind == "image" and path.suffix.lower() == ".sup":
        from nyx_ai_translator.ocr.pgs import PgsLimitError, validate_pgs_file
        try:
            validate_pgs_file(path)
        except PgsLimitError as exc:
            raise RuntimeError(str(exc)) from exc
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"extracted PGS subtitle could not be parsed: {exc}") from exc

def media_temp_stem(video: Path) -> str:
    """Return a stable path-specific name to prevent same-stem temp collisions."""
    identity = str(video.resolve()).casefold().encode("utf-8", errors="surrogatepass")
    return f"{video.stem}.{hashlib.sha256(identity).hexdigest()[:12]}"

def extract_embedded_subtitle(
    video: Path, track: SubtitleTrack, temp_dir: Path, *,
    choice: str | None = None,
    find_executable_func: Callable[[str], str | None] = find_executable,
    run_command_func: Callable[..., subprocess.CompletedProcess[str]] = run_command,
) -> Path:
    ext = codec_to_ext(track.codec)
    if not ext:
        raise RuntimeError(f"Unsupported embedded subtitle codec: {track.codec[:64]}")
    record_event(
        "media",
        "media.extraction.started",
        stage="media-extraction",
        status="started",
        format=ext,
        language=track.language or "und",
    )
    out = temp_dir / f"{media_temp_stem(video)}.track{track.subtitle_ordinal}{ext}"
    from contextlib import ExitStack
    from nyx_ai_translator.storage.ownership import producer
    with ExitStack() as stack:
        stack.enter_context(producer(out))
        if ext == ".idx":
            stack.enter_context(producer(out.with_suffix(".sub")))
        return _extract(video, track, out, find_executable_func, run_command_func, choice)


def _extract(video: Path, track: SubtitleTrack, out: Path,
             find_executable_func: Callable[[str], str | None],
             run_command_func: Callable[..., subprocess.CompletedProcess[str]], choice: str | None) -> Path:
    ext = out.suffix
    failures: list[str] = []
    timeout = extraction_timeout_seconds(video.stat().st_size)

    mkvextract = find_executable_func("mkvextract") if video.suffix.lower() == ".mkv" and track.matroska_track_id is not None else None
    if mkvextract:
        try:
            cp = run_command_func([mkvextract, "tracks", str(video), f"{track.matroska_track_id}:{out}"], timeout=timeout)
            if cp.returncode != 0:
                raise RuntimeError(f"mkvextract exited {cp.returncode}")
            validate_extracted_subtitle(out, track, choice=choice)
            record_event(
                "media",
                "media.extraction.completed",
                stage="media-extraction",
                status="completed",
                tool="mkvextract",
                format=ext,
                output_count=1,
            )
            return out
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            record_exception(
                "media",
                "media.extraction.method_failed",
                exc,
                stage="media-extraction",
                tool="mkvextract",
                format=ext,
            )
            failures.append("mkvextract timed out" if isinstance(exc, subprocess.TimeoutExpired) else f"mkvextract: {exc}")

    ffmpeg = find_executable_func("ffmpeg")
    if not ffmpeg:
        failures.append("ffmpeg: executable not found")
        failure = RuntimeError("All subtitle extraction methods failed. " + " | ".join(failures))
        record_exception(
            "media", "media.extraction.failed", failure,
            stage="media-extraction", tool="ffmpeg", component_ready=False,
            format=ext,
        )
        raise failure
    try:
        # Preserve the embedded stream's absolute presentation timestamps.
        # Without -copyts, FFmpeg normalizes a non-zero-start/subtitle-only
        # container to 00:00:00 and silently desynchronizes the rebuilt output.
        encoder = "srt" if track.codec.lower() in {"mov_text", "text"} else "copy"
        cp = run_command_func([ffmpeg, "-y", "-copyts", "-i", str(video), "-map",
                               f"0:{track.global_index}", "-c:s", encoder, str(out)], timeout=timeout)
        if cp.returncode != 0:
            raise RuntimeError(f"ffmpeg exited {cp.returncode} extracting stream {track.global_index} "
                               f"({track.codec[:64]}). Check the codec and file access.")
        validate_extracted_subtitle(out, track, choice=choice)
        record_event(
            "media",
            "media.extraction.completed",
            stage="media-extraction",
            status="completed",
            tool="ffmpeg",
            format=ext,
            output_count=1,
        )
        return out
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        record_exception(
            "media",
            "media.extraction.failed",
            exc,
            stage="media-extraction",
            tool="ffmpeg",
            format=ext,
        )
        failures.append("ffmpeg timed out" if isinstance(exc, subprocess.TimeoutExpired) else f"ffmpeg: {exc}")
        raise RuntimeError("All subtitle extraction methods failed. " + " | ".join(failures)) from exc

def choose_track(video: Path, tracks: list[SubtitleTrack], workspace: Path, source: str,
                 choice: str, preferred: list[str] | None, selector: Callable,
                 progress=None, trace=None) -> SubtitleTrack:
    if str(choice).lower() == "auto":
        selection = selector(video, source_tracks(tracks, source), workspace, preferred or ["eng", "en", "und"])
        explanation = selection_explanation(selection, source)
        if progress:
            progress(explanation)
        if trace is not None:
            trace["selection"] = {
                "confidence": selection.confidence, "explanation": explanation,
                "ranked": [{"subtitle_ordinal": item.track.subtitle_ordinal, "score": item.score,
                            "reasons": item.reasons} for item in selection.ranked],
            }
        selected = selection.selected
    else:
        number = int(str(choice))
        if number < 0 or number >= len(tracks):
            raise ValueError(f"track must be between 0 and {len(tracks) - 1}")
        selected = tracks[number]
        if not source_matches(selected, source):
            warning = (f"source-track-mismatch: using explicit track {number} ({selected.language[:16]}) "
                       f"with source {source[:24]}.")
            if progress:
                progress("Warning: " + warning)
            if trace is not None:
                trace["track_warning"] = warning
    if selected.kind == "unknown":
        raise RuntimeError(f"Unsupported embedded subtitle codec: {selected.codec[:64]}. "
                           "Choose another track or a supported external subtitle.")
    return selected


def auto_select_subtitle_track(
    video: Path,
    tracks: list[SubtitleTrack],
    temp_dir: Path,
    preferred_languages: list[str] | tuple[str, ...] | None = None,
    mode: str = "dialogue",
    *,
    extract_func: Callable[..., Path] = extract_embedded_subtitle,
    require_clear_choice: bool = False,
) -> TrackSelection:
    metadata = select_subtitle_track(tracks, preferred_languages, mode)
    if metadata.confidence == "high":
        return metadata
    samples: dict[int, Path] = {}
    for candidate in metadata.ranked[:3]:
        if candidate.track.kind != "text":
            continue
        try:
            samples[candidate.track.subtitle_ordinal] = extract_func(video, candidate.track, temp_dir / "selection-samples")
        except Exception:
            continue
    selection = select_subtitle_track(tracks, preferred_languages, mode, samples=samples)
    # When the CLI user didn't request auto, a partial comparison must not
    # turn a failed or unsampled candidate into a seemingly decisive winner.
    if require_clear_choice and (selection.confidence != "high" or len(samples) != len(selection.ranked)):
        choices = ", ".join(str(item.track.subtitle_ordinal) for item in selection.ranked[:12])
        raise ValueError(
            f"Ambiguous subtitle tracks ({choices}). Choose a zero-based subtitle number with --track N "
            "or use --track auto to accept automatic selection."
        )
    return selection
