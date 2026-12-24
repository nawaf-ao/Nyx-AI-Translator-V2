"""Embedded subtitle probing, scoring, and selection."""

from __future__ import annotations

from dataclasses import replace
import json
import re
import subprocess
from pathlib import Path
from typing import Callable

from nyx_ai_translator.media.tools import MissingFFprobe, find_executable, run_command
from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.models import IMAGE_CODECS, TEXT_CODECS, SourceTrackMismatch, SubtitleTrack, TrackScore, TrackSelection
from nyx_ai_translator.subtitles import parse_subtitle_text
from nyx_ai_translator.subtitle_encoding import read_subtitle_text
from nyx_ai_translator.diagnostics import record_event, record_exception

def _matroska_subtitles(video: Path, find, run) -> list[dict]:
    try:
        if video.suffix.lower() != ".mkv" or not (tool := find("mkvmerge")):
            return []
        cp = run([tool, "-J", str(video)], timeout=120)
        if cp.returncode:
            return []
        tracks = json.loads(cp.stdout)["tracks"]
        if not isinstance(tracks, list) or not all(isinstance(t, dict) for t in tracks):
            return []
        return [t for t in tracks if t.get("type") == "subtitles"]
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return []


def matroska_subtitle_track_ids(
    video: Path, *,
    find_executable_func: Callable[[str], str | None] = find_executable,
    run_command_func: Callable[..., subprocess.CompletedProcess[str]] = run_command,
) -> list[int]:
    """Container inventory only. Ordinals alone cannot link it to FFprobe."""
    return [t["id"] for t in _matroska_subtitles(video, find_executable_func, run_command_func)
            if type(t.get("id")) is int]


_MKV_CODECS = {
    "S_TEXT/UTF8": "subrip", "S_TEXT/ASS": "ass", "S_TEXT/SSA": "ssa",
    "S_TEXT/WEBVTT": "webvtt", "S_HDMV/PGS": "hdmv_pgs_subtitle", "S_VOBSUB": "dvd_subtitle",
}


def _mapped_tracks(tracks: list[SubtitleTrack], inventory: list[dict]) -> list[SubtitleTrack]:
    if len(inventory) != len(tracks):
        return tracks
    ids: set[int] = set()
    seen: set[tuple[str, str]] = set()
    mapped = []
    for track, item in zip(tracks, inventory):
        props, number = item.get("properties"), item.get("id")
        if not isinstance(props, dict) or type(number) is not int or number < 0 or number in ids:
            return tracks
        codec = _MKV_CODECS.get(str(props.get("codec_id")))
        language = props.get("language")
        if not codec or codec != track.codec.lower() or not isinstance(language, str) or not language:
            return tracks
        key = (codec, normalize_language(language))
        if key in seen or key[1] != normalize_language(track.language):
            return tracks
        ids.add(number)
        seen.add(key)
        mapped.append(replace(track, matroska_track_id=number))
    return mapped


