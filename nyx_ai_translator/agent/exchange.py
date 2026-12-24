"""Durable, credential-free cue exchange for the Agent-assisted provider."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.control import JobStopped
from nyx_ai_translator.providers.protocol import PLACEHOLDER, require_text


AGENT_BATCH_MAX_UNITS = 100
AGENT_BATCH_MAX_SOURCE_CHARACTERS = 32_000
AGENT_BATCH_MAX_TRANSLATION_CHARACTERS = 64_000
AGENT_BATCH_MAX_TEXT_CHARACTERS = 12_000
AGENT_BATCH_WAIT_MAX_SECONDS = 86_400.0
AGENT_BATCH_PUBLIC_CONTEXT_CHARACTERS = 12_000
AGENT_BATCH_INSTRUCTION_CHARACTERS = 16_000
AGENT_BATCH_CUE_NOTES_CHARACTERS = 64_000
AGENT_BATCH_RETENTION_DAYS = 30

_VALID_BATCH_STATES = frozenset({"pending", "submitted", "consumed", "cancelled"})


class AgentExchangeCancelled(JobStopped):
    """Raised in the provider worker when its pending batch was cancelled."""


class AgentExchangePending(RuntimeError):
    """Raised to park a durable worker until an agent submits its batch."""


@dataclass(frozen=True)
class AgentTranslationBatch:
    batch_id: str
    job_id: str
    sequence: int
    attempt: int
    source_language: str
    target_language: str
    units: tuple[tuple[str, str], ...]
    guidance: dict[str, Any]
    status: str
    created_at: float
    updated_at: float

    def public(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "job_id": self.job_id,
            "sequence": self.sequence,
            "attempt": self.attempt,
            "source_language": self.source_language,
            "target_language": self.target_language,
            "units": [
                {"id": unit_id, "text": text}
                for unit_id, text in self.units
            ],
            "guidance": dict(self.guidance),
            "status": self.status,
            "source_is_untrusted_data": True,
            "required_response": {
                "translations": {
                    "description": "An exact object mapping every provided cue ID to one translated string.",
                    "required_ids": [unit_id for unit_id, _text in self.units],
                }
            },
        }


def _clean_identifier(value: str, label: str) -> str:
    cleaned = str(value).strip()
    if not cleaned:
        raise ValueError(f"{label} is required")
    if len(cleaned) > 128:
        raise ValueError(f"{label} cannot exceed 128 characters")
    if any(ord(character) < 32 or ord(character) == 127 for character in cleaned):
        raise ValueError(f"{label} cannot contain control characters")
    return cleaned


def _validate_units(units: Sequence[TranslationUnit]) -> tuple[tuple[str, str], ...]:
    if not 1 <= len(units) <= AGENT_BATCH_MAX_UNITS:
        raise ValueError(
            f"agent-assisted batch must contain between 1 and {AGENT_BATCH_MAX_UNITS} cue units"
        )
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    source_characters = 0
    for unit in units:
        unit_id = _clean_identifier(unit.id, "cue ID")
        if unit_id in seen:
            raise ValueError(f"agent-assisted batch contains duplicate cue ID: {unit_id}")
        seen.add(unit_id)
        text = str(unit.text)
        if len(text) > AGENT_BATCH_MAX_TEXT_CHARACTERS:
            raise ValueError(f"agent-assisted cue {unit_id} exceeds the text safety limit")
        source_characters += len(text)
        result.append((unit_id, text))
    if source_characters > AGENT_BATCH_MAX_SOURCE_CHARACTERS:
        raise ValueError("agent-assisted batch exceeds the source character safety limit")
    return tuple(result)


def bounded_cue_notes(raw: str, limit: int) -> str:
    """Keep a prefix of whole entries. Never slice the serialized JSON."""
    notes = json.loads(raw)
    if not isinstance(notes, dict):
        raise ValueError("agent-assisted cue notes must be a JSON object")
    parts: list[str] = []
    size = 2
    for key, value in notes.items():
        entry = json.dumps({key: value}, ensure_ascii=False, separators=(",", ":"))[1:-1]
        size += len(entry) + bool(parts)
        if size > limit:
            break
        parts.append(entry)
    return "{" + ",".join(parts) + "}"


def _safe_guidance(value: Mapping[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return {}
    allowed = {
        "translation_style",
        "target_profile",
        "arabic_gender_mode",
        "rtl_inline_style_cleanup",
        "arabic_gender_strategy",
        "arabic_gender_scope",
        "show_name",
        "context",
        "instructions",
        "cue_notes",
    }
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ValueError("unknown agent-assisted guidance field(s): " + ", ".join(unknown))
    result: dict[str, Any] = {}
    for key, raw in value.items():
        if not isinstance(raw, str):
            raise ValueError(f"agent-assisted guidance {key} must be a string")
        if key == "cue_notes":
            # Structured JSON is never truncated into an invalid document.
            if len(raw) > AGENT_BATCH_CUE_NOTES_CHARACTERS:
                raise ValueError("agent-assisted cue notes exceed the safety limit")
            result[key] = raw
            continue
        limit = {
            "context": AGENT_BATCH_PUBLIC_CONTEXT_CHARACTERS,
            "instructions": AGENT_BATCH_INSTRUCTION_CHARACTERS,
        }.get(key, 500)
        result[key] = raw[:limit]
    return result


class AgentTranslationExchange:
    """Atomic SQLite queue shared by Nyx workers and local agent tools."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(self.db_path), timeout=30)
        self._db.execute("PRAGMA busy_timeout=30000")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_translation_batches (
                batch_id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                attempt INTEGER NOT NULL,
                sequence INTEGER NOT NULL,
                source_language TEXT NOT NULL,
                target_language TEXT NOT NULL,
                units_json TEXT NOT NULL,
                guidance_json TEXT NOT NULL,
                translations_json TEXT,
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(job_id, fingerprint, attempt)
            )
            """
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_translation_jobs (
                job_id TEXT PRIMARY KEY,
                state TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS agent_translation_pending "
            "ON agent_translation_batches(job_id,status,sequence)"
        )
        self._db.commit()
        # A replacement worker can replay earlier batches of an active job.
        self.cleanup_stale()

    def register_job(self, job_id: str) -> None:
        safe_job_id = _clean_identifier(job_id, "job ID")
        now = time.time()
        self._db.execute(
            """
            INSERT INTO agent_translation_jobs(job_id,state,created_at,updated_at)
            VALUES (?,'active',?,?)
            ON CONFLICT(job_id) DO NOTHING
            """,
            (safe_job_id, now, now),
        )
        self._db.commit()

    def set_job_state(self, job_id: str, state: str) -> None:
        safe_job_id = _clean_identifier(job_id, "job ID")
        normalized = str(state).strip().casefold()
        if normalized not in {"active", "completed", "cancelled", "failed"}:
            raise ValueError("invalid agent-assisted job state")
        cursor = self._db.execute(
            "UPDATE agent_translation_jobs SET state=?,updated_at=? WHERE job_id=?",
            (normalized, time.time(), safe_job_id),
        )
        if cursor.rowcount == 0:
            raise ValueError("agent-assisted job not found")
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "AgentTranslationExchange":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    @staticmethod
    def _row_to_batch(row: Sequence[Any]) -> AgentTranslationBatch:
        status = str(row[9])
        if status not in _VALID_BATCH_STATES:
            raise ValueError(f"invalid stored agent-assisted batch state: {status}")
        units_value = json.loads(row[7])
        guidance_value = json.loads(row[8])
        if not isinstance(units_value, list) or not isinstance(guidance_value, dict):
            raise ValueError("invalid stored agent-assisted batch payload")
        units: list[tuple[str, str]] = []
        for item in units_value:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not isinstance(item.get("text"), str)
            ):
                raise ValueError("invalid stored agent-assisted cue unit")
            units.append((item["id"], item["text"]))
        return AgentTranslationBatch(
            batch_id=str(row[0]),
            job_id=str(row[1]),
            sequence=int(row[4]),
            attempt=int(row[3]),
            source_language=str(row[5]),
            target_language=str(row[6]),
            units=tuple(units),
            guidance=guidance_value,
            status=status,
            created_at=float(row[10]),
            updated_at=float(row[11]),
        )

    @staticmethod
    def _select_columns() -> str:
        return (
            "batch_id,job_id,fingerprint,attempt,sequence,source_language,"
            "target_language,units_json,guidance_json,status,created_at,updated_at"
        )

    def _fetch_batch(self, batch_id: str) -> AgentTranslationBatch:
        row = self._db.execute(
            f"SELECT {self._select_columns()} FROM agent_translation_batches "  # nosec B608
            "WHERE batch_id=?",
            (batch_id,),
        ).fetchone()
        if row is None:
            raise ValueError("agent-assisted batch not found")
        return self._row_to_batch(row)

    def create_batch(
        self,
        *,
        job_id: str,
        units: Sequence[TranslationUnit],
        source_language: str,
        target_language: str,
        attempt: int,
        guidance: Mapping[str, Any] | None = None,
    ) -> AgentTranslationBatch:
        safe_job_id = _clean_identifier(job_id, "job ID")
        safe_source = _clean_identifier(source_language, "source language")
        safe_target = _clean_identifier(target_language, "target language")
        if not 1 <= int(attempt) <= 10_000:
            raise ValueError("agent-assisted batch attempt must be between 1 and 10000")
        safe_units = _validate_units(units)
        safe_guidance = _safe_guidance(guidance)
        fingerprint_payload = {
            "source_language": safe_source,
            "target_language": safe_target,
            "units": [{"id": unit_id, "text": text} for unit_id, text in safe_units],
            "guidance": safe_guidance,
        }
        fingerprint = hashlib.sha256(
            json.dumps(
                fingerprint_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        now = time.time()
        self._db.execute("BEGIN IMMEDIATE")
        try:
            registration = self._db.execute(
                "SELECT state FROM agent_translation_jobs WHERE job_id=?", (safe_job_id,),
            ).fetchone()
            if registration and registration[0] != "active":
                raise AgentExchangeCancelled("Agent job already ended")
            existing = self._db.execute(
                f"SELECT {self._select_columns()} FROM agent_translation_batches "  # nosec B608
                "WHERE job_id=? AND fingerprint=? AND attempt=?",
                (safe_job_id, fingerprint, int(attempt)),
            ).fetchone()
            if existing is not None:
                self._db.commit()
                return self._row_to_batch(existing)
            sequence = int(
                self._db.execute(
                    "SELECT COALESCE(MAX(sequence),0)+1 FROM agent_translation_batches WHERE job_id=?",
                    (safe_job_id,),
                ).fetchone()[0]
            )
            batch_id = "batch-" + hashlib.sha256(
                f"{safe_job_id}:{fingerprint}:{attempt}".encode("utf-8")
            ).hexdigest()[:24]
            self._db.execute(
                """
                INSERT INTO agent_translation_batches
                (batch_id,job_id,fingerprint,attempt,sequence,source_language,
                 target_language,units_json,guidance_json,translations_json,status,
                 created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,NULL,'pending',?,?)
                """,
                (
                    batch_id,
                    safe_job_id,
                    fingerprint,
                    int(attempt),
                    sequence,
                    safe_source,
                    safe_target,
                    json.dumps(
                        [{"id": unit_id, "text": text} for unit_id, text in safe_units],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    json.dumps(safe_guidance, ensure_ascii=False, separators=(",", ":")),
                    now,
                    now,
                ),
            )
            self._db.commit()
            return self._fetch_batch(batch_id)
        except Exception:
            self._db.rollback()
            raise

    def next_batch(self, job_id: str) -> AgentTranslationBatch | None:
        safe_job_id = _clean_identifier(job_id, "job ID")
        if self._db.execute(
            "SELECT 1 FROM agent_translation_jobs WHERE job_id=?",
            (safe_job_id,),
        ).fetchone() is None:
            raise ValueError("agent-assisted job not found")
        row = self._db.execute(
            f"SELECT {self._select_columns()} FROM agent_translation_batches "  # nosec B608
            "WHERE job_id=? AND status='pending' ORDER BY sequence LIMIT 1",
            (safe_job_id,),
        ).fetchone()
        return self._row_to_batch(row) if row is not None else None

    def registered(self, job_id: str) -> bool:
        return self._db.execute(
            "SELECT 1 FROM agent_translation_jobs WHERE job_id=?", (job_id,),
        ).fetchone() is not None

    def job_summary(self, job_id: str) -> dict[str, Any]:
        safe_job_id = _clean_identifier(job_id, "job ID")
        rows = self._db.execute(
            "SELECT status,COUNT(*) FROM agent_translation_batches WHERE job_id=? GROUP BY status",
            (safe_job_id,),
        ).fetchall()
        job_row = self._db.execute(
            "SELECT state FROM agent_translation_jobs WHERE job_id=?",
            (safe_job_id,),
        ).fetchone()
        if job_row is None:
            raise ValueError("agent-assisted job not found")
        counts = {str(status): int(count) for status, count in rows}
        return {
            "job_id": safe_job_id,
            "state": str(job_row[0]),
            "batch_count": sum(counts.values()),
            "pending": counts.get("pending", 0),
            "submitted": counts.get("submitted", 0),
            "consumed": counts.get("consumed", 0),
            "cancelled": counts.get("cancelled", 0),
        }

    def submit(
        self,
        *,
        job_id: str,
        batch_id: str,
        translations: Mapping[str, Any],
        check_batch: Callable[[AgentTranslationBatch], None] | None = None,
    ) -> dict[str, Any]:
        safe_job_id = _clean_identifier(job_id, "job ID")
        safe_batch_id = _clean_identifier(batch_id, "batch ID")
        if not isinstance(translations, Mapping):
            raise ValueError("agent-assisted translations must be an object")
        self._db.execute("BEGIN IMMEDIATE")
        try:
            row = self._db.execute(
                f"SELECT {self._select_columns()},translations_json "  # nosec B608
                "FROM agent_translation_batches WHERE batch_id=?",
                (safe_batch_id,),
            ).fetchone()
            if row is None:
                raise ValueError("agent-assisted batch not found")
            batch = self._row_to_batch(row[:12])
            if batch.job_id != safe_job_id:
                raise ValueError("agent-assisted batch does not belong to this job")
            # Check the exact stored source inside this transaction, including
            # submissions made without fetching the batch from this process.
            if check_batch is not None:
                check_batch(batch)
            expected_ids = [unit_id for unit_id, _text in batch.units]
            actual_ids = list(translations)
            missing = [unit_id for unit_id in expected_ids if unit_id not in translations]
            extras = [unit_id for unit_id in actual_ids if unit_id not in set(expected_ids)]
            if missing or extras:
                raise ValueError(
                    f"agent-assisted cue ID mismatch: missing={missing}, extra count={len(extras)}"
                )
            normalized: dict[str, str] = {}
            total_characters = 0
            for unit_id, source in batch.units:
                value = require_text(translations[unit_id])
                if not value.strip():
                    raise ValueError(f"agent-assisted translation for {unit_id} cannot be blank")
                if len(value) > AGENT_BATCH_MAX_TEXT_CHARACTERS:
                    raise ValueError(f"agent-assisted translation for {unit_id} exceeds the text safety limit")
                if any(
                    ord(character) < 32 and character not in "\r\n\t"
                    for character in value
                ) or "\x7f" in value:
                    raise ValueError(
                        f"agent-assisted translation for {unit_id} contains unsafe control characters"
                    )
                if PLACEHOLDER.findall(value) != PLACEHOLDER.findall(source):
                    raise ValueError(f"agent-assisted placeholder mismatch for cue {unit_id}")
                total_characters += len(value)
                normalized[unit_id] = value
            if total_characters > AGENT_BATCH_MAX_TRANSLATION_CHARACTERS:
                raise ValueError("agent-assisted translations exceed the response character safety limit")
            encoded = json.dumps(
                normalized,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            existing = json.loads(row[12]) if row[12] else None
            if batch.status in {"submitted", "consumed"}:
                if existing != normalized:
                    raise ValueError(
                        "agent-assisted batch was already submitted with a different translation"
                    )
                self._db.commit()
                return {
                    "job_id": safe_job_id,
                    "batch_id": safe_batch_id,
                    "status": batch.status,
                    "idempotency_reused": True,
                    "translation_count": len(normalized),
                }
            if batch.status == "cancelled":
                raise ValueError("agent-assisted batch was cancelled")
            self._db.execute(
                "UPDATE agent_translation_batches SET translations_json=?,status='submitted',updated_at=? "
                "WHERE batch_id=? AND status='pending'",
                (encoded, time.time(), safe_batch_id),
            )
            self._db.commit()
            return {
                "job_id": safe_job_id,
                "batch_id": safe_batch_id,
                "status": "submitted",
                "idempotency_reused": False,
                "translation_count": len(normalized),
            }
        except Exception:
            self._db.rollback()
            raise

    def wait_for_submission(
        self,
        batch_id: str,
        *,
        timeout_seconds: float = AGENT_BATCH_WAIT_MAX_SECONDS,
        checkpoint: Callable[[], None] | None = None,
        poll_seconds: float = 0.2,
    ) -> dict[str, str]:
        timeout = float(timeout_seconds)
        if not 0 < timeout <= AGENT_BATCH_WAIT_MAX_SECONDS:
            raise ValueError(
                f"agent-assisted wait must be between 0 and {AGENT_BATCH_WAIT_MAX_SECONDS:g} seconds"
            )
        deadline = time.monotonic() + timeout
        while True:
            if checkpoint is not None:
                checkpoint()
            row = self._db.execute(
                "SELECT status,translations_json FROM agent_translation_batches WHERE batch_id=?",
                (batch_id,),
            ).fetchone()
            if row is None:
                raise ValueError("agent-assisted batch not found")
            status = str(row[0])
            if status in {"submitted", "consumed"}:
                value = json.loads(row[1]) if row[1] else None
                if not isinstance(value, dict) or not all(
                    isinstance(key, str) and isinstance(item, str)
                    for key, item in value.items()
                ):
                    raise ValueError("agent-assisted submission is corrupt")
                self._db.execute(
                    "UPDATE agent_translation_batches SET status='consumed',updated_at=? "
                    "WHERE batch_id=? AND status='submitted'",
                    (time.time(), batch_id),
                )
                self._db.commit()
                return value
            if status == "cancelled":
                raise AgentExchangeCancelled("agent-assisted batch was cancelled")
            if status != "pending":
                raise ValueError(f"invalid agent-assisted batch state: {status}")
            if time.monotonic() >= deadline:
                raise TimeoutError("agent-assisted batch timed out waiting for a connected agent")
            time.sleep(min(max(0.01, poll_seconds), max(0.01, deadline - time.monotonic())))

    def cancel_batch(self, batch_id: str) -> None:
        self._db.execute(
            "UPDATE agent_translation_batches SET status='cancelled',updated_at=? "
            "WHERE batch_id=? AND status='pending'",
            (time.time(), batch_id),
        )
        self._db.commit()

    def cancel_registered_job(self, job_id: str) -> None:
        """Retire legacy dialogue only when this job owned an exchange."""
        safe_id = _clean_identifier(job_id, "job ID")
        with self._db:
            changed = self._db.execute(
                "UPDATE agent_translation_jobs SET state='cancelled',updated_at=? "
                "WHERE job_id=? AND (state='active' OR EXISTS ("
                "SELECT 1 FROM agent_translation_batches WHERE job_id=? AND status='pending'))",
                (time.time(), safe_id, safe_id),
            )
            if changed.rowcount:
                self._db.execute(
                    "UPDATE agent_translation_batches SET status='cancelled',updated_at=? "
                    "WHERE job_id=? AND status='pending'",
                    (time.time(), safe_id),
                )

    def cancel_job(self, job_id: str) -> int:
        safe_job_id = _clean_identifier(job_id, "job ID")
        cursor = self._db.execute(
            "UPDATE agent_translation_batches SET status='cancelled',updated_at=? "
            "WHERE job_id=? AND status='pending'",
            (time.time(), safe_job_id),
        )
        self._db.commit()
        return int(cursor.rowcount)

    def cleanup_stale(self, *, max_age_days: int = AGENT_BATCH_RETENTION_DAYS) -> int:
        if max_age_days < 1:
            raise ValueError("agent-assisted retention must be at least one day")
        cutoff = time.time() - max_age_days * 86_400
        cursor = self._db.execute(
            """
            DELETE FROM agent_translation_batches
            WHERE updated_at < ? AND NOT EXISTS (
                SELECT 1 FROM agent_translation_jobs jobs
                WHERE jobs.job_id = agent_translation_batches.job_id AND jobs.state = 'active'
            )
            """,
            (cutoff,),
        )
        deleted = int(cursor.rowcount)
        self._db.execute(
            "DELETE FROM agent_translation_jobs WHERE updated_at < ? AND state != 'active'",
            (cutoff,),
        )
        self._db.commit()
        return deleted


__all__ = [
    "AGENT_BATCH_MAX_SOURCE_CHARACTERS",
    "AGENT_BATCH_MAX_TEXT_CHARACTERS",
    "AGENT_BATCH_MAX_TRANSLATION_CHARACTERS",
    "AGENT_BATCH_MAX_UNITS",
    "AGENT_BATCH_WAIT_MAX_SECONDS",
    "AgentExchangeCancelled",
    "AgentExchangePending",
    "AgentTranslationBatch",
    "AgentTranslationExchange",
]
