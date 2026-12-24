"""Job glossary decisions shared by integrated and standalone subtitle review."""
from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from typing import Any

from nyx_ai_translator.languages import LANG_CODE_RE, normalize_language
from nyx_ai_translator.pipeline.glossary import (
    analyze_glossary_local, approved_forms, global_terms, select_glossary, term_matches, visible_term_text,
)
from nyx_ai_translator.storage import leases, publication


INVALID = "This glossary file is invalid or unsafe. Subtitle review is still available."
STALE = "The glossary or subtitles changed. Reopen review before saving."
CONFLICT = "This rendering conflicts with an approved term or alias."
LIMIT = 1_000_000  # read_glossary's input limit
STATUSES = ("proposed", "approved", "rejected")
CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")


def _language(value: str) -> str:
    code = normalize_language(value)
    if code == "auto":
        return ""
    if not LANG_CODE_RE.fullmatch(code) or code.startswith("und-"):
        raise ValueError("Check the language codes for this glossary row.")
    return code


def _filename_code(path: Path) -> str:
    from nyx_ai_translator.core import FILENAME_SUBTITLE_MARKERS, source_language_from_filename

    stem = re.sub(r"(?:\.(?:\d+|reviewed|failed|partial))+$", "", path.stem)
    code = stem.rpartition(".")[2]
    base = re.split("[-_]", code)[0]
    if (base.casefold() not in FILENAME_SUBTITLE_MARKERS
            and (len(base) == 2 or source_language_from_filename(Path(f"clip.{base}.srt")))
            and LANG_CODE_RE.fullmatch(normalize_language(code))):
        return normalize_language(code)
    return ""


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(INVALID)
        result[key] = value
    return result


def _read(path: Path, destination: publication.Destination) -> list[dict[str, Any]]:
    # A job creates a list. Never reinterpret a flat import, project envelope
    # or cue-scoped file as a set of editable job proposals.
    with path.open("rb") as stream:
        if not destination.identity or not os.path.samestat(destination.identity, os.fstat(stream.fileno())):
            raise ValueError(STALE)
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT or hashlib.sha256(raw).digest() != destination.digest:
        raise ValueError(STALE)
    rows = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(rows, list):
        raise ValueError(INVALID)
    for row in rows:
        if (not isinstance(row, dict) or row.get("status") not in STATUSES
                or "cue_scope" in row or "scope" in row
                or any(not isinstance(row.get(k, ""), str) for k in (
                    "source_term", "target_term", "suggested_target", "kind", "source_language", "target_language"))
                or not row.get("source_term", "").strip()
                or CONTROLS.search(row["source_term"])
                or not isinstance(row.get("example_cue_ids", []), list)
                or any(not isinstance(i, str) for i in row.get("example_cue_ids", []))):
            raise ValueError(INVALID)
        _language(row.get("source_language", ""))
        _language(row.get("target_language", ""))
        if any(CONTROLS.search(form) for form in approved_forms(row)):
            raise ValueError(INVALID)
    # Reject unpaired surrogates and nonfinite numbers before returning data to either UI.
    json.dumps(rows, allow_nan=False, ensure_ascii=False).encode("utf-8")
    return rows


def _approve(row, payload, source_hint):
    value = payload.get("target_term", row.get("target_term") or row.get("suggested_target") or "")
    if (not 0 < len(value.strip()) <= 200 or CONTROLS.search(value)
            or not value.strip(" \t\u200b\u200c\u200d\u200e\u200f\ufeff").strip()):
        raise ValueError("Enter a non-empty single-line rendering of at most 200 characters.")
    row["target_term"] = value.strip()
    for field in ("source_language", "target_language"):
        old = _language(row.get(field, ""))
        new = _language(payload.get(field, ""))
        code = old or new or (source_hint if field == "source_language" else "")
        # Only an omitted field can inherit a filename hint. A new decision
        # must never create an approval that applies to every source language.
        if (field in payload and not new) or (old and new and old != new) or (
            field == "source_language" and "row_id" in payload and not code
        ):
            raise ValueError("Check the language codes for this glossary row.")
        if code:
            row[field] = code
        elif field == "target_language":
            raise ValueError("Confirm the target language code.")


