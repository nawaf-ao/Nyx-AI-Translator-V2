"""Project glossary and translation-memory management and interchange."""

from __future__ import annotations

from collections import Counter
import csv
import io
import json
import sqlite3
import uuid
import xml.etree.ElementTree as XMLBuilder
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping

from nyx_ai_translator.storage import publication
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree as SafeElementTree  # type: ignore[import-untyped]
from defusedxml.common import DefusedXmlException  # type: ignore[import-untyped]

from nyx_ai_translator.languages import LANG_CODE_RE, normalize_language
from nyx_ai_translator.pipeline.glossary import approved_forms, validate_scope
from nyx_ai_translator.pipeline.memory import TranslationMemory, matching_memory, normalize_memory_text, storage_key

from .contracts import ProjectDefaults
from .store import ProjectError, ProjectStore


TERMINOLOGY_LIMIT = 25_000
IMPORT_SIZE_LIMIT = 5_000_000
VALID_STATUSES = frozenset({"proposed", "approved", "rejected"})
VALID_SCOPES = frozenset({"project", "global"})
_TMX_FIELDS = ("scope", "source", "cue_scope", "approved_aliases", "context_hash", "created_at", "any_target")
# The translation engine creates only the core columns. Reads supply the editor
# metadata until a user saves it, without changing the project on disk.
_MEMORY_DEFAULTS = {
    "confidence": 1.0, "category": "phrase", "notes": "", "source": "translation",
    "scope": "project", "created_at": "",
}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class GlossaryEntry:
    id: str
    source_term: str
    target_term: str
    source_language: str = "auto"
    target_language: str = ""
    status: str = "proposed"
    category: str = "term"
    confidence: float = 1.0
    notes: str = ""
    source: str = "manual"
    scope: str = "project"
    created_at: str = ""
    updated_at: str = ""
    cue_scope: dict[str, Any] | None = None
    approved_aliases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.id or not self.source_term.strip():
            raise ValueError("glossary entry requires an id and source term")
        if self.status not in VALID_STATUSES:
            raise ValueError("invalid glossary status")
        if self.scope not in VALID_SCOPES:
            raise ValueError("invalid glossary scope")
        if not 0 <= self.confidence <= 1:
            raise ValueError("glossary confidence must be between 0 and 1")

    def identity(self) -> tuple:
        occurrence = self.cue_scope
        bounds = (occurrence["source_sha256"], occurrence["first"], occurrence["last"]) if occurrence else ()
        return (self.source_term, normalize_language(self.target_language), self.scope, bounds,
                normalize_language(self.source_language))

    def as_dict(self) -> dict[str, Any]:
        row = asdict(self)
        if self.cue_scope is None:
            row.pop("cue_scope")
        if self.approved_aliases:
            row["approved_aliases"] = list(self.approved_aliases)
        else:
            row.pop("approved_aliases")
        return row

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any], *, default_target: str = "") -> "GlossaryEntry":
        timestamp = _now()
        target = str(value.get("target_term") or value.get("suggested_target") or "").strip()
        language = str(value.get("target_language") or "").strip()
        occurrence = validate_scope({**value, "target_term": target}) if "cue_scope" in value else None
        if "approved_aliases" in value:
            approved_forms({**value, "source_term": str(value.get("source_term") or "")})
        return cls(
            id=str(value.get("id") or uuid.uuid4()),
            source_term=str(value.get("source_term") or "").strip(),
            target_term=target,
            cue_scope=occurrence,
            approved_aliases=tuple(value.get("approved_aliases", [])),
            source_language=str(value.get("source_language") or "auto").strip(),
            target_language=language or (occurrence["target_language"].strip() if occurrence else default_target),
            status=str(value.get("status") or "proposed"),
            category=str(value.get("category") or value.get("kind") or "term").strip(),
            confidence=float(value.get("confidence", 1.0)),
            notes=str(value.get("notes") or ""),
            source=str(value.get("source") or "manual"),
            scope=str(value.get("scope") or "project"),
            created_at=str(value.get("created_at") or timestamp),
            updated_at=str(value.get("updated_at") or timestamp),
        )


