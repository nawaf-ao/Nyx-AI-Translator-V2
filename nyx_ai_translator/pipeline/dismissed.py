"""Phase 24 Gate 9: QA warnings the user dismissed stay dismissed when the same line is translated again.

Only SHA-256 keys are stored (language variant, source, rendered translation, warning). The old
unversioned JSON file remains untouched: it cannot identify which translation a user approved.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import closing
from collections.abc import Iterable
from pathlib import Path

FILE_NAME = "dismissed-warnings-v2.sqlite"
LIMIT = 50_000
# SQLite already serializes writers across processes. Avoid concurrent
# schema creation/rollback journal churn between worker threads on Windows.
_WRITE_LOCK = threading.Lock()


def dismissed_path() -> Path:
    from nyx_ai_translator import core
    return core.config_dir() / FILE_NAME


def warning_key(target_language: str, source_text: str, translated: str, note: str) -> str:
    from nyx_ai_translator.languages import normalize_language
    fields = ["nyx-dismissal/2", normalize_language(target_language).casefold(), source_text, translated, note.strip()]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode("utf-8")).hexdigest()


def issue_note(origin: str, code: str, message: str) -> str:
    """The note text shown in the review table and review CSV for a professional QA issue."""
    return f"{origin} {code}: {message}"


def note_parts(note: str) -> list[str]:
    """The pieces the review table shows: it splits a cue's warnings on "; " (some messages contain one)."""
    return [part for part in str(note or "").split("; ") if part.strip()]


def note_dismissed(keys: set[str], target_language: str, source_text: str, translated: str, note: str) -> bool:
    """True when every piece of ``note`` was dismissed for this line (Gate 10 retry02)."""
    parts = note_parts(note)
    return bool(parts) and all(warning_key(target_language, source_text, translated, part) in keys for part in parts)


def load_dismissed(path: Path | None = None) -> set[str]:
    target = path or dismissed_path()
    if not target.is_file():
        return set()
    try:
        with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return {k for (k,) in db.execute("SELECT hash FROM dismissal")}
    except (OSError, sqlite3.Error):
        return set()


def dismiss(keys: Iterable[str], path: Path | None = None) -> int:
    target = path or dismissed_path()
    new = [k for k in keys if isinstance(k, str) and len(k) == 64]
    if not new:
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE_LOCK, closing(sqlite3.connect(target, timeout=10)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS dismissal(hash TEXT NOT NULL UNIQUE)")
        db.executemany("INSERT OR IGNORE INTO dismissal VALUES(?)", ((k,) for k in new))
        added = db.total_changes
        db.execute("DELETE FROM dismissal WHERE rowid <= (SELECT rowid FROM dismissal ORDER BY rowid DESC LIMIT 1 OFFSET ?)", (LIMIT,))
        return added