class ReviewGlossary:
    """A session binds one file and one immutable set of row tokens at a time."""

    def __init__(self, source, output, units, aligned):
        self.source, self.output = source, output
        self.source_code = _filename_code(source)
        self.target_code = _filename_code(output)
        self.base = output.with_suffix(".glossary.json")
        self.revision = secrets.token_urlsafe(16)
        self.path: Path | None = None
        self.rows: list[dict[str, Any]] = []
        self.ids: list[str] = []
        self.examples: list[list[str]] = []
        self.error = ""
        self.files: dict[str, tuple[int, ...]] = {}
        self.cues = {u.id: (visible_term_text(u.text), visible_term_text(aligned[u.id].text)) for u in units}
        try:
            self.files = self._inventory()
            if not self.files:
                self._bind(self.base, [c.as_dict() for c in analyze_glossary_local(units)])
            elif len(self.files) == 1:
                path = self.base.with_name(next(iter(self.files)))
                if path == self.base:
                    self._bind(path)
        except (OSError, ValueError, RecursionError, OverflowError):
            self.error = INVALID

    def _inventory(self):
        # Inspect names and metadata only. A numbered companion proves no ownership.
        pattern = re.compile(re.escape(os.path.normcase(self.base.stem)) +
                             r"(?:\.(?:[2-9]|[1-9][0-9]{1,3}|10000))?\.json")
        files = {}
        for path in self.base.parent.iterdir():
            if pattern.fullmatch(os.path.normcase(path.name)):
                info = path.lstat()
                files[path.name] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        return files

    def _examples(self, row):
        term = row["source_term"]
        form = row.get("suggested_target", "").strip()
        ids = row.get("example_cue_ids") or self.cues
        examples = []
        for cue_id in ids:
            if cue_id not in self.cues:
                continue
            src, dst = self.cues[cue_id]
            if term_matches(term, src) and (not form or term_matches(form, dst)):
                examples.append(cue_id)
                if len(examples) == 3:
                    break
        return examples

    def _bind(self, path, local=None):
        if local is None and self.files[path.name][2] > LIMIT:
            raise ValueError(INVALID)
        destination = publication.Destination.capture(path)
        rows = local if local is not None else _read(path, destination)
        if self._inventory() != self.files:
            raise ValueError(STALE)
        self.examples = [self._examples(row) for row in rows]
        self.path, self.destination, self.rows = path, destination, rows
        self.ids = [secrets.token_urlsafe(12) for _ in rows]
        self.revision = secrets.token_urlsafe(16)

    def data(self):
        files = [{"name": name, "modified": datetime.fromtimestamp(info[3] / 1e9, UTC).isoformat(timespec="seconds")}
                 for name, info in sorted(self.files.items())]
        return {
            "glossary": [dict(row, row_id=key, example_cue_ids=examples)
                         for row, key, examples in zip(self.rows, self.ids, self.examples)],
            "glossary_revision": self.revision, "glossary_files": files,
            "glossary_file": self.path.name if self.path else "",
            "glossary_source_language": self.source_code, "glossary_target_language": self.target_code,
            "glossary_error": self.error,
        }

    def _decision(self, payload):
        legacy = set(payload) == {"source_term", "status"}
        if not legacy and (payload.get("revision") != self.revision or not payload.get("row_id")):
            raise ValueError(STALE)
        if payload.keys() - {"source_term", "status", "revision", "row_id", "target_term",
                             "source_language", "target_language"} or payload.get("status") not in STATUSES:
            raise ValueError("Invalid glossary decision.")
        matches = [i for i, row in enumerate(self.rows) if row["source_term"] == payload.get("source_term")
                   and (legacy or self.ids[i] == payload["row_id"])]
        if len(matches) != 1:
            raise ValueError("Choose a single glossary row.")
        index = matches[0]
        rows = self.rows.copy()
        row = rows[index] = dict(rows[index], status=payload["status"])
        if row["status"] == "approved":
            _approve(row, payload, self.source_code)
            selected = select_glossary(rows, row.get("source_language") or "auto", row["target_language"])
            try:
                terms = global_terms(selected)
            except ValueError as exc:
                raise ValueError(CONFLICT) from exc
            if any(terms.get(form) != row["target_term"] for form in approved_forms(row)):
                raise ValueError(CONFLICT)
        return rows

    def action(self, payload, check_inputs):
        if not isinstance(payload, dict) or not all(isinstance(v, str) for v in payload.values()):
            raise ValueError("Invalid glossary decision.")
        if self.error:
            raise ValueError(self.error)

        def recheck():
            check_inputs()
            if self._inventory() != self.files:
                raise ValueError(STALE)

        if "select_file" in payload:
            if set(payload) != {"select_file", "revision"} or payload["revision"] != self.revision:
                raise ValueError(STALE)
            name = payload["select_file"]
            if name not in self.files:
                raise ValueError(INVALID)
            recheck()
            try:
                self._bind(self.base.with_name(name))
            except (OSError, ValueError, RecursionError, OverflowError) as exc:
                raise ValueError(INVALID) from exc
            return
        if self.path is None:
            raise ValueError("Choose a glossary file first.")
        with leases.lease(self.path, exclusive=True):
            recheck()
            rows = self._decision(payload)
            data = json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8")
            if len(data) > LIMIT:
                raise ValueError("Glossary file exceeds the 1 MB safety limit.")
            publication.publish(data, [self.path], replacement=self.destination, recheck=recheck,
                                protected=(self.source, self.output))
            destination = publication.Destination.capture(self.path)
            files = self._inventory()
            # Do not adopt a concurrent replacement or silently accept a new companion.
            if (destination.digest != hashlib.sha256(data).digest() or self.path.name not in files
                    or files != {**self.files, self.path.name: files[self.path.name]}):
                raise ValueError(STALE)
            self.files, self.destination = files, destination
            self.rows = rows
            self.revision = secrets.token_urlsafe(16)
