"""Authorized playback-review session registry."""

from __future__ import annotations

import hashlib
import os
import secrets
import stat
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from nyx_ai_translator.storage.ownership import Workspace, producing_in
from nyx_ai_translator.storage.removal import Outcome, collect
from nyx_ai_translator.languages import LANG_CODE_RE, normalize_language
from nyx_ai_translator.media.extract import extract_embedded_subtitle
from nyx_ai_translator.playback.contracts import SubtitleCandidate
from nyx_ai_translator.playback.discovery import DiscoveryResult, discover_subtitles, manual_candidate
from nyx_ai_translator.playback.proxy import MediaProbe, PlaybackPreparation, probe_media
from nyx_ai_translator.playback.tracks import TrackDocument, materialize_candidate


UNSAFE_CACHE = "Unsafe playback cache directory"
SESSIONS_FULL = (
    "All playback sessions have unsaved edits. Save or undo edits in an open tab. "
    "If the tabs are closed, restart SubNyx. Reopen the same media and track to recover edits."
)


def default_playback_cache_root() -> Path:
    """Resolve only the user's prefix. Keep Nyx directories visible to lstat."""
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return root.expanduser().resolve() / "Nyx-AI-Translator" / "playback"
    root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return root.expanduser().resolve() / "nyx-ai-translator" / "playback"


def _plain_directory(path: Path) -> os.stat_result:
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(UNSAFE_CACHE)
    return info


def playback_directory_info(path: Path) -> os.stat_result:
    info = _plain_directory(path)
    if sys.platform == "win32":
        from ._windows_owner import has_playback_owner
        owned = has_playback_owner(path, default_playback_cache_root)
    else:
        owned = info.st_uid == os.getuid()
    if not owned:
        raise ValueError(UNSAFE_CACHE)
    return info


def _ensure_user_directory(path: Path) -> os.stat_result:
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    return playback_directory_info(path)


class PlaybackOcrTask:
    def __init__(
        self, session: PlaybackSession, candidate_id: str, config: dict[str, Any],
    ) -> None:
        self.session = session
        self.candidate_id = candidate_id
        self.config = dict(config)
        self.task_id = secrets.token_hex(8)
        self.settings = (
            config["language"], config.get("engine", "auto"), str(config.get("components_dir", "")),
            float(config.get("confidence_threshold", 70)), float(config.get("cue_timeout_seconds", 20)),
        )
        self.state = "pending"
        self.message = "OCR is ready to start."
        self.error = ""
        self.result_track_id: str | None = None
        self._closed = False
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()

    def public(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self.state,
                "message": self.message,
                "error": self.error,
                "result_track_id": self.result_track_id,
                "task_id": self.task_id,
            }

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self.state in {"running", "completed"}:
                return self.public()
            self.state = "running"
            self.message = "Extracting and recognizing image subtitle cues..."
            self.error = ""
            self._thread = threading.Thread(
                target=self._run, name="nyx-playback-ocr", daemon=True,
            )
            self._thread.start()
            return self.public()

    def _progress(self, message: str) -> None:
        normalized = message.casefold()
        if "cache hit" in normalized:
            safe = "Reused the verified OCR cache."
        elif "runtime" in normalized or "language model" in normalized:
            safe = "OCR runtime and language model are ready."
        elif "saved" in normalized:
            safe = "OCR text subtitle was created."
        else:
            safe = "Recognizing image subtitle cues..."
        with self._lock:
            if self._closed or self.session._closed:
                raise RuntimeError("Playback review closed")
            self.message = safe

    def _run(self) -> None:
        with producing_in(self.session._workspace):
            self._produce()

    def _produce(self) -> None:
        try:
            from nyx_ai_translator.ocr.pipeline import run_native_pgs_ocr

            candidate = self.session.candidates[self.candidate_id]
            folder = self.session.new_track_folder()
            source = candidate.path
            if source is None and candidate.track is not None:
                source = extract_embedded_subtitle(
                    self.session.media_path,
                    candidate.track,
                    folder,
                )
            if source is None or source.suffix.casefold() != ".sup":
                raise ValueError("Standard SubNyx playback OCR currently supports PGS/SUP tracks")
            track = candidate.track or candidate
            output_base = folder / "recognized.srt"
            result = run_native_pgs_ocr(
                source, output_base, track, self.config, progress=self._progress,
            )
            output = result.artifacts.get("source_srt")
            if output is None:
                raise RuntimeError("OCR completed without an editable subtitle artifact")
            with output.open("rb") as stream:
                transcript = hashlib.file_digest(stream, "sha256").hexdigest()
            identity = (self.settings, getattr(result, "source_sha256", None),
                        transcript, getattr(result, "missing_end", None))
            token = hashlib.sha256(repr(identity).encode("utf-8", "surrogatepass")).hexdigest()[:24]
            with self.session._lock, self._lock:
                if self._closed or self.session._closed:
                    self.state = "cancelled"
                    return
                derived = self.session.attach_ocr_result(
                    self.candidate_id, output, language=self.config["language"], token=token,
                )
                self.session.ocr_evidence[derived.id] = result
                self.result_track_id = derived.id
                self.state = "completed"
                self.message = f"OCR created {len(result.cues)} editable cue(s)."
                self.error = ""
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            message = str(exc).replace(str(self.session.media_path), self.session.media_name)
            message = message.replace(str(self.session.cache_root), "<playback-cache>")
            with self._lock:
                if self._closed or self.session._closed:
                    self.state = "cancelled"
                    return
                self.state = "failed"
                self.message = "OCR could not create an editable subtitle."
                self.error = message[:1200]

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self.state == "running":
                self.state = "cancelled"
                self.message = "Closing after the current OCR operation exits."
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def join(self) -> None:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