def _import_language(value: Any, default: str, *, source: bool) -> str:
    # DictReader represents omitted trailing fields as None, as does JSON null.
    if value is None:
        value = ""
    if isinstance(value, str):
        raw = value.strip() or default
        if isinstance(raw, str) and raw.strip():
            code = normalize_language(raw)
            if (source and code == "auto") or (LANG_CODE_RE.fullmatch(code) and not code.startswith("und-")):
                return code
    if source:
        raise ProjectError("Set source_language to a language code or auto.")
    raise ProjectError("Set target_language to a language code such as fr.")


def _import_memory_row(row: Mapping[str, Any], defaults: ProjectDefaults, path: Path) -> dict[str, Any]:
    targets = defaults.target_languages
    return _memory_row({
        **row,
        "source_language": _import_language(row.get("source_language", ""), defaults.source_language, source=True),
        "target_language": _import_language(row.get("target_language", ""),
                                            targets[0] if len(targets) == 1 else "", source=False),
        "source_text": row.get("source_text", row.get("source_term")),
        "target_text": row.get("target_text", row.get("target_term")),
        "source": row.get("source") or f"import:{path.name}",
    })


def _memory_row(value: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for field, default in (
        ("source_text", ""), ("target_text", ""), ("context_hash", ""), ("source_language", "auto"),
        ("target_language", "ar"), ("status", "proposed"), ("category", "phrase"), ("notes", ""),
        ("source", "manual"), ("scope", "project"), ("created_at", _now()),
    ):
        text = value.get(field, default)
        if not isinstance(text, str):
            raise ProjectError(f"invalid memory {field}")
        row[field] = text or ("" if field == "created_at" else default)
    if not row["source_text"].strip() or not row["target_text"].strip():
        raise ProjectError("memory source and target text are required")
    try:
        row["confidence"] = float(value.get("confidence", 1.0))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ProjectError("invalid memory confidence") from exc
    if (row["status"] not in VALID_STATUSES or row["scope"] not in VALID_SCOPES
            or not 0 <= row["confidence"] <= 1):
        raise ProjectError("invalid memory status, scope, or confidence")
    row["source_normalized"] = storage_key(row["source_text"])
    return row


def _identity(row) -> tuple[str, str, str, str]:
    return (row["source_language"], row["target_language"],
            normalize_memory_text(row["source_text"]), row["context_hash"])


def _write_memory(db: sqlite3.Connection, row: dict[str, Any], entry_id: int | None) -> int:
    if entry_id is None:
        cursor = db.execute(
            """INSERT INTO translations(source_language,target_language,source_normalized,source_text,
                   target_text,context_hash,status,confidence,category,notes,source,scope,created_at)
               VALUES(:source_language,:target_language,:source_normalized,:source_text,:target_text,
                   :context_hash,:status,:confidence,:category,:notes,:source,:scope,:created_at)""", row)
        if cursor.lastrowid is None:
            raise ProjectError("translation-memory insert did not return an entry id")
        return cursor.lastrowid
    db.execute(
        """UPDATE translations SET source_language=:source_language,target_language=:target_language,
               source_normalized=:source_normalized,source_text=:source_text,target_text=:target_text,
               context_hash=:context_hash,status=:status,confidence=:confidence,category=:category,
               notes=:notes,source=:source,scope=:scope,updated_at=CURRENT_TIMESTAMP WHERE id=:id""",
        {**row, "id": entry_id})
    return entry_id


class TerminologyManager:
    def __init__(self, store: ProjectStore) -> None:
        self.store = store

    @staticmethod
    def _migrate_memory(db: sqlite3.Connection) -> None:
        columns = {row[1] for row in db.execute("PRAGMA table_info(translations)")}
        for name, default in _MEMORY_DEFAULTS.items():
            if name not in columns:
                kind = "REAL" if isinstance(default, float) else "TEXT"
                db.execute(f"ALTER TABLE translations ADD COLUMN {name} {kind} NOT NULL DEFAULT {default!r}")  # nosec B608

    def _default_target(self) -> str:
        targets = self.store.load().defaults.target_languages
        if not targets:
            raise ProjectError("choose a project target language first")
        return targets[0]

    def glossary_entries(
        self, *, query: str = "", status: str | None = None, errors: list[int] | None = None
    ) -> list[GlossaryEntry]:
        payload = self.store._read_json_recoverable(self.store.glossary_path)
        raw_entries = payload.get("entries", [])
        if not isinstance(raw_entries, list):
            raise ProjectError("glossary.json entries must be a list")
        entries = []
        for index, item in enumerate(raw_entries, 1):
            try:
                if not isinstance(item, dict):
                    raise ValueError("invalid glossary record")
                entries.append(GlossaryEntry.from_mapping(item))
            except (TypeError, ValueError, OverflowError) as exc:
                if errors is None:  # Never save a partial view.
                    raise ProjectError(f"Invalid glossary row {index}: {exc}") from exc
                errors.append(index)
        needle = query.casefold().strip()
        return [
            entry for entry in entries
            if (not status or entry.status == status)
            and (
                not needle
                or needle in entry.source_term.casefold()
                or needle in entry.target_term.casefold()
                or needle in entry.notes.casefold()
            )
        ]

    def save_glossary(self, entries: Iterable[GlossaryEntry]) -> None:
        values = list(entries)
        if len(values) > TERMINOLOGY_LIMIT:
            raise ProjectError("project glossary exceeds the 25,000-entry safety limit")
        if len({entry.id for entry in values}) != len(values):
            raise ProjectError("glossary contains duplicate entry IDs")
        if len({entry.identity() for entry in values}) != len(values):
            raise ProjectError("glossary contains duplicate source/language/scope entries")
        with self.store.edit_lock():
            self.store._atomic_json(
                self.store.glossary_path,
                {"schema_version": 1, "entries": [entry.as_dict() for entry in values]},
            )

    def upsert_glossary(self, value: Mapping[str, Any]) -> GlossaryEntry:
        with self.store.edit_lock():
            entries = self.glossary_entries()
            old = next((row for row in entries if row.id == str(value.get("id") or "")), None)
            incoming = GlossaryEntry.from_mapping(
                {**(old.as_dict() if old else {}), **value, "updated_at": _now()},
                default_target="" if old else self._default_target(),
            )
            if old:
                entries[entries.index(old)] = incoming
            else:
                entries.append(incoming)
            self.save_glossary(entries)
            return incoming

    def set_glossary_status(self, entry_id: str, status: str) -> GlossaryEntry:
        if status not in VALID_STATUSES:
            raise ProjectError("invalid glossary status")
        with self.store.edit_lock():
            entries = self.glossary_entries()
            result: GlossaryEntry | None = None
            updated = []
            for entry in entries:
                if entry.id == entry_id:
                    result = GlossaryEntry.from_mapping({
                        **entry.as_dict(), "status": status, "updated_at": _now(),
                    })
                    updated.append(result)
                else:
                    updated.append(entry)
            if result is None:
                raise ProjectError("glossary entry not found")
            self.save_glossary(updated)
            return result

    def delete_glossary(self, entry_id: str) -> None:
        with self.store.edit_lock():
            entries = self.glossary_entries()
            remaining = [entry for entry in entries if entry.id != entry_id]
            if len(remaining) == len(entries):
                raise ProjectError("glossary entry not found")
            self.save_glossary(remaining)

    def merge_glossary(self, keep_id: str, remove_ids: Iterable[str]) -> GlossaryEntry:
        remove = set(remove_ids)
        if keep_id in remove:
            remove.remove(keep_id)
        with self.store.edit_lock():
            entries = self.glossary_entries()
            keep = next((entry for entry in entries if entry.id == keep_id), None)
            if keep is None or not remove:
                raise ProjectError("choose one kept entry and at least one different entry to merge")
            known = {entry.id for entry in entries}
            if not remove <= known:
                raise ProjectError("one or more glossary entries were not found")
            if any((entry.identity()[1:] != keep.identity()[1:] or entry.approved_aliases or keep.approved_aliases)
                   for entry in entries if entry.id in remove):
                raise ProjectError("Merge requires matching languages and scopes and no approved aliases")
            merged = GlossaryEntry.from_mapping({
                **keep.as_dict(),
                "notes": "\n".join(filter(None, [
                    keep.notes,
                    *[entry.notes for entry in entries if entry.id in remove],
                ])),
                "confidence": max(
                    [keep.confidence, *[entry.confidence for entry in entries if entry.id in remove]]
                ),
                "updated_at": _now(),
            })
            self.save_glossary([
                merged if entry.id == keep_id else entry
                for entry in entries if entry.id not in remove
            ])
            return merged

    def memory_entries(
        self, *, query: str = "", status: str | None = None
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM translations"
        parameters: list[Any] = []
        clauses = []
        if status:
            if status not in VALID_STATUSES:
                raise ProjectError("invalid memory status")
            clauses.append("status=?")
            parameters.append(status)
        if not self.store.memory_path.exists():
            return []
        with TranslationMemory(self.store.memory_path, read_only=True) as memory:
            db = memory.connection
            columns = {row[1] for row in db.execute("PRAGMA table_info(translations)")}
            if not columns:
                return []
            if query.strip():
                terms = ["source_text LIKE ?", "target_text LIKE ?"]
                if "notes" in columns:
                    terms.append("notes LIKE ?")
                clauses.append("(" + " OR ".join(terms) + ")")
                parameters.extend([f"%{query.strip()}%"] * len(terms))
            if clauses:
                sql += " WHERE " + " AND ".join(clauses)
            return [{**_MEMORY_DEFAULTS, **row} for row in db.execute(sql + " ORDER BY id", parameters)]

    def upsert_memory(self, value: Mapping[str, Any]) -> dict[str, Any]:
        entry_id = int(value["id"]) if value.get("id") not in (None, "") else None
        with closing(sqlite3.connect(self.store.memory_path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            self._migrate_memory(db)
            if entry_id is not None:
                old = db.execute("SELECT * FROM translations WHERE id=?", (entry_id,)).fetchone()
                if old is None:
                    raise ProjectError("memory entry not found")
                row = _memory_row({**old, **value, "source": old["source"]})
                # The editor cannot establish context for different dialogue or a different pair.
                row["context_hash"] = old["context_hash"] if _identity(row)[:3] == _identity(old)[:3] else ""
            else:
                row = _memory_row(value)
            if any(m["id"] != entry_id and m["target_text"] == row["target_text"]
                   for m in matching_memory(db, row["source_text"], row["source_language"],
                                            row["target_language"], row["context_hash"])):
                raise ProjectError("duplicate memory entry; both existing rows were kept")
            entry_id = _write_memory(db, row, entry_id)
            return dict(db.execute("SELECT * FROM translations WHERE id=?", (entry_id,)).fetchone())

    def _import_memory(self, values, conflict: str) -> dict[str, int]:
        if not isinstance(values, list) or len(values) > TERMINOLOGY_LIMIT or not all(isinstance(v, dict) for v in values):
            raise ProjectError("invalid or oversized memory import")
        rows = [_memory_row(value) for value in values]
        counts = Counter(_identity(row) for row in rows)
        added = replaced = skipped = 0
        with closing(sqlite3.connect(self.store.memory_path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            # Compare against the original rows, never a preceding insert from this file.
            seen = set()
            changes = []
            for row in rows:
                key = _identity(row)
                exact = (*key, row["target_text"])
                if exact in seen:
                    skipped += 1
                    continue
                seen.add(exact)
                matches = matching_memory(db, row["source_text"], row["source_language"],
                                          row["target_language"], row["context_hash"])
                # A later approved alternative would silently win the next lookup.
                if matches and (conflict == "skip" or any(m["target_text"] == row["target_text"] for m in matches)):
                    skipped += 1
                    continue
                if matches:
                    if len(matches) != 1 or counts[key] != 1:
                        raise ProjectError("ambiguous replacement in memory import")
                    changes.append((row, matches[0]["id"]))
                    replaced += 1
                else:
                    changes.append((row, None))
                    added += 1
            if changes:
                self._migrate_memory(db)
            for row, entry_id in changes:
                _write_memory(db, row, entry_id)
        return {"added": added, "replaced": replaced, "skipped": skipped}

    def set_memory_status(self, entry_id: int, status: str) -> dict[str, Any]:
        if status not in VALID_STATUSES:
            raise ProjectError("invalid memory status")
        with closing(sqlite3.connect(self.store.memory_path)) as db:
            cursor = db.execute(
                "UPDATE translations SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (status, entry_id),
            )
            if cursor.rowcount != 1:
                raise ProjectError("memory entry not found")
            db.commit()
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM translations WHERE id=?", (entry_id,)).fetchone()
            return {**_MEMORY_DEFAULTS, **row}

    def delete_memory(self, entry_id: int) -> None:
        with closing(sqlite3.connect(self.store.memory_path)) as db:
            cursor = db.execute("DELETE FROM translations WHERE id=?", (entry_id,))
            if cursor.rowcount != 1:
                raise ProjectError("memory entry not found")
            db.commit()

    @staticmethod
    def _read_import(path: Path) -> str:
        if not path.is_file():
            raise ProjectError("import file does not exist")
        if path.stat().st_size > IMPORT_SIZE_LIMIT:
            raise ProjectError("terminology import exceeds the 5 MB safety limit")
        return path.read_text(encoding="utf-8-sig")

    def _has_other_pairs(self, rows: list[dict[str, Any]]) -> bool:
        # Compare stored codes verbatim, just like matching_memory. Normalizing
        # a legacy alias here would hide a separate entry under Skip or Replace.
        if not self.store.memory_path.is_file():
            return False
        pairs: dict[tuple[str, str], set[tuple[str, str]]] = {}
        for row in rows:
            source, target, text, context = _identity(row)
            pairs.setdefault((text, context), set()).add((source, target))
        with TranslationMemory(self.store.memory_path, read_only=True) as memory:
            db = memory.connection
            if not db.execute("PRAGMA table_info(translations)").fetchone():
                return False
            for old in db.execute("SELECT source_language,target_language,source_text,context_hash FROM translations"):
                source, target, text, context = _identity(old)
                incoming = pairs.get((text, context))
                if incoming and incoming != {(source, target)}:
                    return True
        return False

    def preview_import(self, path: Path, kind: str) -> dict[str, Any]:
        if kind not in {"memory", "glossary"}:
            raise ProjectError("terminology kind must be glossary or memory")
        text = self._read_import(path)
        suffix = path.suffix.casefold()
        if suffix == ".json":
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ProjectError("invalid JSON terminology import") from exc
            rows = data.get("entries", []) if isinstance(data, dict) else data
        elif suffix == ".csv":
            rows = list(csv.DictReader(io.StringIO(text)))
        elif suffix == ".tmx":
            try:
                root = SafeElementTree.fromstring(text)
            except (ParseError, DefusedXmlException) as exc:
                raise ProjectError("invalid or unsafe TMX terminology import") from exc
            rows = []
            for unit in root.findall(".//tu"):
                properties = {
                    str(prop.attrib.get("type") or ""): "".join(prop.itertext())
                    for prop in unit.findall("./prop")
                }
                segments = []
                for variant in unit.findall("./tuv"):
                    segment = variant.find("./seg")
                    segments.append({
                        "language": variant.attrib.get("{http://www.w3.org/XML/1998/namespace}lang", ""),
                        "text": "".join(segment.itertext()) if segment is not None else "",
                    })
                if len(segments) >= 2:
                    rows.append({
                        "source_language": segments[0]["language"],
                        "target_language": segments[1]["language"],
                        "source_text": segments[0]["text"],
                        "target_text": segments[1]["text"],
                        "status": properties.get("x-nyx-status", "proposed"),
                        "category": properties.get("x-nyx-category", "term"),
                        "notes": properties.get("x-nyx-notes", ""),
                        "confidence": properties.get("x-nyx-confidence", "1"),
                        **{key: properties["x-nyx-" + key] for key in _TMX_FIELDS
                           if "x-nyx-" + key in properties},
                    })
        else:
            raise ProjectError("terminology import must be UTF-8 CSV, JSON, or TMX")
        if not isinstance(rows, list) or len(rows) > TERMINOLOGY_LIMIT:
            raise ProjectError("invalid or oversized terminology import")
        normalized = []
        errors = []
        project = self.store.load()
        default_target = project.defaults.target_languages[0] if kind == "glossary" else ""
        # Old CSV transfers sometimes supplied only the target. Preserve a unique
        # existing pair on replacement instead of broadening it to all sources.
        previous: dict[tuple, set[str]] = {}
        if kind == "glossary" and any(isinstance(r, dict) and not r.get("source_language") for r in rows):
            for old in self.glossary_entries():
                previous.setdefault(old.identity()[:-1], set()).add(old.source_language)
        for index, row in enumerate(rows, 1):
            try:
                if not isinstance(row, dict):
                    raise ValueError("expected a terminology record")
                if kind == "glossary":
                    if suffix in {".csv", ".tmx"}:
                        for field in ("cue_scope", "approved_aliases"):
                            if field in row:
                                if row[field] == "" and suffix == ".csv":
                                    row.pop(field)
                                else:
                                    row[field] = json.loads(row[field])
                    item = GlossaryEntry.from_mapping({
                        **row,
                        "source_term": row.get("source_term") or row.get("source_text"),
                        "target_term": row.get("target_term") or row.get("target_text"),
                    }, default_target=default_target)
                    if (row.get("any_target") == "1" and not item.cue_scope
                            and (not row.get("target_language") or suffix == ".tmx" and item.target_language == "und")):
                        item = replace(item, target_language="")
                    languages = previous.get(item.identity()[:-1])
                    if not row.get("source_language") and languages:
                        if len(languages) != 1:
                            raise ValueError("choose a source language for this ambiguous import")
                        item = replace(item, source_language=next(iter(languages)))
                    entry = item.as_dict()
                else:
                    entry = _import_memory_row(row, project.defaults, path)
                source = entry["source_term"] if kind == "glossary" else entry["source_text"]
                target = entry["target_term"] if kind == "glossary" else entry["target_text"]
                if not source or not target:
                    raise ValueError("source and target are required")
                normalized.append(entry)
            except (TypeError, ValueError, OverflowError) as exc:
                errors.append({"row": index, "error": str(exc)})
        ready = bool(normalized) and not errors
        return {
            "kind": kind, "format": suffix.lstrip("."), "path": str(path.resolve()),
            "rows": normalized, "errors": errors,
            "ready": ready, "project_name": project.name, "project_id": project.project_id,
            "source_language": project.defaults.source_language, "target_languages": project.defaults.target_languages,
            "language_pairs": list(dict.fromkeys((r["source_language"], r["target_language"]) for r in normalized))
            if kind == "memory" else [],
            "other_pairs": kind == "memory" and ready and self._has_other_pairs(normalized),
        }

    def apply_import(self, preview: Mapping[str, Any], conflict: str = "skip") -> dict[str, int]:
        if preview.get("errors"):
            raise ProjectError("fix import errors before applying")
        if conflict not in {"skip", "replace"}:
            raise ProjectError("import conflict policy must be skip or replace")
        kind = str(preview.get("kind") or "")
        added = replaced = skipped = 0
        if kind == "glossary":
            with self.store.edit_lock():
                existing_entries = self.glossary_entries()
                by_key = {item.identity(): item for item in existing_entries}
                if len(by_key) != len(existing_entries):
                    raise ProjectError("resolve duplicate glossary entries before importing")
                seen = set()
                for row in preview.get("rows", []):
                    entry = GlossaryEntry.from_mapping(row)
                    key = entry.identity()
                    old = by_key.get(key)
                    if old and conflict == "skip":
                        skipped += 1
                        continue
                    if key in seen:
                        raise ProjectError("ambiguous replacement in glossary import")
                    seen.add(key)
                    if old:
                        entry = replace(entry, id=old.id, created_at=old.created_at,
                                        approved_aliases=entry.approved_aliases or old.approved_aliases)
                        replaced += 1
                    else:
                        added += 1
                    by_key[key] = entry
                if added or replaced:
                    self.save_glossary(by_key.values())
        elif kind == "memory":
            return self._import_memory(preview.get("rows"), conflict)
        else:
            raise ProjectError("import kind must be glossary or memory")
        return {"added": added, "replaced": replaced, "skipped": skipped}

    def export(self, path: Path, kind: str) -> Path:
        suffix = path.suffix.casefold()
        rows = (
            [entry.as_dict() for entry in self.glossary_entries()]
            if kind == "glossary" else self.memory_entries()
        )
        if kind == "glossary":
            for row in rows:
                if not row["target_language"]:
                    row["any_target"] = "1"
        if kind == "glossary" and suffix in {".csv", ".tmx"}:
            for row in rows:
                for field in ("cue_scope", "approved_aliases"):
                    if field in row:
                        row[field] = json.dumps(row[field], ensure_ascii=False)
        if suffix == ".json":
            text = json.dumps({"schema_version": 1, "kind": kind, "entries": rows}, ensure_ascii=False, indent=2)
        elif suffix == ".csv":
            fields = sorted({key for row in rows for key in row}) if rows else (
                ["source_term", "target_term"] if kind == "glossary" else ["source_text", "target_text"]
            )
            output = io.StringIO()
            writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            text = output.getvalue()
        elif suffix == ".tmx":
            root = XMLBuilder.Element("tmx", version="1.4")
            XMLBuilder.SubElement(root, "header", {
                "creationtool": "Nyx AI Translator", "creationtoolversion": "0.10.0",
                "segtype": "sentence", "adminlang": "en", "srclang": "auto",
                "datatype": "PlainText",
            })
            default_target = "und" if kind == "glossary" else "ar"
            body = XMLBuilder.SubElement(root, "body")
            for row in rows:
                source_text = row.get("source_text") or row.get("source_term")
                target_text = row.get("target_text") or row.get("target_term")
                unit = XMLBuilder.SubElement(body, "tu")
                for property_type, property_value in (
                    ("x-nyx-status", row.get("status")),
                    ("x-nyx-category", row.get("category")),
                    ("x-nyx-confidence", row.get("confidence")),
                    ("x-nyx-notes", row.get("notes")),
                    *((f"x-nyx-{key}", row.get(key)) for key in _TMX_FIELDS),
                ):
                    if property_value not in {None, ""}:
                        XMLBuilder.SubElement(
                            unit, "prop", {"type": property_type}
                        ).text = str(property_value)
                for language, value in (
                    (row.get("source_language") or "auto", source_text),
                    (row.get("target_language") or default_target, target_text),
                ):
                    variant = XMLBuilder.SubElement(
                        unit, "tuv",
                        {"{http://www.w3.org/XML/1998/namespace}lang": str(language)},
                    )
                    XMLBuilder.SubElement(variant, "seg").text = str(value or "")
            text = XMLBuilder.tostring(root, encoding="unicode", xml_declaration=True)
        else:
            raise ProjectError("terminology export path must end in .csv, .json, or .tmx")
        path.parent.mkdir(parents=True, exist_ok=True)
        publication.publish(text.encode("utf-8-sig"), [path])
        return path.resolve()