def ffprobe_subtitle_tracks(
    video: Path, *,
    find_executable_func: Callable[[str], str | None] = find_executable,
    run_command_func: Callable[..., subprocess.CompletedProcess[str]] = run_command,
) -> list[SubtitleTrack]:
    record_event(
        "media",
        "media.probe.started",
        stage="media-probe",
        status="started",
        tool="ffprobe",
        format=video.suffix.casefold(),
    )
    ffprobe = find_executable_func("ffprobe")
    if not ffprobe:
        exc: RuntimeError = MissingFFprobe("ffprobe not found")
        record_exception(
            "media", "media.probe.failed", exc,
            stage="media-probe", tool="ffprobe", component_ready=False,
        )
        raise exc
    cp = run_command_func([ffprobe, "-v", "error", "-print_format", "json", "-show_streams", str(video)], timeout=120)
    if cp.returncode != 0:
        exc = RuntimeError(f"ffprobe failed (exit {cp.returncode}). Check the media format and file access.")
        record_exception(
            "media", "media.probe.failed", exc,
            stage="media-probe", tool="ffprobe", exit_code=cp.returncode,
        )
        raise exc
    try:
        data = json.loads(cp.stdout)
    except json.JSONDecodeError as exc:
        failure = RuntimeError("ffprobe returned invalid JSON")
        record_exception(
            "media", "media.probe.failed", failure,
            stage="media-probe", tool="ffprobe", exit_code=cp.returncode,
        )
        raise failure from exc
    tracks: list[SubtitleTrack] = []
    subtitle_ord = 0
    streams = data.get("streams") if isinstance(data, dict) else None
    if not isinstance(streams, list) or not all(isinstance(t, dict) for t in streams):
        raise RuntimeError("ffprobe returned invalid stream metadata")
    for stream in streams:
        if stream.get("codec_type") != "subtitle":
            continue
        tags = stream.get("tags", {}) or {}
        disp = stream.get("disposition", {}) or {}
        global_index = stream.get("index")
        if not isinstance(tags, dict) or not isinstance(disp, dict):
            raise RuntimeError("ffprobe returned invalid subtitle metadata")
        if type(global_index) is not int or global_index < 0:
            raise RuntimeError(f"ffprobe subtitle stream {subtitle_ord} has no numeric global index")
        if any(t.global_index == global_index for t in tracks):
            raise RuntimeError("ffprobe returned duplicate subtitle stream indices")
        tracks.append(SubtitleTrack(
            global_index=global_index,
            subtitle_ordinal=subtitle_ord,
            matroska_track_id=None,
            codec=str(stream.get("codec_name") or stream.get("codec_long_name") or "unknown"),
            language=str(tags.get("language") or "und"),
            title=str(tags.get("title") or ""),
            default=bool(disp.get("default")),
            forced=bool(disp.get("forced")),
            dispositions={str(key): bool(value) for key, value in disp.items()},
        ))
        subtitle_ord += 1
    if tracks:
        tracks = _mapped_tracks(tracks, _matroska_subtitles(video, find_executable_func, run_command_func))
    record_event(
        "media",
        "media.probe.completed",
        stage="media-probe",
        status="completed",
        tool="ffprobe",
        format=video.suffix.casefold(),
        output_count=len(tracks),
    )
    return tracks

def codec_to_ext(codec: str) -> str:
    c = (codec or "").lower()
    return TEXT_CODECS.get(c) or IMAGE_CODECS.get(c, "")


def usable(track: SubtitleTrack) -> bool:
    return track.kind == "text" or (track.kind == "image" and codec_to_ext(track.codec) == ".sup")


# Container tags only. Keep the caller's source, raw stream tags and output
# language unchanged for provider dispatch, filenames and resume identities.
_TRACK_CODES = {
    "hun": "hu", "bul": "bg", "nor": "no", "nob": "nb", "nno": "nn",
    "may": "ms", "msa": "ms", "ben": "bn", "urd": "ur", "tam": "ta", "cat": "ca",
    "slo": "sk", "slk": "sk", "srp": "sr", "hrv": "hr", "swa": "sw", "slv": "sl",
}
_NORWEGIAN_ALTERNATIVES = {"no": {"nb", "nn"}, "nb": {"no"}, "nn": {"no"}}


def _track_language(value: str) -> str:
    base = normalize_language(normalize_language(value).split("-", 1)[0])
    return _TRACK_CODES.get(base, base)


def matching_source_tracks(tracks: list[SubtitleTrack], source: str) -> list[SubtitleTrack]:
    """Prefer an exact tag before compatible Norwegian metadata, keeping ordinal order."""
    code = _track_language(source)
    if code == "auto":
        return tracks
    exact, compatible = [], []
    alternatives = _NORWEGIAN_ALTERNATIVES.get(code, set())
    for track in tracks:
        language = _track_language(getattr(track, "language", ""))
        if language == code:
            exact.append(track)
        elif language in alternatives:
            compatible.append(track)
    return exact or compatible


def source_matches(track: SubtitleTrack, source: str) -> bool:
    return (_track_language(source) == "auto" or _track_language(track.language) == "auto"
            or bool(matching_source_tracks([track], source)))


