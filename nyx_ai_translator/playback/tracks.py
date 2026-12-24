"""Lazy subtitle materialization and non-destructive playback review editing."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import secrets
from contextlib import ExitStack, contextmanager, nullcontext
from collections.abc import Iterator
from nyx_ai_translator.playback.proxy import media_fingerprint
from nyx_ai_translator.storage.leases import Lease, lease, state_directory
from nyx_ai_translator.storage.ownership import binding
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nyx_ai_translator.media.extract import extract_embedded_subtitle
from nyx_ai_translator.storage import publication
from nyx_ai_translator.models import SubtitleDocument
from nyx_ai_translator.playback.contracts import SubtitleCandidate
from nyx_ai_translator.playback.discovery import embedded_id, file_reference
from nyx_ai_translator.pipeline.readability import cue_reading, review_limits
from nyx_ai_translator.subtitles.credits import authored_credit_id
from nyx_ai_translator.subtitle_encoding import embedded_encoding, read_subtitle_text
from nyx_ai_translator.subtitles import (
    checked_document,
    rebuild_subtitle,
)
from nyx_ai_translator.reports.review_layout import (
    display_text, restore_protected_layout as _restore_protected_layout, stabilize_edit, verify_visible,
)
from nyx_ai_translator.reports.editing import validate_payload
from nyx_ai_translator.subtitles.common import rendered_payloads
from nyx_ai_translator.subtitles.ass import physical_lines

if TYPE_CHECKING:
    from nyx_ai_translator.playback.sessions import PlaybackSession


SUPPORTED_EDITABLE = frozenset({".srt", ".ass", ".ssa", ".vtt", ".webvtt"})
TIMESTAMP_RE = re.compile(
    r"^(?:(?P<hours>\d+):)?(?P<minutes>\d{2}):(?P<seconds>\d{2})[,.](?P<fraction>\d{1,3})$",
)

class RevisionConflict(ValueError):
    """Raised when the browser edits an obsolete track revision."""


@dataclass(frozen=True)
class CueRow:
    id: str
    ordinal: int
    start: str
    end: str
    start_ms: int
    end_ms: int
    original_text: str
    text: str

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ordinal": self.ordinal,
            "start": self.start,
            "end": self.end,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "original_text": self.original_text,
            "text": self.text,
        }


def timestamp_to_ms(value: str) -> int:
    normalized = value.strip().replace(".", ",")
    match = TIMESTAMP_RE.fullmatch(normalized)
    if not match:
        raise ValueError(f"unsupported subtitle timestamp: {value}")
    fraction = match.group("fraction").ljust(3, "0")[:3]
    return (
        int(match.group("hours") or 0) * 3_600_000
        + int(match.group("minutes")) * 60_000
        + int(match.group("seconds")) * 1_000
        + int(fraction)
    )


def _fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _saved_marker(path: Path, digest: bytes) -> Path:
    marker = path.with_name(f"{path.name}.{digest.hex()}.saved")
    # The draft can fit under MAX_PATH while its receipt does not. Use the
    # extended spelling of the same file for creation, lookup and retirement.
    if os.name != "nt" or not marker.is_absolute():
        return marker
    name = str(marker)
    if name.startswith(("\\\\?\\", "\\\\.\\")) or len(name.encode("utf-16-le", "surrogatepass")) < 260 * 2:
        return marker
    # Extended paths bypass the ordinary Win32 handling of ".." and trailing dots.
    name = os.path.abspath(name)
    if name.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + name[2:])
    return Path("\\\\?\\" + name)


def _mark_saved(path: Path, version: publication.Destination, fingerprint: str) -> None:
    if not version.digest:
        return
    marker = _saved_marker(path, version.digest)
    held = Lease(marker, exclusive=True, fresh=True)
    try:
        info = os.fstat(held.fd)
        data = json.dumps([marker.name, info.st_dev, info.st_ino, fingerprint]).encode("ascii")
        if os.write(held.fd, data) != len(data):
            raise OSError("Incomplete receipt")
        os.fsync(held.fd)
        held.check()
    finally:
        held.close()


def _retire_marker(version: publication.Destination) -> None:
    # Only receipts carrying creation evidence qualify. Keep legacy hashes.
    if not version.digest:
        return
    marker = _saved_marker(version.path, version.digest)
    try:
        held = Lease(marker, exclusive=True)
        try:
            info = os.fstat(held.fd)
            if info.st_size > 512 or not os.path.samestat(version.parent, marker.parent.stat()):
                return
            name, device, inode, digest = json.loads(os.read(held.fd, 513))
            if ((name, device, inode) != (marker.name, info.st_dev, info.st_ino)
                    or not re.fullmatch("[0-9a-f]{64}", digest)):
                return
            held.check()
        finally:
            held.close()
        publication.Stage(marker, info, version.parent).retire()
    except (OSError, TypeError, ValueError, RecursionError):
        pass


def _atomic_json(path: Path, payload: dict[str, Any],
                 version: publication.Destination | None) -> publication.Destination:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2).replace("\n", os.linesep)
    encoded = data.encode("utf-8-sig")
    stage = publication.sibling(path.parent, encoded)
    try:
        publication.promote(stage, encoded, [path], replacement=version)
    finally:
        stage.retire()
    # Promotion has committed. Bind to the held object's post-rename identity.
    expected = stage.published or stage.identity
    digest = hashlib.sha256(encoded).digest()
    try:
        try:
            result = publication.Destination.capture(path)
        except OSError:
            stage.verify(encoded, path)
            result = publication.Destination(path, stage.parent, path.lstat(), digest)
        if (result.identity is None or not os.path.samestat(result.identity, expected)
                or result.identity.st_nlink != 1 or result.digest != digest):
            raise ValueError("Draft changed")
        return result
    except (ValueError, OSError):
        raise OSError("Draft was published but could not be verified. Reopen the track before editing.") from None



class TrackDocument:
    """One parsed track with optimistic revisions, undo/redo, and crash drafts."""

    def __init__(
        self,
        candidate: SubtitleCandidate,
        source_path: Path,
        media_path: Path,
        draft_root: Path,
        *, durable: bool = False, input_encoding: str = "auto",
        session: PlaybackSession | None = None,
    ) -> None:
        self.candidate = candidate
        self._session = session
        self.reading_profile, self.arabic_style = review_limits(candidate.language or "auto", {})
        self.source_path = source_path.expanduser().resolve()
        self._original_source = self.source_path
        self.media_path = media_path.expanduser().resolve()
        self.source_fingerprint = _fingerprint(self.source_path)
        if candidate.origin == "ocr" and not candidate.manual_ocr_identity:
            input_encoding = "utf-8-sig"
        elif candidate.origin == "embedded":
            input_encoding = embedded_encoding(self.source_path, input_encoding)
        decision = read_subtitle_text(self.source_path, override=input_encoding)
        if decision.source_sha256 != self.source_fingerprint:
            raise ValueError("Subtitle changed while opening review. Reopen the track.")
        self.document: SubtitleDocument = checked_document(decision, self.source_path.suffix)
        if not self.document.units:
            raise ValueError("subtitle track contains no editable text cues")
        self._review_units: list[Any] = []
        self._unit_by_id: dict[str, Any] = {}
        self._ordinal_by_id: dict[str, int] = {}
        self._refresh_review_units()
        self.edits: dict[str, str] = {}
        self.revision = 0
        self.draft_restored = False
        self._review_required: set[str] = set()
        self._undo: list[tuple[str, str, str, bool]] = []
        self._redo: list[tuple[str, str, str, bool]] = []
        self._lock = threading.RLock()
        self.draft_warning = False
        self._draft_version: publication.Destination | None
        self._held: ExitStack
        self._locked: bool
        self._draft_root = draft_root.absolute()
        self._durable = durable
        self._closed = False
        track = candidate.id if candidate.origin in {"ocr", "embedded"} else str(self.source_path)
        # Keep historical drafts discoverable. New OCR drafts additionally bind the
        # effective recognition settings and source, even for identical transcripts.
        if candidate.origin == "embedded" and candidate.track is not None:
            # A second view of the stream has a new session ID but the same drafts.
            track = embedded_id(self.media_path, candidate.track)
        elif candidate.manual_ocr_identity:
            track = candidate.manual_ocr_identity
        elif candidate.origin == "ocr" and candidate.derived_from:
            track = "ocr-" + candidate.derived_from
        if self.document.interpretation:
            old = (media_fingerprint(self.media_path) + ":" + track).encode("utf-8", "surrogatepass")
            previous = self._draft_root / hashlib.sha256(old).hexdigest()
            if any(previous.glob("*.draft.json")):
                self.document.parse_warnings.append("An earlier draft exists for a previous reading of this file.")
        self._open_drafts(track + self.document.interpretation)

    @property
    def format(self) -> str:
        return self.document.output_ext.lstrip(".")

    @property
    def dirty(self) -> bool:
        return bool(self.edits)

    def _text(self, cue_id: str) -> str:
        if cue_id in self.edits:
            return self.edits[cue_id]
        unit = self._unit_by_id.get(cue_id)
        if unit is None:
            raise ValueError("subtitle cue not found")
        return self._display_original(unit.id)

    def _refresh_review_units(self) -> None:
        self._review_units = [
            unit for unit in self.document.units if not (unit is self.document.units[0] and unit.id == authored_credit_id(self.document))
        ]
        self._unit_by_id = {unit.id: unit for unit in self._review_units}
        self._ordinal_by_id = {
            unit.id: index for index, unit in enumerate(self._review_units)
        }

    def _display_original(self, cue_id: str) -> str:
        unit = self._unit_by_id.get(cue_id)
        if unit is None:
            raise ValueError("subtitle cue not found")
        return display_text(unit, self.document.format)

    def _row(self, ordinal: int) -> CueRow:
        unit = self._review_units[ordinal]
        start = unit.tags.get("__start__", "")
        end = unit.tags.get("__end__", "")
        return CueRow(
            id=unit.id,
            ordinal=ordinal + 1,
            start=start,
            end=end,
            start_ms=timestamp_to_ms(start),
            end_ms=timestamp_to_ms(end),
            original_text=self._display_original(unit.id),
            text=self.edits.get(unit.id, self._display_original(unit.id)),
        )

    def public(self) -> dict[str, Any]:
        return {
            "track": {**self.candidate.public(), "dirty": self.dirty},
            "format": self.format,
            "cue_count": len(self._review_units),
            "revision": self.revision,
            "dirty": self.dirty,
            "warnings": self.document.parse_warnings,
            "draft_warning": self.draft_warning,
            "draft_restored": self.draft_restored,
            "review_required": sorted(self._review_required),
            "draft_id": self._draft_path.name.split(".")[0] if self.dirty else "",
            "draft_choices": [
                {"id": token, "revision": payload["revision"], "count": len(payload["edits"])}
                for token, (_, payload) in self._choices.items()
            ],
            "can_undo": bool(self._undo),
            "can_redo": bool(self._redo),
        }

    def _reading(self, row: CueRow) -> dict[str, Any]:
        unit = self._unit_by_id[row.id]
        raw = self._payload(row.id, row.text) if row.id in self.edits and row.id not in self._review_required else unit.original_text
        return cue_reading(raw, self.document.format, (row.end_ms - row.start_ms) / 1000,
                           self.reading_profile, unit=unit, arabic_style=self.arabic_style)

    def _public_row(self, row: CueRow) -> dict[str, Any]:
        return {**row.public(), "reading": None if row.id in self._review_required else self._reading(row),
                "speaker": self._unit_by_id[row.id].tags.get("__speaker__", "")}

    def index(self, *, reading_settings: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            if reading_settings is not None:
                self.reading_profile, self.arabic_style = review_limits(self.candidate.language or "auto", reading_settings)
            return {
                **self.public(),
                "suggested_output": str(self._default_output()),
                "cues": [
                    {
                        "id": row.id,
                        "ordinal": row.ordinal,
                        "start_ms": row.start_ms,
                        "end_ms": row.end_ms,
                        "style_issue": row.id not in self._review_required and bool(self._reading(row)["issues"]),
                    }
                    for row in (self._row(index) for index in range(len(self._review_units)))
                ],
            }

    def search(self, query: str, *, limit: int = 2_000) -> dict[str, Any]:
        """Return bounded cue matches without exposing the whole track to the browser."""
        needle = query.strip().casefold()
        if not needle:
            return {**self.public(), "query": "", "matches": [], "truncated": False}
        limit = max(1, min(10_000, limit))
        with self._lock:
            matches: list[dict[str, Any]] = []
            truncated = False
            for ordinal in range(len(self._review_units)):
                row = self._row(ordinal)
                if needle not in row.text.casefold():
                    continue
                if len(matches) >= limit:
                    truncated = True
                    break
                matches.append(self._public_row(row))
            return {
                **self.public(),
                "query": query.strip(),
                "matches": matches,
                "truncated": truncated,
            }

    def cues(self, start: int = 0, limit: int = 80) -> dict[str, Any]:
        start = max(0, start)
        limit = max(1, min(200, limit))
        end = min(len(self._review_units), start + limit)
        with self._lock:
            return {
                **self.public(),
                "start": start,
                "limit": limit,
                "cues": [self._public_row(self._row(index)) for index in range(start, end)],
            }

    def _validated(self, cue_id: str, text: str) -> str:
        if self.document.format == "ass":
            text = re.sub(r"[\v\f\x85\u2028\u2029]", "\n", text)
            text = "\n".join(line for line in physical_lines(text) if line.strip())
        return validate_payload(self._display_original(cue_id), text)

    def _payload(self, cue_id: str, text: str) -> str:
        unit = self._unit_by_id[cue_id]
        stable = stabilize_edit(unit.original_text, text, self.candidate.language, ass=False)
        rendered = _restore_protected_layout(
            unit, stable, ass_breaks=self.document.format == "ass", vtt=self.document.format == "vtt",
        )
        verify_visible(unit, self.document.format, stable, rendered)
        return rendered

    def _render(self, expected: dict[str, str] | None = None) -> str:
        if expected is not None and self._review_required:
            raise ValueError("Check recovered edits before saving. Cue IDs: " + ", ".join(sorted(self._review_required)))
        rendered_edits = {}
        for cue_id, text in self.edits.items():
            if cue_id in self._review_required:
                continue  # Preview the source until the old interpretation is reconciled.
            rendered_edits[cue_id] = self._payload(cue_id, self._validated(cue_id, text))
        if expected is not None:
            expected.update(rendered_payloads(self.document, rendered_edits, raw=True))
        return rebuild_subtitle(self.document, rendered_edits, raw=True)

    def content(self) -> dict[str, Any]:
        with self._lock:
            return {**self.public(), "content": self._render()}

    def patch(self, cue_id: str, text: str, expected_revision: int) -> dict[str, Any]:
        if len(text) > 50_000:
            raise ValueError("cue text is too large")
        with self._editing():
            self._check_revision(expected_revision)
            old = self._text(cue_id)
            text = self._validated(cue_id, text)
            pending = cue_id in self._review_required
            if text == old and not pending:
                return {**self.public(), "cue": self._public_row(self._row_by_id(cue_id))}
            original = self._display_original(cue_id)
            if text != original:
                self._payload(cue_id, text)
            self._review_required.discard(cue_id)
            if text == original:
                self.edits.pop(cue_id, None)
            else:
                self.edits[cue_id] = text
            self._undo.append((cue_id, old, text, pending))
            self._redo.clear()
            self.revision += 1
            self._save_draft()
            return {**self.public(), "cue": self._public_row(self._row_by_id(cue_id))}

    def undo(self, expected_revision: int) -> dict[str, Any]:
        with self._editing():
            self._check_revision(expected_revision)
            if not self._undo:
                raise ValueError("there is no edit to undo")
            cue_id, old, new, pending = self._undo.pop()
            if pending:
                self._review_required.add(cue_id)
                self.edits[cue_id] = old
            else:
                self._set_text(cue_id, old)
            self._redo.append((cue_id, old, new, pending))
            self.revision += 1
            self._save_draft()
            return {**self.public(), "cue": self._public_row(self._row_by_id(cue_id))}

    def redo(self, expected_revision: int) -> dict[str, Any]:
        with self._editing():
            self._check_revision(expected_revision)
            if not self._redo:
                raise ValueError("there is no edit to redo")
            cue_id, old, new, pending = self._redo.pop()
            self._review_required.discard(cue_id)
            self._set_text(cue_id, new)
            self._undo.append((cue_id, old, new, pending))
            self.revision += 1
            self._save_draft()
            return {**self.public(), "cue": self._public_row(self._row_by_id(cue_id))}

    def save(
        self, output_path: Path | None = None, *, allow_overwrite: bool = False,
        expected_revision: int | None = None,
    ) -> Path:
        # Match session removal's lock order. Add/select must not observe a file
        # between its publication and the update to the track that owns it.
        session = self._session
        with session._lock if session else nullcontext(), self._lock:
            revision = self.revision if expected_revision is None else expected_revision

            def recheck() -> None:
                self._check_revision(revision)
                if _fingerprint(self.source_path) != self.source_fingerprint:
                    raise ValueError("source subtitle changed since opening; reopen before saving")

            if self.candidate.origin == "ocr" and any(not self._text(k).strip() for k in self._unit_by_id):
                raise ValueError("Fill the blank OCR cues before saving a reviewed copy.")
            recheck()
            replacement = None
            protected: tuple[Path, ...] = (self._original_source, self.source_path, self.media_path, self._draft_path)
            if output_path is not None:
                requested = output_path.expanduser().absolute()
                if session is not None:
                    protected += tuple(item.path for item in session.candidates.values() if item.path is not None)
                    # Published tracks now point at their copies. Their input files remain protected.
                    protected += tuple(doc._original_source for doc in session.documents.values())
                if publication.protected_path(requested, protected):
                    raise ValueError("playback review never overwrites the selected subtitle")
                if requested.suffix.casefold() != self.source_path.suffix.casefold():
                    raise ValueError("reviewed subtitle must keep its original subtitle format")
                if os.path.lexists(requested) and not allow_overwrite:
                    raise ValueError("reviewed subtitle already exists; explicit overwrite confirmation is required")
                if allow_overwrite and requested.parent.is_dir():
                    replacement = publication.Destination.capture(requested)
                candidates = iter([requested])
            else:
                candidates = publication.review_names(self._review_base())
            expected: dict[str, str] = {}
            rendered = self._render(expected)
            destination, verified = publication.reviewed(
                self.document, rendered, candidates, protected=protected, replacement=replacement,
                recheck=recheck, numbered=output_path is None, expected=expected, preserve_markup=True,
            )
            fingerprint = _fingerprint(destination)
            expected_digest = verified.source_sha256
            if fingerprint != expected_digest:
                raise ValueError("reviewed subtitle changed after publication")
            self.document = verified
            self._refresh_review_units()
            self.source_path = destination.resolve()
            self.source_fingerprint = fingerprint
            if self.candidate.origin == "embedded":
                if session is not None:
                    session.keep_embedded_source(self.candidate)
                self.candidate.origin = "sidecar"
                self.candidate.track = None
                self.candidate.codec = self.format
            self.candidate.path = self.source_path
            self.candidate.source_ref = file_reference(self.source_path)
            self.edits.clear()
            self.draft_restored = False
            self._undo.clear()
            self._redo.clear()
            self.revision += 1
            self.draft_warning = False
            try:
                self._retire_draft(strict=True)
            except (ValueError, OSError):
                # A matching receipt inhibits automatic restore only. It never
                # authorizes deletion or prevents explicit recovery.
                self.draft_warning = True
                if self._draft_version and self._draft_version.digest:
                    try:
                        _mark_saved(self._draft_path, self._draft_version, fingerprint)
                    except (ValueError, OSError):
                        # Even on a read-only draft volume the current session
                        # knows this exact draft was saved. Keep explicit recovery.
                        if session is not None:
                            session._saved_drafts.add((self._draft_path, self._draft_version.digest))
            self._held.close()
            self._open_drafts(str(self.source_path) + self.document.interpretation)
            return destination

    def _default_output(self) -> Path:
        # Suggestions are advisory. Saving always races for a free name atomically.
        base = self._review_base()
        for path in publication.review_names(base):
            if not os.path.lexists(path):
                return path
        raise ValueError("too many reviewed copies in this directory")

    def _review_base(self) -> Path:
        if self.candidate.origin in {"embedded", "ocr"}:
            language = self.candidate.language if self.candidate.language != "auto" else "und"
            base = self.media_path.with_name(
                f"{self.media_path.stem}.{language}{self.source_path.suffix}",
            )
            return base
        return self.source_path

    def _set_text(self, cue_id: str, text: str) -> None:
        original = self._display_original(cue_id)
        if text == original:
            self.edits.pop(cue_id, None)
        else:
            self.edits[cue_id] = text

    def _row_by_id(self, cue_id: str) -> CueRow:
        index = self._ordinal_by_id.get(cue_id)
        if index is None:
            raise ValueError("subtitle cue not found")
        return self._row(index)

    def _check_revision(self, expected_revision: int) -> None:
        if self._closed or self._choices:
            raise ValueError("Reopen the track or select a playback draft before editing.")
        if expected_revision != self.revision:
            raise RevisionConflict(
                f"track revision changed (expected {expected_revision}, current {self.revision})",
            )

    def _retire_draft(self, *, strict: bool = False) -> None:
        version = self._draft_version
        if version is None or version.identity is None:
            return
        try:
            version.verify(self._draft_path)
            publication.Stage(self._draft_path, version.identity, version.parent).retire()
            if os.path.lexists(self._draft_path):
                raise ValueError("Could not retire playback draft")
            _retire_marker(version)
            self._draft_version = None
        except (ValueError, OSError):
            if strict:
                raise

    def _save_draft(self) -> None:
        if not self.edits:
            self._retire_draft(strict=True)
            return
        for root in (self._draft_root, self._draft_path.parent):
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            binding(root)
        if self._durable and not self._locked:
            self._held.enter_context(lease(self._draft_path, exclusive=True))
            self._locked = True
        previous = self._draft_version
        # Manual transcripts already bind parent, language, path and bytes in the draft association.
        from_ocr = (self.candidate.origin == "ocr" and not self.candidate.manual_ocr_identity
                    and self.source_path == self._original_source)
        self._draft_version = _atomic_json(self._draft_path, {
            "schema": 3,
            **({"ocr_identity": self.candidate.id} if from_ocr else {}),
            "review_required": sorted(self._review_required),
            "association": self._association,
            "id": self._draft_path.name.split(".")[0],
            "source_fingerprint": self.source_fingerprint,
            "revision": self.revision,
            "edits": self.edits,
        }, self._draft_version)
        if previous and previous.digest != self._draft_version.digest:
            _retire_marker(previous)

    def _open_drafts(self, track: str) -> None:
        association = media_fingerprint(self.media_path) + ":" + track
        self._association = hashlib.sha256(association.encode("utf-8", "surrogatepass")).hexdigest()
        root = self._draft_root / self._association
        self._draft_path = root / (secrets.token_hex(16) + ".draft.json")
        self._draft_version = None
        self._choices: dict[str, tuple[publication.Destination, dict[str, Any]]] = {}
        self._held = ExitStack()
        self._locked = False
        if not root.exists():
            return
        binding(root)
        for path in root.glob("*.draft.json"):
            token = path.name.split(".")[0]
            if not re.fullmatch(r"[a-f0-9]{32}\.draft\.json", path.name):
                continue
            try:
                with ExitStack() as trial:
                    if self._durable:
                        trial.enter_context(lease(path, exclusive=True))
                    version = publication.Destination.capture(path)
                    payload = json.loads(path.read_text(encoding="utf-8-sig"))
                    version.verify(path)
                    if self._valid_draft(payload, token):
                        self._choices[token] = version, payload
            except (OSError, ValueError, RecursionError):
                continue
        if len(self._choices) == 1:
            version, _ = next(iter(self._choices.values()))
            if version.digest and (
                os.path.lexists(_saved_marker(version.path, version.digest))
                or (self._session is not None and (version.path, version.digest) in self._session._saved_drafts)
            ):
                return
            try:
                self._restore(next(iter(self._choices)))
            except (ValueError, OSError):
                pass  # Another session won the lease. Never overwrite it.

    def _valid_draft(self, payload: Any, token: str) -> bool:
        if not isinstance(payload, dict):
            return False
        edits = payload.get("edits")
        keys = {"schema", "association", "id", "source_fingerprint", "revision", "edits"}
        if payload.get("schema") == 3:
            keys.add("review_required")
            if "ocr_identity" in payload:
                if self.candidate.origin != "ocr" or payload["ocr_identity"] != self.candidate.id:
                    return False
                keys.add("ocr_identity")
            pending = payload.get("review_required")
            if not isinstance(pending, list) or not isinstance(edits, dict) or not all(
                isinstance(k, str) and k in edits for k in pending
            ):
                return False
        elif payload.get("schema") != 2:
            return False
        return (
            set(payload) == keys and payload["id"] == token
            and payload["association"] == self._association
            and payload["source_fingerprint"] == self.source_fingerprint
            and type(payload["revision"]) is int and payload["revision"] > 0
            and isinstance(edits, dict) and bool(edits)
            and all(k in self._unit_by_id and isinstance(v, str) and len(v) <= 50_000
                    and not re.search(r"[\ud800-\udfff]", v) for k, v in edits.items())
        )

    def _restore(self, token: str) -> None:
        version, payload = self._choices[token]
        path = self._draft_path.parent / (token + ".draft.json")
        with ExitStack() as trial:
            if self._durable:
                trial.enter_context(lease(path, exclusive=True))
            version.verify(path)
            if _fingerprint(self.source_path) != self.source_fingerprint:
                raise ValueError("Playback source changed")
            self._held = trial.pop_all()
        self._locked = True
        self._draft_path, self._draft_version = path, version
        self.edits = payload["edits"].copy()
        self._review_required = set(payload.get("review_required", []))
        for cue_id, text in self.edits.items():
            unit = self._unit_by_id[cue_id]
            if (payload["schema"] == 2 and
                    display_text(unit, self.document.format, legacy=True) != self._display_original(cue_id)):
                self._review_required.add(cue_id)
            try:
                self._payload(cue_id, self._validated(cue_id, text))
            except ValueError:
                self._review_required.add(cue_id)
        self.revision = payload["revision"]
        self.draft_restored = True
        self._choices.clear()

    def choose_draft(self, token: str, action: str, revision: int) -> dict[str, Any]:
        with self._lock:
            if self._closed or revision != self.revision:
                raise RevisionConflict("Playback track changed")
            if action == "restore" and token in self._choices:
                self._restore(token)
            elif action == "discard" and self.dirty and token == self._draft_path.name.split(".")[0]:
                self._retire_draft(strict=True)
                self.edits.clear()
                self._review_required.clear()
                self._undo.clear()
                self._redo.clear()
                self.draft_restored = False
                self.revision += 1
            else:
                raise ValueError("Invalid playback draft selection")
            return self.public()

    @contextmanager
    def _editing(self) -> Iterator[None]:
        with self._lock:
            previous = self.edits.copy(), list(self._undo), list(self._redo), self.revision, self._review_required.copy()
            try:
                yield
            except BaseException:
                self.edits, self._undo, self._redo, self.revision, self._review_required = previous
                raise

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._held.close()


def materialize_candidate(
    candidate: SubtitleCandidate,
    media_path: Path,
    cache_root: Path,
    *,
    extraction: Path | None = None,
    durable: bool = False, input_encoding: str = "auto",
    session: PlaybackSession | None = None,
) -> TrackDocument:
    if candidate.needs_ocr:
        raise ValueError("image-based subtitle must be OCR-converted before it can be edited")
    source_path = candidate.path
    if source_path is None and candidate.origin == "embedded" and candidate.track is not None:
        options: dict[str, Any] = {"choice": input_encoding} if input_encoding != "auto" else {}
        source_path = extract_embedded_subtitle(
            media_path, candidate.track, extraction or cache_root / "extracted",
            **options,
        )
    if source_path is None or source_path.suffix.casefold() not in SUPPORTED_EDITABLE:
        raise ValueError("selected subtitle is not an editable text track")
    root = state_directory().parent if durable else cache_root
    return TrackDocument(candidate, source_path, media_path, root / "drafts", durable=durable,
                         input_encoding=input_encoding, session=session)
