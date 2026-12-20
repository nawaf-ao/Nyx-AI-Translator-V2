"""SQLite translation memory and context-safe exact deduplication."""

from __future__ import annotations

import hashlib
import heapq
import re
import sqlite3
import unicodedata
from difflib import SequenceMatcher
from dataclasses import dataclass
from pathlib import Path

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.cue_evidence import SPEAKER, dedup_evidence, fingerprint_key
from nyx_ai_translator.pipeline.style_profile import presentation_kind


def normalize_memory_text(text: str) -> str:
    """Exact reuse identity; case folding belongs only in fuzzy search."""
    return " ".join(unicodedata.normalize("NFC", text).split())


def storage_key(text: str) -> str:
    # A namespace prevents old case-folded unique keys from intercepting a new
    # case-sensitive proposal. Legacy records remain readable and unmodified.
    return "exact-v2:" + normalize_memory_text(text)


def storage_keys(text: str) -> tuple[str, str, str]:
    """Engine key, legacy folded key and unprefixed project key, in lookup order."""
    return storage_key(text), " ".join(text.casefold().split()), normalize_memory_text(text)


def matching_memory(db: sqlite3.Connection, text: str, source: str, target: str, context: str) -> list[sqlite3.Row]:
    """Check all historical namespaces before inserting or replacing an alternative."""
    rows = db.execute(
        """SELECT id,source_text,target_text FROM translations WHERE source_language=? AND target_language=?
           AND source_normalized IN (?,?,?) AND context_hash=?""",
        (source, target, *storage_keys(text), context))
    exact = normalize_memory_text(text)
    return [row for row in rows if normalize_memory_text(row["source_text"]) == exact]


