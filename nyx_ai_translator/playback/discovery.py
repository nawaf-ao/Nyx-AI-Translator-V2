"""Bounded embedded and sidecar subtitle discovery."""

from __future__ import annotations

import hashlib
import heapq
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from nyx_ai_translator.languages import LANGUAGE_ALIASES, normalize_language
from nyx_ai_translator.media.folder_sources import SDH_TOKENS as SDH_MARKERS, content_language
from nyx_ai_translator.media.probe import codec_to_ext, ffprobe_subtitle_tracks, score_subtitle_track, usable
from nyx_ai_translator.models import SubtitleTrack
from nyx_ai_translator.playback.contracts import SubtitleCandidate
from nyx_ai_translator.subtitle_encoding import SubtitleEncodingUncertain, read_subtitle_text
from nyx_ai_translator.subtitles import checked_document


TEXT_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".vtt", ".webvtt"})
IMAGE_EXTENSIONS = frozenset({".sup"})
SIDECAR_EXTENSIONS = TEXT_EXTENSIONS | IMAGE_EXTENSIONS
MAX_SIBLINGS_SCANNED = 2000
SIDE_SUFFIX_RE = re.compile(r"[._\-\s]+")
FORCED_MARKERS = frozenset({"forced", "force"})
LANGUAGE_LABELS = {
    "ar": "Arabic", "en": "English", "fr": "French", "de": "German",
    "es": "Spanish", "it": "Italian", "pt": "Portuguese", "ja": "Japanese",
    "ko": "Korean", "zh": "Chinese", "ru": "Russian", "tr": "Turkish",
    "fa": "Persian", "he": "Hebrew", "hi": "Hindi", "auto": "Unknown",
}


@dataclass(frozen=True)
class DiscoveryResult:
    candidates: list[SubtitleCandidate]
    recommended_id: str | None
    confidence: str
    explanation: str

    def public(self) -> dict[str, object]:
        return {
            "recommended_id": self.recommended_id,
            "confidence": self.confidence,
            "explanation": self.explanation,
            "tracks": [candidate.public() for candidate in self.candidates],
        }


def _opaque_id(prefix: str, identity: str) -> str:
    digest = hashlib.sha256(identity.encode("utf-8", errors="surrogatepass")).hexdigest()[:16]
    return f"{prefix}-{digest}"


def _language_label(language: str) -> str:
    return LANGUAGE_LABELS.get(language, language.upper() if language != "auto" else "Unknown")


def _filename_tokens(media: Path, subtitle: Path) -> list[str]:
    media_stem = media.stem.casefold()
    sub_stem = subtitle.stem.casefold()
    suffix = sub_stem[len(media_stem):] if sub_stem.startswith(media_stem) else sub_stem
    return [token for token in SIDE_SUFFIX_RE.split(suffix.strip("._- ")) if token]


def _infer_language(tokens: list[str]) -> str:
    for token in tokens:
        folded = token.casefold()
        if folded in SDH_MARKERS or folded in FORCED_MARKERS:
            continue
        normalized = normalize_language(token)
        known = folded in LANGUAGE_ALIASES or normalized in LANGUAGE_ALIASES.values()
        if known and normalized != "auto":
            return normalized
    return "auto"


def _sidecar_match_score(media: Path, subtitle: Path) -> tuple[int, list[str]] | None:
    media_stem = media.stem.casefold()
    sub_stem = subtitle.stem.casefold()
    if sub_stem == media_stem:
        return 120, ["exact media stem"]
    if sub_stem.startswith(media_stem):
        remainder = sub_stem[len(media_stem):]
        if remainder and remainder[0] in ".-_ ":
            return 100, ["media stem plus subtitle suffix"]
    return None


def _parseable(path: Path, check_hindi: bool) -> tuple[str, str, bool]:
    try:
        document = checked_document(read_subtitle_text(path), path.suffix)
        if not document.units:
            return "malformed", "subtitle contains no editable text cues", False
        return "ready", f"{len(document.units)} text cues", check_hindi and content_language(document.units) == "hi"
    except SubtitleEncodingUncertain as exc:
        return "encoding-uncertain", exc.choice_message, False
    except (OSError, UnicodeError, ValueError) as exc:
        return "malformed", str(exc), False


def _sidecar_candidate(
    media: Path, path: Path, preferred_languages: set[str], *, origin: str = "sidecar",
) -> SubtitleCandidate | None:
    suffix = path.suffix.casefold()
    if suffix not in SIDECAR_EXTENSIONS:
        return None
    match = _sidecar_match_score(media, path) if origin == "sidecar" else (90, ["manually selected"])
    if match is None:
        return None
    score, reasons = match
    tokens = _filename_tokens(media, path)
    language = _infer_language(tokens)
    forced = any(token in FORCED_MARKERS for token in tokens)
    kind = "image" if suffix in IMAGE_EXTENSIONS else "text"
    editable = False
    state = "needs-ocr" if kind == "image" else "ready"
    hindi = False
    if kind == "text":
        state, detail, hindi = _parseable(path, language == "auto" and "hi" in tokens)
        if hindi:
            language = "hi"
        reasons.append(detail)
        editable = state == "ready"
        score += 30 if editable else -100
    hearing_impaired = any(token in SDH_MARKERS and (token != "hi" or not hindi) for token in tokens)
    if language in preferred_languages:
        score += 40
        reasons.append("preferred language")
    if "reviewed" in tokens:
        score += 15
        reasons.append("reviewed output")
    if forced:
        score -= 25
        reasons.append("forced track")
    if hearing_impaired:
        score -= 10
        reasons.append("SDH/CC track")
    title_tokens = [
        token for token in tokens
        if token.casefold() not in LANGUAGE_ALIASES
        and token.casefold() not in FORCED_MARKERS | SDH_MARKERS | {"reviewed", "ocr"}
        and not re.fullmatch(r"[a-zA-Z]{2}", token)
    ]
    title = " ".join(title_tokens).strip()
    return SubtitleCandidate(
        id=_opaque_id(origin, str(path.resolve()).casefold()),
        origin=origin,
        source_ref=_opaque_id("file", str(path.resolve()).casefold()),
        language=language,
        language_label=_language_label(language),
        title=title,
        codec=suffix.lstrip("."),
        format=suffix.lstrip("."),
        kind=kind,
        forced=forced,
        hearing_impaired=hearing_impaired,
        editable=editable,
        needs_ocr=kind == "image",
        state=state,
        recommended_score=score,
        reasons=reasons,
        path=path.resolve(),
    )


