"""Folder scans: one directory listing per folder, and one source per episode.

Phase 23 Gate 3 (R2, R3). ``Episode.mkv`` + ``Episode.en.srt`` + ``Episode.ja.srt``
+ ``Episode.en.sdh.srt`` are four candidates for one episode; a folder run queues
exactly one of them and explains why the others were not queued. Every lookup a
scan needs (inputs, sidecars, existing outputs) is served from a single listing
per directory, because each listing is a network round trip on SMB/NAS shares.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from nyx_ai_translator.agent.security import AgentPathNotAllowedError, current_policy
from nyx_ai_translator.languages import LANGUAGE_ALIASES, normalize_language

TRANSPORT_STREAMS = frozenset({".ts", ".m2ts"})
VIDEO_EXTENSIONS = TRANSPORT_STREAMS | {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm"}
TEXT_SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".vtt", ".webvtt"})
IMAGE_SUBTITLE_EXTENSIONS = frozenset({".sup"})

# Filename tokens after the episode name. "Partial" tokens mark a subtitle that is
# not the full dialogue (forced/signs) or full dialogue plus sound cues (SDH).
SDH_TOKENS = frozenset({"sdh", "cc", "hi", "hearing", "hearingimpaired"})
PARTIAL_TOKENS = frozenset({"forced", "force", "signs", "sign", "songs", "song", "karaoke", "signs&songs"})
FULL_TOKENS = frozenset({"full", "dialogue", "dialog", "default"})
# Variants of one release (``Ep.ara.alt.ass``) carry the language before the variant word.
VARIANT_TOKENS = frozenset({"alt", "alt1", "alt2", "alternate", "orig", "original", "v2", "v3"})
MARKER_TOKENS = SDH_TOKENS | PARTIAL_TOKENS | FULL_TOKENS | VARIANT_TOKENS

_ALIAS_VALUES = {value.casefold() for value in LANGUAGE_ALIASES.values()}


def _is_language_token(token: str) -> bool:
    folded = token.casefold()
    return folded in LANGUAGE_ALIASES or folded in {"zh-hans", "zh-hant"} or normalize_language(token).casefold() in _ALIAS_VALUES


class FolderIndex:
    """Directory listings taken once per scan and reused for every lookup.

    ``listing_count`` is the number of directory reads made (one per directory).
    """

    def __init__(self, root: Path, recursive: bool = False) -> None:
        self.root = root
        self.recursive = recursive
        self.listing_count = 0
        self._files: dict[str, list[Path]] = {}
        self._policy = current_policy()
        self._walk(root)

    @staticmethod
    def _key(directory: Path) -> str:
        # No disk access (resolve() is a network call per path on SMB).
        return os.path.normcase(os.path.abspath(directory))

    def _walk(self, directory: Path) -> None:
        if self._policy.enabled:
            self._policy.resolve(directory, label="folder directory")
        files: list[Path] = []
        subdirectories: list[Path] = []
        self.listing_count += 1
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if self._policy.enabled:
                        self._policy.resolve(entry.path, label="folder entry")
                    try:
                        # DirEntry type checks use data returned with the listing
                        # (no extra network call per file on Windows/SMB).
                        if entry.is_file():
                            files.append(Path(entry.path))
                        elif self.recursive and entry.is_dir(follow_symlinks=False):
                            subdirectories.append(Path(entry.path))
                    except OSError:
                        continue
        except AgentPathNotAllowedError:
            raise
        except OSError:
            pass
        self._files[self._key(directory)] = sorted(files, key=lambda path: path.name.casefold())
        for subdirectory in sorted(subdirectories, key=lambda path: path.name.casefold()):
            self._walk(subdirectory)

    def files_in(self, directory: Path) -> list[Path]:
        """Files of an indexed directory; an unindexed one is listed once and cached."""
        key = self._key(directory)
        if key not in self._files:
            saved, self.recursive = self.recursive, False
            try:
                self._walk(directory)
            finally:
                self.recursive = saved
        return self._files[key]

    def all_files(self, *, include_disc: bool = False) -> list[Path]:
        return sorted((p for files in self._files.values() for p in files
                       if include_disc or p.suffix.casefold() not in TRANSPORT_STREAMS
                       or not any(d.name.casefold() == "stream" and d.parent.name.casefold() == "bdmv"
                                  for d in p.parents)),
                      key=lambda path: str(path).casefold())


@dataclass(frozen=True)
class SourceInfo:
    path: Path
    episode: str
    kind: str  # video | text | image
    language: str | None  # from the filename; None when absent
    sdh: bool = False
    partial: bool = False  # forced / signs / songs
    derived: bool = False
    ambiguous_hi: bool = False


def is_ocr_review(path: Path) -> bool:
    tokens = path.stem.split(".")
    if tokens[-1].isdigit():
        tokens.pop()
    return (path.suffix.casefold() == ".srt" and len(tokens) >= 4 and tokens[-1].casefold() == "review"
            and tokens[-3].casefold() == "ocr" and _is_language_token(tokens[-2]))


def describe_source(path: Path) -> SourceInfo:
    """Episode key and filename facts: ``Ep.en.sdh.srt`` -> episode ``Ep``, en, SDH."""
    suffix = path.suffix.casefold()
    kind = "video" if suffix in VIDEO_EXTENSIONS else "image" if suffix in IMAGE_SUBTITLE_EXTENSIONS else "text"
    tokens = path.stem.split(".")
    derived = False
    if kind == "text":
        if len(tokens) > 1 and re.fullmatch(r"(?:consistency-)?reviewed(?:-\d+)?", tokens[-1], re.I):
            tokens.pop()
            derived = True
        if is_ocr_review(path):
            del tokens[-2 if tokens[-1].isdigit() else -1:]
        # A collision number belongs after the language, never after a bare title.
        if len(tokens) >= 3 and tokens[-1].isdigit() and _is_language_token(tokens[-2]):
            tokens.pop()
        if (suffix == ".srt" and len(tokens) >= 3 and tokens[-2].casefold() == "ocr"
                and _is_language_token(tokens[-1])):
            tokens.pop(-2)
            derived = True
    language: str | None = None
    sdh = partial = hi = False
    while len(tokens) > 1:
        token = tokens[-1]
        folded = token.casefold()
        if kind != "video" and folded in MARKER_TOKENS:
            hi = hi or folded == "hi"
            sdh = sdh or (folded in SDH_TOKENS and folded != "hi")
            partial = partial or folded in PARTIAL_TOKENS
        elif kind != "video" and language is None and _is_language_token(token):
            code = normalize_language(token)
            language = None if code == "auto" else code
        else:
            break
        tokens.pop()
    episode = ".".join(tokens).casefold()
    return SourceInfo(path, episode, kind, language, sdh or hi, partial, derived, hi and not language)


def content_language(units) -> str | None:
    from nyx_ai_translator.pipeline.source_language import resolve_source_language

    if not units:
        return None
    resolution = resolve_source_language("auto", units)
    if resolution.mixed or resolution.confidence < 0.65:
        return None
    return resolution.resolved


@dataclass
class EpisodePlan:
    episode: str
    directory: Path
    chosen: Path | None  # None when there are only derivatives or target-language files
    reason: str
    not_queued: list[tuple[Path, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "episode": self.episode, "chosen": str(self.chosen) if self.chosen else None, "reason": self.reason,
            "not_queued": [{"path": str(path), "reason": reason} for path, reason in self.not_queued],
        }


TrackProbe = Callable[[Path], list[Any]]


def _languages(requested: Iterable[str]) -> set[str]:
    out = set()
    for value in requested:
        code = normalize_language(str(value))
        if code and code != "auto":
            out.add(code.split("-", 1)[0].casefold())
    return out


def _track_facts(track: Any) -> tuple[str | None, bool, bool, bool]:
    """(language, text?, sdh?, partial?) for an embedded subtitle track."""
    title = str(getattr(track, "title", "") or "").casefold()
    code = normalize_language(str(getattr(track, "language", "") or ""))
    language = None if code == "auto" else code.split("-", 1)[0].casefold()
    text = getattr(track, "kind", "text") == "text"
    sdh = bool(getattr(track, "dispositions", {}).get("hearing_impaired")) or any(word in title for word in ("sdh", "hearing impaired", "hearing-impaired"))
    partial = bool(getattr(track, "forced", False)) or any(
        word in title for word in ("forced", "sign", "song", "karaoke", "commentary"))
    return language, text, sdh, partial


def _rank(info: SourceInfo, requested: set[str], probe: TrackProbe | None) -> tuple[int, str]:
    """Lower is better. Returns (rank, reason the source was or was not chosen)."""
    if info.kind == "video":
        tracks: list[Any] = []
        if probe is not None:
            try:
                tracks = list(probe(info.path) or [])
            except Exception:  # unreadable video: rank it behind any usable sidecar
                return 50, "embedded tracks could not be read"
        if not tracks:
            return 60, "no embedded subtitle track found" if probe is not None else "video (tracks not inspected)"
        best = 99, ""
        from nyx_ai_translator.media.probe import usable
        for track in tracks:
            if not usable(track):
                continue
            language, text, sdh, partial = _track_facts(track)
            name = f"embedded {getattr(track, 'language', '') or 'und'} {getattr(track, 'codec', '')} track".strip()
            if partial:
                candidate = (80, f"{name} is forced/signs only")
            elif language in requested and text and not sdh:
                candidate = (10, f"{name}: full dialogue in the source language")
            elif language in requested and not text and not sdh:
                candidate = (25, f"{name}: image subtitle in the source language (needs OCR)")
            elif language in requested:
                candidate = (40, f"{name}: SDH in the source language")
            else:
                candidate = (50, f"{name}: other language")
            best = min(best, candidate)
        return best if best[0] != 99 else (90, "no supported embedded subtitle track")
    lang = info.language.split("-", 1)[0] if info.language else None
    label = "subtitle"
    if info.partial:
        return 80, f"{label} is forced/signs only"
    if info.kind == "image":
        if lang in requested:
            return (45 if info.sdh else 25), "image subtitle in the source language (needs OCR)"
        return 55, "image subtitle in another or unknown language"
    if lang in requested:
        return (40, "SDH subtitle in the source language") if info.sdh else (20, "full subtitle in the source language")
    if lang is None:
        return (45, "SDH subtitle without a language code") if info.sdh else (30, "subtitle without a language code")
    return 50, f"subtitle in another language ({lang})"


LanguageOf = Callable[[Path], "str | None"]


def plan_episode_sources(
    paths: Iterable[Path],
    requested_languages: Iterable[str],
    probe: TrackProbe | None = None,
    picks: Iterable[Path] = (),
    *,
    target_language: str | None = None,
    language_of: LanguageOf | None = None,
) -> list[EpisodePlan]:
    """Choose one source per episode (same folder, same episode name).

    Order: explicit pick, embedded full-dialogue text track in the source
    language, full sidecar in the source language, image subtitles (OCR),
    unlabelled sidecars, SDH, other languages, forced/signs last. A subtitle
    already in the target language (by name, or by ``language_of`` for a name
    without a language code) is never queued: it would be translated into its
    own language. Videos are probed only when an episode still has more than
    one candidate.
    """
    requested = _languages(requested_languages) or {"en"}
    target = next(iter(_languages([target_language]))) if target_language and _languages([target_language]) else None
    picked = {Path(p).resolve() for p in picks}
    groups: dict[tuple[Path, str], list[SourceInfo]] = {}
    for path in paths:
        info = describe_source(path)
        if info.kind == "text" and not info.derived and info.language is None and language_of is not None:
            code = normalize_language(language_of(path))
            if info.ambiguous_hi:
                if code == "hi":
                    info = replace(info, language="hi", sdh=any(
                        t in SDH_TOKENS - {"hi"} for t in path.stem.casefold().split(".")[1:]))
            elif code != "auto":
                info = replace(info, language=code)
        groups.setdefault((path.parent, info.episode), []).append(info)
    plans: list[EpisodePlan] = []
    for (directory, episode), all_members in groups.items():
        all_members.sort(key=lambda info: info.path.name.casefold())
        derivatives = [m for m in all_members if m.derived and (not picked or m.path.resolve() not in picked)]
        omitted = [(m.path, "not queued: OCR or reviewed copy") for m in derivatives]
        all_members = [m for m in all_members if m not in derivatives]
        if not all_members:
            plans.append(EpisodePlan(episode, directory, None, "only OCR or reviewed copies", omitted))
            continue
        in_target = [m for m in all_members if target and m.kind != "video"
                     and (m.language or "").split("-", 1)[0].casefold() == target
                     and m.path.resolve() not in picked]
        members = [m for m in all_members if m not in in_target]
        if not members:
            # Only target-language subtitles: nothing to translate for this episode.
            plans.append(EpisodePlan(episode, directory, None, "already in the target language",
                                     omitted + [(m.path, f"not queued: already in the target language ({target})")
                                      for m in in_target]))
            continue
        target_notes = omitted + [(m.path, f"not queued: already in the target language ({target})") for m in in_target]
        if len(members) == 1:
            plans.append(EpisodePlan(episode, directory, members[0].path, "only source for this episode", target_notes))
            continue
        chosen_picks = [m for m in members if m.path.resolve() in picked]
        ranked = sorted(
            ((*_rank(m, requested, probe), m) for m in members),
            key=lambda item: (item[0], {"video": 0, "text": 1, "image": 2}[item[2].kind], item[2].path.name.casefold()),
        )
        if chosen_picks:
            chosen = chosen_picks[0]
            reason = "chosen by you"
        else:
            _rank_value, reason, chosen = ranked[0]
        plan = EpisodePlan(episode, directory, chosen.path, reason, list(target_notes))
        for _rank_value, why, member in ranked:
            if member is chosen:
                continue
            plan.not_queued.append((member.path, f"not queued: {why}; {chosen.path.name} is used for this episode"))
        plans.append(plan)
    plans.sort(key=lambda plan: str(plan.chosen or plan.directory / plan.episode).casefold())
    return plans


PROBE_WORKERS = 4


def probe_in_parallel(paths: Iterable[Path], probe: TrackProbe, workers: int = PROBE_WORKERS) -> dict[Path, Any]:
    """Run ``probe`` on several videos at once; each result is a track list or the exception raised.

    Probing reads only container headers, so a few concurrent probes cut a NAS
    season preview from one network round trip per video in sequence to a few.
    """
    from concurrent.futures import ThreadPoolExecutor

    unique = list(dict.fromkeys(paths))
    results: dict[Path, Any] = {}
    if not unique:
        return results

    def run(path: Path) -> tuple[Path, Any]:
        try:
            return path, probe(path)
        except Exception as exc:  # returned, re-raised by the caller's cache
            return path, exc

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(unique)))) as pool:
        for path, value in pool.map(run, unique):
            results[path] = value
    return results