def context_fingerprint(units: list[TranslationUnit], index: int) -> str:
    text_key = fingerprint_key(units, index, normalize_memory_text)
    return hashlib.sha256(text_key.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class MemoryEntry:
    id: int
    source_text: str
    target_text: str
    source_language: str
    target_language: str
    context_hash: str
    status: str
    use_count: int


class TranslationMemory:
    def __init__(self, path: Path, *, read_only: bool = False, batch_writes: bool = False) -> None:
        self.read_only = read_only
        self.batch_writes = batch_writes
        if read_only:
            self.connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        if read_only:
            return
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS translations (
                id INTEGER PRIMARY KEY,
                source_language TEXT NOT NULL,
                target_language TEXT NOT NULL,
                source_normalized TEXT NOT NULL,
                source_text TEXT NOT NULL,
                target_text TEXT NOT NULL,
                context_hash TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL CHECK(status IN ('proposed','approved','rejected')),
                use_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(source_language,target_language,source_normalized,context_hash,target_text)
            );
            CREATE INDEX IF NOT EXISTS tm_lookup ON translations(source_language,target_language,source_normalized,context_hash,status);
        """)

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "TranslationMemory":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if self.batch_writes:
                self.connection.__exit__(exc_type, exc, tb)
        finally:
            self.close()

    def __del__(self) -> None:
        connection = getattr(self, "connection", None)
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass

    def lookup(self, source_text: str, source_language: str, target_language: str, context_hash: str,
               *, count_use: bool = True, fallback: str | None = None) -> MemoryEntry | None:
        rows = self.connection.execute(
            """SELECT * FROM translations WHERE source_language=? AND target_language=?
               AND source_normalized IN (?,?,?) AND context_hash IN (?,?) AND status='approved'
               ORDER BY context_hash=? DESC, updated_at DESC, id DESC""",
            (source_language, target_language, *storage_keys(source_text), context_hash, fallback, context_hash),
        )
        # A folded index alone cannot establish that US and us mean the same thing.
        exact = normalize_memory_text(source_text)
        row = next((r for r in rows if normalize_memory_text(r["source_text"]) == exact), None)
        if row is None:
            return None
        counted = count_use and not self.read_only
        if counted:
            self.connection.execute("UPDATE translations SET use_count=use_count+1 WHERE id=?", (row["id"],))
            if not self.batch_writes:
                self.connection.commit()
        return MemoryEntry(row["id"], row["source_text"], row["target_text"], row["source_language"], row["target_language"], row["context_hash"], row["status"], row["use_count"] + int(counted))

    def propose(self, source_text: str, target_text: str, source_language: str, target_language: str, context_hash: str) -> int | None:
        for existing in matching_memory(self.connection, source_text, source_language, target_language, context_hash):
            if existing["target_text"] == target_text:
                return int(existing["id"])
        cursor = self.connection.execute(
            "INSERT OR IGNORE INTO translations(source_language,target_language,source_normalized,source_text,target_text,context_hash,status) VALUES(?,?,?,?,?,?,'proposed')",
            (source_language, target_language, storage_key(source_text), source_text, target_text, context_hash),
        )
        if not self.batch_writes:
            self.connection.commit()
        if cursor.rowcount and cursor.lastrowid is not None:
            return cursor.lastrowid
        # A concurrent writer may have inserted the same row.
        for existing in matching_memory(self.connection, source_text, source_language, target_language, context_hash):
            if existing["target_text"] == target_text:
                return int(existing["id"])
        return None  # A legacy literal key occupies this slot. Preserve it and skip this proposal.

    def suggest(self, source_text: str, source_language: str, target_language: str,
                *, limit: int = 3) -> list[dict[str, object]]:
        """Bounded, read-only candidates; approval does not imply context equivalence."""
        if not source_language or not target_language or source_language == "auto":
            raise ValueError("choose explicit source and target languages for memory suggestions")
        if not 1 <= limit <= 10 or len(source_text) > 4000:
            raise ValueError("memory suggestion limit/text is out of range")
        query = normalize_memory_text(source_text)
        if not query:
            return []
        rows = self._suggestion_rows(query, source_language, target_language)
        suggestions: list[tuple[float, int, dict[str, object]]] = []
        for row in rows:
            candidate = normalize_memory_text(row["source_text"])
            matcher = SequenceMatcher(None, query, candidate, autojunk=False)
            if matcher.real_quick_ratio() < 0.65 or matcher.quick_ratio() < 0.65:
                continue
            score = matcher.ratio()
            if score < 0.65:
                continue
            warnings = ["Context and meaning must be checked; this is not exact automatic reuse."]
            if re.findall(r"\d+(?:[.,]\d+)*", query) != re.findall(r"\d+(?:[.,]\d+)*", candidate):
                warnings.append("Numbers differ.")
            negation = r"\b(?:not|no|never|without|cannot|can't|don't|won't|isn't)\b"
            if re.findall(negation, query.casefold()) != re.findall(negation, candidate.casefold()):
                warnings.append("English negation differs; other languages require manual checking.")
            if query != candidate and query.casefold() == candidate.casefold():
                warnings.append("Capitalization differs and can change meaning.")
            item = {"id": row["id"], "source_text": row["source_text"],
                "target_text": row["target_text"], "source_language": row["source_language"],
                "target_language": row["target_language"], "context_hash": row["context_hash"],
                "similarity": round(score, 4), "warnings": warnings, "automatic_reuse": False}
            rank = (score, int(row["id"]), item)
            if len(suggestions) < limit:
                heapq.heappush(suggestions, rank)
            elif rank[:2] > suggestions[0][:2]:
                heapq.heapreplace(suggestions, rank)
        return [item for _, _, item in sorted(suggestions, reverse=True)]

    def search_index_available(self) -> bool:
        return self.connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nyx_tm_search_v1'").fetchone() is not None

    def build_search_index(self) -> dict[str, object]:
        """Explicit opt-in, transactionally rebuildable; exact memory is untouched."""
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self.connection.execute("CREATE VIRTUAL TABLE IF NOT EXISTS nyx_tm_search_v1 USING fts5(source_text, content='translations', content_rowid='id', tokenize='trigram')")
            self.connection.execute("""CREATE TRIGGER IF NOT EXISTS nyx_tm_search_insert AFTER INSERT ON translations BEGIN
                INSERT INTO nyx_tm_search_v1(rowid,source_text) VALUES(new.id,new.source_text); END""")
            self.connection.execute("""CREATE TRIGGER IF NOT EXISTS nyx_tm_search_delete AFTER DELETE ON translations BEGIN
                INSERT INTO nyx_tm_search_v1(nyx_tm_search_v1,rowid,source_text) VALUES('delete',old.id,old.source_text); END""")
            self.connection.execute("""CREATE TRIGGER IF NOT EXISTS nyx_tm_search_update AFTER UPDATE OF source_text ON translations BEGIN
                INSERT INTO nyx_tm_search_v1(nyx_tm_search_v1,rowid,source_text) VALUES('delete',old.id,old.source_text);
                INSERT INTO nyx_tm_search_v1(rowid,source_text) VALUES(new.id,new.source_text); END""")
            self.connection.execute("INSERT INTO nyx_tm_search_v1(nyx_tm_search_v1) VALUES('rebuild')")
            self.connection.commit()
        except sqlite3.Error as exc:
            self.connection.rollback()
            raise ValueError("memory index could not be built (requires writable SQLite with FTS5 trigram); unindexed search remains available") from exc
        return {"indexed": True, "entries": self.connection.execute("SELECT COUNT(*) FROM translations").fetchone()[0]}

    def _suggestion_rows(self, query: str, source_language: str, target_language: str):
        params = (source_language, target_language)
        # Sample up to 24 trigrams over the whole query, including non-Latin text.
        grams = list(dict.fromkeys(query[i:i+3] for i in range(max(0, len(query)-2)) if not query[i:i+3].isspace()))
        if self.search_index_available() and grams:
            if len(grams) > 24:
                grams = [grams[i * (len(grams)-1) // 23] for i in range(24)]
            expression = " OR ".join('"' + gram.replace('"', '""') + '"' for gram in grams)
            return self.connection.execute(
                "SELECT t.* FROM nyx_tm_search_v1 JOIN translations t ON t.id=nyx_tm_search_v1.rowid "
                "WHERE nyx_tm_search_v1 MATCH ? AND t.source_language=? AND t.target_language=? "
                "AND t.status='approved' AND length(t.source_text)<=4000 AND length(t.target_text)<=4000 "
                "ORDER BY rank,t.id DESC LIMIT 1000", (expression, *params))
        # Legacy read-only DBs stream all eligible rows: no newest-5000 blind spot.
        return self.connection.execute(
            "SELECT * FROM translations WHERE source_language=? AND target_language=? AND status='approved' "
            "AND length(source_text)<=4000 AND length(target_text)<=4000", params)

    def set_status(self, entry_id: int, status: str) -> None:
        if status not in {"proposed", "approved", "rejected"}:
            raise ValueError("invalid translation-memory status")
        self.connection.execute("UPDATE translations SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (status, entry_id))
        self.connection.commit()

    def entries(self, status: str | None = None) -> list[MemoryEntry]:
        # Both possible fragments are constant; status remains a bound parameter.
        sql = "SELECT * FROM translations" + (" WHERE status=?" if status else "") + " ORDER BY id"  # nosec B608
        rows = self.connection.execute(sql, (status,) if status else ()).fetchall()
        return [MemoryEntry(row["id"], row["source_text"], row["target_text"], row["source_language"], row["target_language"], row["context_hash"], row["status"], row["use_count"]) for row in rows]

    def status_counts(self) -> dict[str, int]:
        counts = {"proposed": 0, "approved": 0, "rejected": 0}
        rows = self.connection.execute(
            "SELECT status, COUNT(*) AS total FROM translations GROUP BY status"
        ).fetchall()
        for row in rows:
            counts[str(row["status"])] = int(row["total"])
        return counts


def deduplicate_units(units: list[TranslationUnit], *, excluded: set[str] | None = None) -> tuple[list[TranslationUnit], dict[str, str]]:
    """Deduplicate only exact text with the same local semantic evidence."""
    representatives: list[TranslationUnit] = []
    aliases: dict[str, str] = {}
    seen: dict[tuple[int | str, ...], str] = {}
    stacked: dict[tuple[str | None, ...], str] = {}
    scene = 0
    previous_end: float | None = None
    for index, unit in enumerate(units):
        def seconds(value: str) -> float | None:
            match = re.match(r"(?:(\d+):)?(\d+):(\d+)[,.](\d+)", value)
            return None if not match else int(match.group(1) or 0) * 3600 + int(match.group(2)) * 60 + int(match.group(3)) + float("0." + match.group(4))
        start = seconds(unit.tags.get("__start__", ""))
        end = seconds(unit.tags.get("__end__", ""))
        if previous_end is not None and start is not None and start - previous_end >= 2.0:
            scene += 1
        if end is not None:
            previous_end = end
        if excluded and unit.id in excluded:
            continue
        previous_text = normalize_memory_text(units[index - 1].text) if index else ""
        next_text = (
            normalize_memory_text(units[index + 1].text)
            if index + 1 < len(units) else ""
        )
        key: tuple[int | str, ...] = (
            scene,
            normalize_memory_text(unit.text),
            *dedup_evidence(unit, normalize_memory_text),
            previous_text, units[index - 1].tags.get(SPEAKER.tag, "") if index else "",
            next_text, units[index + 1].tags.get(SPEAKER.tag, "") if index + 1 < len(units) else "",
        )
        # Shadow and fill may differ in style but must agree on semantic evidence.
        layer_key = None
        if unit.tags.get("__ass_prefix__") and start is not None and end is not None:
            layer_key = (normalize_memory_text(unit.text), unit.tags["__start__"], unit.tags["__end__"],
                         *dedup_evidence(unit, normalize_memory_text, stacked=True),
                         presentation_kind(unit))
            if layer_key in stacked:
                aliases[unit.id] = stacked[layer_key]
                continue
        if key in seen:
            aliases[unit.id] = seen[key]
        else:
            seen[key] = unit.id
            representatives.append(unit)
        if layer_key is not None:
            stacked[layer_key] = aliases.get(unit.id, unit.id)
    return representatives, aliases