def source_tracks(tracks: list[SubtitleTrack], source: str) -> list[SubtitleTrack]:
    """Restrict Auto before scoring or extracting samples. Keep original ordinals."""
    matches = matching_source_tracks(tracks, source) or [t for t in tracks if _track_language(t.language) == "auto"]
    if matches or _track_language(source) == "auto":
        return matches
    code = normalize_language(source).split("-", 1)[0]
    available = ", ".join(f"{t.subtitle_ordinal}={t.language[:16]}" for t in tracks[:12])
    raise SourceTrackMismatch(
        f"source-track-mismatch: no {code[:24]} track. Available: {available}. "
        "Choose a track number or change the source language."
    )


def selection_explanation(selection: TrackSelection, source: str) -> str:
    message = selection.explanation()
    code = normalize_language(source)
    if code != "auto" and normalize_language(selection.selected.language) == "auto":
        message += f". Track language is unlabelled. Using {code[:24]} as the source."
    return message


def recommendation(tracks: list[SubtitleTrack], source: str, preferences=None) -> dict:
    """Metadata recommendation only. Manual choices remain available on a mismatch."""
    try:
        eligible = source_tracks(tracks, source)
    except SourceTrackMismatch as exc:
        return {"recommended": None, "confidence": "none", "explanation": str(exc)}
    if not any(usable(track) for track in eligible):
        return {"recommended": None, "confidence": "none",
                "explanation": "No supported track. Choose a text or PGS track, or use an external subtitle."}
    selection = select_subtitle_track(eligible, preferences)
    message = selection_explanation(selection, source)
    if len(selection.ranked) > 1 and selection.ranked[0].score - selection.ranked[1].score < 40:
        message += " Auto may refine this choice after sampling the tracks locally."
    return {"recommended": selection.selected.subtitle_ordinal, "confidence": selection.confidence,
            "explanation": message}


def normalize_language_preferences(languages: list[str] | tuple[str, ...] | None) -> set[str]:
    aliases = {
        "en": "eng", "english": "eng",
        "ar": "ara", "arabic": "ara",
        "ja": "jpn", "japanese": "jpn",
        "fr": "fra", "fre": "fra", "french": "fra",
        "de": "deu", "ger": "deu", "german": "deu",
        "es": "spa", "spanish": "spa",
        "it": "ita", "italian": "ita",
        "pt": "por", "portuguese": "por",
        "ru": "rus", "russian": "rus",
        "tr": "tur", "turkish": "tur",
        "ko": "kor", "korean": "kor",
        "zh": "zho", "chi": "zho", "chinese": "zho",
        "nl": "nld", "dut": "nld", "dutch": "nld",
        "pl": "pol", "polish": "pol",
        "hi": "hin", "hindi": "hin",
        "fa": "fas", "per": "fas", "persian": "fas", "farsi": "fas",
        "he": "heb", "iw": "heb", "hebrew": "heb",
        "uk": "ukr", "ukrainian": "ukr",
    }
    normalized: set[str] = set()
    for language in languages or []:
        value = str(language).strip().casefold().replace("_", "-")
        if not value:
            continue
        base = value.split("-", 1)[0]
        if base in _TRACK_CODES or base in _TRACK_CODES.values() or value == "norwegian":
            normalized.add(_track_language(value))
        else:
            normalized.add(aliases.get(value, aliases.get(base, value)))
    return normalized