def _embedded_candidate(
    media: Path, track: SubtitleTrack, preferred: list[str] | None,
) -> SubtitleCandidate:
    score = score_subtitle_track(track, preferred)
    language = normalize_language(track.language)
    title_fold = track.title.casefold().replace("-", "")
    hearing_impaired = bool(
        track.dispositions.get("hearing_impaired")
        or any(marker in title_fold for marker in ("sdh", "hearingimpaired"))
    )
    extension = codec_to_ext(track.codec)
    return SubtitleCandidate(
        id=_opaque_id(
            "embedded",
            f"{media.resolve()}\0{track.subtitle_ordinal}\0{track.global_index}",
        ),
        origin="embedded",
        source_ref=f"stream-{track.subtitle_ordinal}",
        language=language,
        language_label=_language_label(language),
        title=track.title,
        codec=track.codec,
        format=extension.lstrip("."),
        kind=track.kind,
        default=track.default,
        forced=track.forced,
        hearing_impaired=hearing_impaired,
        editable=track.kind == "text",
        needs_ocr=track.kind == "image" and usable(track),
        state="ready" if track.kind == "text" else "needs-ocr" if usable(track) else "unsupported",
        recommended_score=score.score + 5,
        reasons=list(score.reasons) + ["embedded track"],
        track=track,
    )


def _ignored_sidecar(path: Path) -> bool:
    name = path.name.casefold()
    return (
        name.startswith("~")
        or name.endswith((".partial", ".tmp", ".bak"))
        or any(marker in name for marker in (".partial.", ".tmp.", ".bak."))
        or ".nyx-run" in name
        or path.is_symlink()
    )


def discover_subtitles(
    media: Path,
    preferred_languages: list[str] | None = None,
    *,
    probe_func: Callable[[Path], list[SubtitleTrack]] = ffprobe_subtitle_tracks,
) -> DiscoveryResult:
    media = media.expanduser().resolve()
    if not media.is_file():
        raise ValueError("select an existing local media file")
    preferred = {normalize_language(item) for item in (preferred_languages or [])}
    candidates = [
        _embedded_candidate(media, track, preferred_languages)
        for track in probe_func(media)
    ]
    seen_files: set[tuple[int, int]] = set()
    siblings = heapq.nsmallest(
        MAX_SIBLINGS_SCANNED,
        media.parent.iterdir(),
        key=lambda item: item.name.casefold(),
    )
    for path in siblings:
        if not path.is_file() or path.suffix.casefold() not in SIDECAR_EXTENSIONS or _ignored_sidecar(path):
            continue
        try:
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino)
        except OSError:
            continue
        if identity in seen_files:
            continue
        candidate = _sidecar_candidate(media, path, preferred)
        if candidate is not None:
            seen_files.add(identity)
            candidates.append(candidate)
    def modified(item: SubtitleCandidate) -> float:
        try:
            return item.path.stat().st_mtime if item.path is not None else 0.0
        except OSError:
            return 0.0

    # Equal scores (E07.ar.reviewed.ass and E07.ar.reviewed-2.ass): the most recently saved file comes first,
    # so Live Review reopens the latest reviewed copy.
    candidates.sort(
        key=lambda item: (
            item.state == "ready", item.editable, item.state == "needs-ocr", item.recommended_score,
            item.origin == "sidecar", modified(item), item.id,
        ),
        reverse=True,
    )
    recommended = candidates[0] if candidates and candidates[0].state in {"ready", "needs-ocr"} else None
    gap = (
        recommended.recommended_score - candidates[1].recommended_score
        if recommended and len(candidates) > 1 else 999
    )
    confidence = "high" if gap >= 40 else "medium" if gap >= 15 else "low"
    explanation = (
        f"Recommended {recommended.language_label} {recommended.origin} track: "
        + "; ".join(recommended.reasons)
        if recommended else "No embedded or matching sidecar subtitles were found."
    )
    return DiscoveryResult(candidates, recommended.id if recommended else None, confidence, explanation)


def manual_candidate(media: Path, subtitle: Path, preferred_languages: list[str] | None = None) -> SubtitleCandidate:
    media = media.expanduser().resolve()
    subtitle = subtitle.expanduser().resolve()
    if not subtitle.is_file():
        raise ValueError("selected subtitle does not exist")
    candidate = _sidecar_candidate(
        media, subtitle, {normalize_language(item) for item in (preferred_languages or [])}, origin="manual",
    )
    if candidate is None:
        raise ValueError("manual subtitle must be SRT, ASS, SSA, VTT, WebVTT, or PGS SUP")
    return candidate