def review_default_track(discovery: DiscoveryResult) -> str | None:
    """The track Live Review opens for editing.

    The recommended track is usually the original inside the video. A ready text file beside the video in
    another language is almost always the translation being reviewed, so it opens for editing and the
    recommended track becomes the comparison (Phase 28 part 2, owner: open the episode, see both).
    """
    recommended = next((c for c in discovery.candidates if c.id == discovery.recommended_id), None)
    if recommended is None:
        return next((c.id for c in discovery.candidates if c.state == "encoding-uncertain"), None)
    if recommended.origin != "embedded":
        return discovery.recommended_id
    unknown = {"", "auto", "und", "unknown"}
    base = normalize_language(recommended.language or "").casefold()
    for candidate in discovery.candidates:  # already ranked best first
        language = normalize_language(candidate.language or "").casefold()
        if (candidate.origin == "sidecar" and candidate.state == "ready" and candidate.editable
                and language not in unknown and base not in unknown and language != base):
            return candidate.id
    return discovery.recommended_id


class PlaybackSession:
    def __init__(
        self,
        media_path: Path,
        preferred_languages: list[str] | None = None,
        *,
        cache_root: Path | None = None,
    ) -> None:
        self.id = secrets.token_urlsafe(18)
        self.media_path = media_path.expanduser().resolve()
        self.preferred_languages = list(preferred_languages or [])
        self.created_at = time.time()
        self.last_accessed = self.created_at
        self.probe: MediaProbe = probe_media(self.media_path)
        self.discovery: DiscoveryResult = discover_subtitles(
            self.media_path, self.preferred_languages,
        )
        self.candidates: dict[str, SubtitleCandidate] = {
            item.id: item for item in self.discovery.candidates
        }
        self._recommended_id = self.discovery.recommended_id
        self._retired_ids: set[str] = set()
        self._saved_drafts: set[tuple[Path, bytes]] = set()
        self.selected_id = review_default_track(self.discovery)
        # Resolve a relocated profile once, then validate each managed level
        # before creating anything below it. An injected root owns only itself.
        self._app_identity: os.stat_result | None = None
        try:
            if cache_root is None:
                self.cache_base_root = default_playback_cache_root()
                app_root = self.cache_base_root.parent
                app_root.parent.mkdir(parents=True, exist_ok=True)
                self._app_identity = _ensure_user_directory(app_root)
            else:
                root = cache_root.expanduser().absolute()
                self.cache_base_root = root.parent.resolve() / root.name
                self.cache_base_root.parent.mkdir(parents=True, exist_ok=True)
            self._base_identity = _ensure_user_directory(self.cache_base_root)
            self.cache_root = self.cache_base_root / self.id
            self._workspace = Workspace(self.cache_root, "playback", self.id)
            try:
                self._identity = playback_directory_info(self.cache_root)
                media_dir = self.cache_root / "media"
                media_dir.mkdir(mode=0o700)
                self._workspace.remember(media_dir)
                self.preparation = PlaybackPreparation(self.media_path, self.probe, media_dir, self._workspace)
            except BaseException:
                self._workspace.close()
                raise
        except (OSError, RuntimeError) as exc:
            raise ValueError(UNSAFE_CACHE) from exc
        self._streams = 0
        self._streams_idle = threading.Event()
        self._streams_idle.set()
        self.cleanup_outcome: Outcome | None = None
        self._closed = False
        self.documents: dict[str, TrackDocument] = {}
        self.ocr_tasks: dict[str, PlaybackOcrTask] = {}
        self.ocr_evidence: dict[str, Any] = {}
        self._lock = threading.RLock()

    @property
    def media_name(self) -> str:
        return self.media_path.name

    def touch(self) -> None:
        self.last_accessed = time.time()

    def public(self) -> dict[str, Any]:
        with self._lock:
            self.touch()
            for candidate_id, document in list(self.documents.items()):
                candidate = self.candidates.get(candidate_id)
                if candidate is not None:
                    candidate.dirty = document.dirty
            return {
                "session_id": self.id,
                "media_name": self.media_name,
                "media": self.probe.public(),
                "playback": self.preparation.snapshot().public(),
                "recommended_id": self._recommended_id,
                "selected_id": self.selected_id,
                "confidence": self.discovery.confidence,
                "explanation": self.discovery.explanation,
                "tracks": [
                    candidate.public() for candidate in list(self.candidates.values())
                ],
            }

    def _register_track(self, candidate: SubtitleCandidate) -> None:
        # The original path's discovery ID can still belong to a reviewed copy.
        # Never replace a live picker entry underneath its cached document.
        while candidate.id in self.candidates or candidate.id in self._retired_ids:
            candidate.id = f"{candidate.origin}-{secrets.token_hex(8)}"
        self.candidates[candidate.id] = candidate

    def keep_embedded_source(self, candidate: SubtitleCandidate) -> None:
        """Retain the stream for comparison when its editor becomes a file."""
        original = replace(candidate, dirty=False)
        self._register_track(original)
        if self._recommended_id == candidate.id:
            self._recommended_id = original.id

    def add_subtitle(self, path: Path) -> SubtitleCandidate:
        candidate = manual_candidate(self.media_path, path, self.preferred_languages)
        with self._lock:
            if self._closed:
                raise ValueError("playback review closed")
            existing = next(
                (item for item in self.candidates.values() if str(item.path) == str(candidate.path)), None,
            )
            if existing is not None:
                return existing
            self._register_track(candidate)
            if self.selected_id is None:
                self.selected_id = candidate.id
        return candidate

    def select(self, candidate_id: str) -> SubtitleCandidate:
        with self._lock:
            if self._closed:
                raise ValueError("playback review closed")
            candidate = self.candidates.get(candidate_id)
            if candidate is None:
                raise ValueError("subtitle track not found in this playback session")
            self.selected_id = candidate_id
            self.touch()
            return candidate

    def remove_subtitle(self, candidate_id: str) -> None:
        with self._lock:
            if self._closed:
                raise ValueError("playback review closed")
            candidate = self.candidates.get(candidate_id)
            if candidate is None:
                raise ValueError("subtitle track not found in this playback session")
            if candidate.origin != "manual":
                raise ValueError("only manually added subtitle tracks can be removed")
            document = self.documents.get(candidate_id)
            if document is not None and document.dirty:
                raise ValueError("save or undo this track's edits before removing it")
            if document:
                document.close()
            if candidate.kind == "text":
                # A delayed request for revision zero must never edit a reopened file.
                self._retired_ids.add(candidate_id)
            self.documents.pop(candidate_id, None)
            self.candidates.pop(candidate_id)
            if self.selected_id == candidate_id:
                self.selected_id = next(iter(self.candidates), None)

    def save_all_dirty(self, failures: list[str] | None = None, *,
                       draft_warnings: list[str] | None = None) -> list[Path]:
        """Save every materialized dirty track to a separate reviewed copy."""
        with self._lock:
            if self._closed:
                raise ValueError("playback review closed")
            dirty = [(key, doc, doc.revision) for key, doc in self.documents.items() if doc.dirty]
        saved = []
        errors = failures if failures is not None else []
        for key, document, revision in dirty:
            try:
                saved.append(document.save(expected_revision=revision))
                if draft_warnings is not None and document.draft_warning:
                    draft_warnings.append(key)
            except (OSError, RuntimeError, TypeError, ValueError):
                errors.append(key)
        if errors and failures is None:
            raise ValueError(f"Saved {len(saved)} tracks. {len(errors)} tracks remain unsaved.")
        return saved

    def begin_stream(self) -> bool:
        with self._lock:
            if self._closed:
                return False
            self._streams += 1
            self._streams_idle.clear()
            return True

    def end_stream(self) -> None:
        with self._lock:
            self._streams -= 1
            if not self._streams:
                self._streams_idle.set()

    def stream_path(self) -> Path:
        path = self.preparation.ready_path
        if path is None:
            raise ValueError("playback media is not ready")
        return path

    def document(self, candidate_id: str, input_encoding: str = "auto") -> TrackDocument:
        with self._lock:
            if self._closed:
                raise ValueError("playback review closed")
            candidate = self.candidates.get(candidate_id)
            if candidate is None:
                raise ValueError("subtitle track not found in this playback session")
            current = self.documents.get(candidate_id)
            if current is not None:
                return current
            tracks = self.cache_root / "tracks"
            extraction = self.new_track_folder() if candidate.origin == "embedded" and candidate.path is None else None
            with producing_in(self._workspace):
                document = materialize_candidate(candidate, self.media_path, tracks, session=self,
                                                 extraction=extraction, durable=True, input_encoding=input_encoding)
            if candidate.state == "encoding-uncertain":
                candidate.state, candidate.editable = "ready", True
            self.documents[candidate_id] = document
            candidate.dirty = document.dirty
            return document

    def attach_ocr_result(
        self, candidate_id: str, path: Path, *, language: str, token: str | None = None,
    ) -> SubtitleCandidate:
        with self._lock:
            if self._closed:
                raise ValueError("playback review closed")
            parent = self.candidates.get(candidate_id)
            if parent is None or not parent.needs_ocr:
                raise ValueError("image subtitle track not found in this playback session")
            if not isinstance(language, str):
                raise ValueError("Enter a language code, for example es-MX.")
            requested = normalize_language(language.strip())
            resolved = parent.language if requested == "auto" else requested
            if token is None and resolved != "auto" and not LANG_CODE_RE.fullmatch(resolved):
                raise ValueError("Enter a language code, for example es-MX.")
            result = manual_candidate(self.media_path, path, self.preferred_languages)
            transcript = None
            if token is None:
                if not result.editable or result.kind != "text" or result.path is None:
                    raise ValueError("Choose an editable text track.")
                with result.path.open("rb") as stream:
                    transcript = hashlib.file_digest(stream, "sha256").hexdigest()
                identity = (candidate_id, os.path.normcase(str(result.path)), resolved, transcript)
                digest = hashlib.sha256(repr(identity).encode("utf-8", "surrogatepass")).hexdigest()[:24]
                result.manual_ocr_identity = f"manual-{digest}"
                token = "manual-" + hashlib.sha256(f"{self.id}:{digest}".encode()).hexdigest()[:24]
            result.id = f"ocr-{candidate_id}-{token}"
            if result.id in self.candidates:
                return self.candidates[result.id]
            result.origin = "ocr"
            result.derived_from = candidate_id
            label = resolved if result.manual_ocr_identity else language
            result.title = f"{parent.title or parent.language_label} OCR ({label})"
            result.language = resolved
            result.language_label = (
                parent.language_label
                if result.language == parent.language
                else result.language.upper()
            )
            result.reasons = ["OCR-derived editable track"]
            if transcript is not None:
                # Pin the editable reading to this revision before exposing its ID. The
                # selected file can be changed or replaced before the first index request.
                document = materialize_candidate(result, self.media_path, self.cache_root / "tracks",
                                                 durable=True, session=self)
                if document.source_fingerprint != transcript:
                    document.close()
                    raise ValueError("Subtitle changed while opening review. Reopen the track.")
                self.documents[result.id] = document
                result.dirty = document.dirty
            self.candidates[result.id] = result
            return result

    def start_ocr(self, candidate_id: str, config: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise ValueError("playback review closed")
            candidate = self.candidates.get(candidate_id)
            if candidate is None or not candidate.needs_ocr:
                raise ValueError("image subtitle track not found in this playback session")
            from nyx_ai_translator.ocr.languages import resolve_ocr_language
            language = resolve_ocr_language(config.get("language"), getattr(candidate.track, "language", None))
            task = PlaybackOcrTask(self, candidate_id, dict(config, language=language.code))
            previous = self.ocr_tasks.get(candidate_id)
            if previous and previous.state == "running":
                if previous.settings != task.settings:
                    raise ValueError("OCR is already running with different settings. Wait and retry.")
                return previous.public()
            # Revalidate source and installed model through the normal pipeline on each explicit
            # run. A matching result reuses its open document, including any unsaved edits.
            self.ocr_tasks[candidate_id] = task
            return task.start()

    def ocr_status(self, candidate_id: str) -> dict[str, Any]:
        with self._lock:
            task = self.ocr_tasks.get(candidate_id)
            if task is None:
                return {
                    "state": "not-started", "message": "OCR has not started.",
                    "error": "", "result_track_id": None,
                }
            return task.public()

    @property
    def dirty(self) -> bool:
        with self._lock:
            return any(document.dirty for document in self.documents.values())

    def new_track_folder(self) -> Path:
        with self._lock:
            return self._workspace.folder(self.cache_root / "tracks" / secrets.token_hex(12))

    def _release_generated_files(self) -> Outcome:
        workspace = self._workspace
        try:
            if self._app_identity is not None and not os.path.samestat(
                self._app_identity, playback_directory_info(self.cache_base_root.parent),
            ):
                return Outcome("blocked")
            if (not os.path.samestat(self._base_identity, playback_directory_info(self.cache_base_root))
                    or not os.path.samestat(self._identity, playback_directory_info(self.cache_root))):
                return Outcome("blocked")
        finally:
            for document in self.documents.values():
                document.close()
            workspace.close()
        return collect(workspace.id, self.cache_root, "playback", self.id)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            tasks = list(self.ocr_tasks.values())
        for task in tasks:
            task.close()
        self.preparation.close()

        def cleanup() -> None:
            self._streams_idle.wait()
            self.preparation.join()
            for task in tasks:
                task.join()
            try:
                self.cleanup_outcome = self._release_generated_files()
            except (OSError, ValueError, KeyError, NotImplementedError) as exc:
                self.cleanup_outcome = Outcome().failed(exc)

        if self._streams or self.preparation.is_alive() or any(task.is_alive() for task in tasks):
            threading.Thread(
                target=cleanup, name="nyx-playback-cleanup", daemon=True,
            ).start()
        else:
            cleanup()


class PlaybackRegistry:
    def __init__(self, *, cache_root: Path | None = None, maximum: int = 4, ttl_seconds: int = 8 * 60 * 60) -> None:
        self.cache_root = cache_root
        self.maximum = max(1, maximum)
        self.ttl_seconds = max(60, ttl_seconds)
        self._sessions: dict[str, PlaybackSession] = {}
        self._lock = threading.RLock()

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def create(self, media: Path, preferred_languages: list[str] | None = None) -> PlaybackSession:
        with self._lock:
            self.prune()
            while len(self._sessions) >= self.maximum:
                oldest = min((item for item in self._sessions.values() if not item.dirty),
                             key=lambda item: item.last_accessed, default=None)
                if oldest is None:
                    raise ValueError(SESSIONS_FULL)
                self.delete(oldest.id)
            session = PlaybackSession(
                media, preferred_languages,
                cache_root=self.cache_root,
            )
            self._sessions[session.id] = session
            return session

    def get(self, session_id: str) -> PlaybackSession | None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session:
                session.touch()
            return session

    def delete(self, session_id: str) -> bool:
        with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is None:
            return False
        session.close()
        return True

    def prune(self) -> None:
        with self._lock:
            cutoff = time.time() - self.ttl_seconds
            expired = [key for key, session in self._sessions.items()
                       if session.last_accessed < cutoff and not session.dirty]
            for key in expired:
                self.delete(key)

    def shutdown(self) -> None:
        with self._lock:
            ids = list(self._sessions)
        for session_id in ids:
            self.delete(session_id)