def score_subtitle_track(track: SubtitleTrack, preferred_languages: list[str] | tuple[str, ...] | None = None, mode: str = "dialogue") -> TrackScore:
    preferred = normalize_language_preferences(preferred_languages or ["eng", "en", "und"])
    lang = next(iter(normalize_language_preferences([track.language])), "und")
    title = track.title.lower()
    score = 0
    reasons: list[str] = []

    if lang in preferred:
        points = 100 if lang != "und" else 15
        score += points
        reasons.append(f"+{points} unlabelled" if lang == "und" else f"+{points} preferred language {track.language}")
    elif preferred.intersection(_NORWEGIAN_ALTERNATIVES.get(lang, set())):
        # A metadata preference is a ranking hint, not an explicit source filter.
        score += 60
        reasons.append(f"+60 compatible language {track.language}")
    elif lang not in {"", "und"}:
        score -= 20
        reasons.append(f"-20 non-preferred language {track.language}")
    if track.kind == "text":
        score += 50
        reasons.append("+50 text subtitle")
    elif track.kind == "image":
        score += 10
        reasons.append("+10 image subtitle")
    if any(word in title for word in ("full", "dialog", "main")):
        score += 80
        reasons.append("+80 full/dialogue title")
    if track.default:
        score += 5
        reasons.append("+5 default disposition")
    if track.forced or "forced" in title:
        score -= 90
        reasons.append("-90 forced")
    if "commentary" in title:
        score -= 100
        reasons.append("-100 commentary")
    if track.dispositions.get("hearing_impaired") or any(word in title for word in ("sdh", "hearing impaired", "hearing-impaired")):
        score -= 30
        reasons.append("-30 SDH/hearing impaired")
    if mode == "dialogue" and any(word in title for word in ("sign", "song", "karaoke", "opening", "ending", "op/ed")):
        score -= 80
        reasons.append("-80 signs/songs/karaoke in dialogue mode")
    if track.codec.lower() in {"ass", "ssa"}:
        score += 5
        reasons.append("+5 ASS/SSA structure")
    elif track.codec.lower() in {"subrip", "srt"}:
        score += 3
        reasons.append("+3 SRT text")
    return TrackScore(track, score, reasons)

def content_score_for_subtitle(path: Path) -> tuple[int, list[str]]:
    """Classify a small extracted candidate using cue/content signals."""
    text = read_subtitle_text(path).text
    ext = path.suffix.lower()
    try:
        doc = parse_subtitle_text(text, ext)
        cue_count = len(doc.units)
    except Exception:
        return -100, ["-100 candidate could not be parsed"]
    visible = [unit.text for unit in doc.units if unit.text.strip()]
    joined = "\n".join(visible)
    sdh_hits = len(re.findall(r"(?:\[[^\]]+\]|\([^)]*(?:music|laugh|sigh|door|applause)[^)]*\))", joined, flags=re.I))
    karaoke_hits = len(re.findall(r"\\k\d+", text, flags=re.I))
    sdh_rate = sdh_hits / max(cue_count, 1)
    karaoke_rate = karaoke_hits / max(cue_count, 1)
    score = min(cue_count, 400) // 5
    reasons = [f"+{min(cue_count, 400) // 5} content cue count {cue_count}"]
    if cue_count < 30:
        score -= 45
        reasons.append("-45 likely signs-only: fewer than 30 cues")
    elif cue_count >= 200:
        score += 35
        reasons.append("+35 dialogue-scale cue count")
    if sdh_rate > 0.15:
        score -= 25
        reasons.append(f"-25 high SDH marker rate {sdh_rate:.0%}")
    if karaoke_rate > 0.30:
        score -= 50
        reasons.append(f"-50 high karaoke rate {karaoke_rate:.0%}")
    return score, reasons

def select_subtitle_track(
    tracks: list[SubtitleTrack],
    preferred_languages: list[str] | tuple[str, ...] | None = None,
    mode: str = "dialogue",
    samples: dict[int, Path] | None = None,
) -> TrackSelection:
    if not tracks:
        raise ValueError("No subtitle tracks found")
    eligible = [track for track in tracks if usable(track)] or tracks
    ranked = [score_subtitle_track(track, preferred_languages, mode) for track in eligible]
    if samples:
        for candidate in ranked:
            sample = samples.get(candidate.track.subtitle_ordinal)
            if sample:
                points, reasons = content_score_for_subtitle(sample)
                candidate.score += points
                candidate.reasons.extend(reasons)
    ranked.sort(key=lambda item: (item.score, -item.track.subtitle_ordinal), reverse=True)
    gap = ranked[0].score - ranked[1].score if len(ranked) > 1 else 999
    confidence = "high" if gap >= 40 else "medium" if gap >= 15 else "low"
    return TrackSelection(ranked[0].track, ranked, confidence)
