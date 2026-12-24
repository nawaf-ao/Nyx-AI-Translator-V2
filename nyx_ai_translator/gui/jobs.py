"""In-process GUI jobs for the Phase 8 Quick Translate workflow.

Gate 6 replaces the in-memory catalogue with durable storage.  The translation
itself already runs outside the request thread, so closing or reloading the page
does not interrupt an active Gate 2 job.
"""

from __future__ import annotations

import copy
from contextlib import closing
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, MutableSequence, Sequence

from nyx_ai_translator import core
from nyx_ai_translator.storage import leases, publication, recovery
from nyx_ai_translator.agent.exchange import AgentExchangePending, AgentTranslationExchange
from nyx_ai_translator.agent.security import AgentPathPolicy, current_policy, validate_artifact_kind
from nyx_ai_translator.gui.contracts import GuiJobSpec, InvalidJobOption, JobState, TERMINAL_JOB_STATES, TEXT_SUBTITLE_EXTENSIONS, can_transition
from nyx_ai_translator.models import ProviderError, ProviderUsage, add_observation, failure_category
from nyx_ai_translator.security import collect_secret_values, redact_text
from nyx_ai_translator.providers.routing import authorized_route, normalize_provider_alias, resolve_provider, verify_route
from nyx_ai_translator.providers.capabilities import provider_capabilities
from nyx_ai_translator.pipeline import checkpoint, control, execution
from nyx_ai_translator.pipeline.profiles import resolve_target_profile
from nyx_ai_translator.pipeline.work_progress import WorkProgress
from nyx_ai_translator.projects import ProjectError, ProjectStore
from nyx_ai_translator.reports.editing import publish_estimate_report
from nyx_ai_translator.gui.providers import ROUTES_BY_VALUE
from nyx_ai_translator.diagnostics import (
    activate_diagnostic_context,
    new_run_id,
    record_event,
    record_exception,
)


IMAGE_SUBTITLE_EXTENSIONS = frozenset({".sup"})
GUI_DB_SCHEMA_VERSION = 5
DEFAULT_HISTORY_PAGE_SIZE = 25
MAX_HISTORY_PAGE_SIZE = 100
DEFAULT_MAX_TERMINAL_JOBS = 2000
_RECOVERY_ID = re.compile(r"[a-f0-9]{32}")
_INCOMPLETE_REVIEW = "Subtitle saved — review incomplete. "
_UNVERIFIED_RUN = "Cannot verify the original folder run. Check prior outputs and submit a new job."
_RETRY_OTHER_FILES = (
    "Nothing in the last selection needs retrying. Open Details → Per-file results, "
    "choose the remaining files and use Retry selected failures."
)


def _publication_failure(exc: Exception, target: str, trace: dict[str, Any]) -> dict[str, Any] | None:
    """Only a structured publication exception can identify completed work."""
    passed = getattr(exc, "validation_passed", None)
    if isinstance(exc, publication.ValidationFailure):
        passed = False
    elif (not isinstance(exc, OSError) or type(passed) is not bool
          or getattr(exc, "source_verified", None) is not False):
        return None
    operation = getattr(exc, "recovery_operation", None)
    if not passed or not isinstance(operation, str) or not _RECOVERY_ID.fullmatch(operation):
        operation = None
    details: dict[str, Any] = {
        "reason": "publication-failed" if passed else "validation-failed",
        "target": target, "validation_passed": passed, "source_verified": False,
        "recovery_operation": operation,
    }
    receipt = trace.get("publication_failure")
    count = receipt.get("completed_cues") if isinstance(receipt, dict) else None
    if passed and type(count) is int and count >= 0:
        details["completed_cues"] = count
    return details


@dataclass(frozen=True)
class HistoricalJob:
    """Display only. Never construct a runnable spec from invalid options."""

    id: str
    state: JobState
    created_at: float
    updated_at: float
    warning: str
    input_path: str = field(repr=False)
    output_path: Path | None = field(repr=False)
    report_path: Path | None = field(repr=False)
    artifacts: dict[str, Path] = field(repr=False)
    runnable: bool = field(default=False, init=False)

    def public(self) -> dict[str, Any]:
        # Paths are private until the artifact endpoint checks access.
        return {
            "id": self.id, "state": self.state.value, "runnable": False,
            "created_at": self.created_at, "updated_at": self.updated_at,
            "validation_warning": self.warning,
            "message": "Invalid saved options. Submit a new job with valid settings.",
        }


def _historical_path(value: Any) -> Path | None:
    if not isinstance(value, str) or not 0 < len(value) <= 4096 or "\x00" in value:
        return None
    path = Path(value)
    return path if path.is_absolute() else None


def _verified_receipt(policy: AgentPathPolicy, kind: str, entry: dict[str, Any] | None,
                      path: Path | None = None) -> Path | None:
    if not entry:
        return None
    try:
        actual = Path(entry["path"])
        if path and path.absolute() != actual:
            return None
        with policy.active():
            if not checkpoint.verified_file(actual, entry["sha256"]):
                return None
        if kind in {"report", "batch-report", "batch-results"}:
            payload = json.loads(actual.read_bytes())
            if kind == "batch-report":
                if payload["run"]["id"] != entry["run"]:
                    return None
            elif payload["job_id"] != entry["job"] or (
                    kind == "batch-results" and payload["run_id"] != entry["run"]):
                return None
        return actual
    except (KeyError, ValueError, TypeError, OSError, RuntimeError, RecursionError):
        return None


@dataclass
class JobRecord:
    id: str
    spec: GuiJobSpec
    state: JobState = JobState.CREATED
    message: str = "Created"
    progress_current: int | None = None
    progress_total: int | None = None
    output_path: Path | None = None
    report_path: Path | None = None
    error: str = ""
    support_id: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    artifacts: dict[str, Path] = field(default_factory=dict)
    batch_results: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    archived: bool = False
    draft_preview: dict[str, Any] = field(default_factory=dict)
    _route: dict[str, Any] | None = field(default=None, repr=False, compare=False)
    _agent_policy: AgentPathPolicy = field(default_factory=AgentPathPolicy, repr=False, compare=False)
    _stored_spec: str | None = field(default=None, repr=False, compare=False)
    _stored_state: str | None = field(default=None, repr=False, compare=False)
    _owner: str | None = field(default=None, repr=False, compare=False)
    _executing: bool = field(default=False, repr=False, compare=False)
    _resume: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def cue_progress(self, active: WorkProgress | None = None) -> None:
        """Combine the current plan with already verified, saved targets only."""
        finished = self._resume.get("targets", {})
        counts = [entry.get("work") for entry in finished.values()]
        if active:
            counts.append(asdict(active))
        # A legacy receipt proves the saved output, not how many cues were accepted.
        if not counts or any(
            not isinstance(row, dict)
            or any(type(row.get(key)) is not int or not 0 <= row[key] <= row["planned"]
                   for key in ("planned", "accepted", "kept"))
            for row in counts
        ):
            self.progress_current = self.progress_total = None
            self._resume.pop("cue_progress", None)
            return
        # Targets share one input and track. Refuse a percentage on inconsistent plans.
        plans = {row["planned"] for row in counts}
        self.progress_total = len(self.spec.target_languages) * counts[0]["planned"] if len(plans) == 1 else None
        self.progress_current = sum(row["accepted"] for row in counts)
        self._resume["cue_progress"] = {
            "kept": sum(row["kept"] for row in counts),
            "stage": active.stage if active else "translating",
        }

    def remember(self, kind: str, path: Path, digest: str, *, run: str | None = None) -> None:
        self._resume.setdefault("files", {})[kind] = {
            "path": str(path.absolute()), "sha256": digest, "job": self.id, "run": run,
        }
        if kind != "report":
            self.artifacts[kind] = path
        if kind in {"report", "estimate", "batch-report"} or (kind == "batch-results" and not self.report_path):
            self.report_path = path

    def recorded_file(self, kind: str, path: Path | None = None) -> Path | None:
        entry = self._resume.get("files", {}).get(kind)
        return _verified_receipt(self._agent_policy, kind, entry, path)

    def valid_artifact(self, kind: str, path: Path) -> bool:
        files = self._resume.get("files", {})
        if kind == "report" and files:
            return any(self.recorded_file(k, path) for k in ("report", "estimate", "batch-report", "batch-results"))
        if kind in files:
            return self.recorded_file(kind, path) is not None
        if (kind == "output" or kind.startswith("target-")) and self._resume.get("targets"):
            with self._agent_policy.active():
                return any(entry.get("output") == str(path.absolute())
                           and checkpoint.verified_file(path, entry.get("sha256"))
                           for entry in self._resume["targets"].values())
        return path.is_file()  # Historical paths remain inspectable without authorizing reuse.

    def before_translation(self) -> bool:
        # A truncated legacy history cannot establish that no request was sent.
        return bool(self.events and self.events[0].get("sequence") == 1
                    and self.events[0].get("state") in {"created", "queued", "scanning"}
                    and not (self.batch_results or self.output_path or self.usage.get("request_count"))
                    and all(event.get("state") in {
                        "created", "queued", "scanning", "paused", "stopping", "stopped", "cancelled", "failed",
                    } for event in self.events))

    def retry_warning(self) -> str:
        if self.spec.estimate_only or self.before_translation():
            return ""
        routes = [self.dispatch_provider, *self.spec.fallback_providers]
        if self.spec.review_provider:
            routes.append(self.spec.review_provider)
        if self.spec.full_review or self.spec.quality == "best":
            routes.append("openrouter")
        if all(normalize_provider_alias(route) != "auto" and provider_capabilities(route).category in {
            "free-online", "local-llm", "local-mt", "connected-agent",
        } for route in routes):
            return ""
        if not self.spec.resume:
            return "Check provider usage before retrying. Checkpoints were disabled. All unsaved work may be billed again."
        return "Check provider usage before retrying. Requests without saved results may be billed again."

    @property
    def dispatch_provider(self) -> str:
        if normalize_provider_alias(self.spec.provider) == "auto" and self._route:
            return str(self._route["provider"])
        return self.spec.provider

    def _saved_all(self) -> bool:
        """Use publication receipts, never a message or a finished loop."""
        if (self.state not in {JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS}
                or self.error or self._resume.get("publication_failure") or not self.output_path):
            return False
        targets = self._resume.get("targets") or {}
        return bool(targets) and set(targets) == set(self.spec.target_languages) and all(
            row.get("output") and re.fullmatch("[0-9a-f]{64}", str(row.get("sha256")))
            for row in targets.values()
        )

    def _file_counts(self) -> dict[str, int | None]:
        if self.spec.input_mode != "folder" or self.spec.estimate_only:
            return {}
        done = self.state in {JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS, JobState.FAILED}
        if self.batch_results:
            saved = sum(1 for row in self.batch_results if row.get("output_path")
                        and row.get("status") in {"completed", "completed-with-warnings"})
            skipped = sum(row.get("status") in {"skipped-existing", "not-queued"} for row in self.batch_results)
            total = len(self.batch_results) if done else None
        else:
            saved, skipped, total = self._resume.get("folder_counts", (None, None, None))
        return {"progress_files_saved": saved, "progress_files_skipped": skipped, "progress_files_total": total}

    def public(self) -> dict[str, Any]:
        failure = self._resume.get("publication_failure") if self.state == JobState.FAILED else None
        cues = self._resume.get("cue_progress")
        if (not isinstance(cues, dict) or cues.get("stage") not in ("translating", "qa", "saving")
                or type(cues.get("kept")) is not int or cues["kept"] < 0
                or self.spec.estimate_only or self.spec.input_mode == "folder"):
            cues = {}
        return {
            "id": self.id,
            **({"domain_pack_warning": core.LEGACY_PACK_NOTICE} if self.spec.domain_pack == "fantasy-rpg" else {}),
            **({"publication_failure": dict(failure)} if isinstance(failure, dict) else {}),
            "route_signature": (self._route or {}).get("signature"),
            "target_hashes": {lang: {"source": entry.get("source"), "output": entry.get("sha256")}
                              for lang, entry in self._resume.get("targets", {}).items()},
            "report_sha256": self._resume.get("files", {}).get("report", {}).get("sha256"),
            "includes_previous_usage": bool(self._resume.get("includes_previous_usage")),
            "retry_warning": self.retry_warning() if self.state in {
                JobState.STOPPED, JobState.FAILED, JobState.NEEDS_OCR,
            } or any(row.get("status") in {"failed", "needs-ocr"} for row in self.batch_results) else "",
            "summary": {
                "input_path": self.spec.input_path,
                "input_mode": self.spec.input_mode,
                "provider": self.spec.provider,
                "resolved_provider": normalize_provider_alias(self.dispatch_provider),
                "model": self.spec.model,
                "target_languages": list(self.spec.target_languages),
                "resume": self.spec.resume,
                "estimate_only": self.spec.estimate_only,
                "project_path": self.spec.project_path,
            },
            "state": self.state.value,
            "message": self.message,
            "progress_current": self.progress_current,
            "progress_total": self.progress_total,
            "progress_unit": "cues" if cues else None,
            "progress_stage": cues.get("stage"),
            "progress_kept": cues.get("kept"),
            "progress_saved": bool(cues) and self._saved_all(),
            **self._file_counts(),
            "output_path": str(self.output_path) if self.output_path else None,
            "report_path": str(self.report_path) if self.report_path else None,
            "error": self.error,
            "support_id": self.support_id,
            "usage": dict(self.usage),
            "artifacts": {name: str(path) for name, path in self.artifacts.items()},
            "batch_results": list(self.batch_results),
            "events": list(self.events),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "archived": self.archived,
            "draft_preview": dict(self.draft_preview),
        }


def _effective_context_memory(provider: str, requested: str) -> str:
    """Server-side twin of the browser rule in nyx.js updateProviderApplicability.

    Free and machine-translation routes have no prompt to carry context (and
    context caps parallel requests), so they use none; DeepL accepts only
    none/nearby. Agent CLI and MCP jobs use the same rule as the Web GUI.
    """
    from nyx_ai_translator.providers.capabilities import provider_capabilities
    from nyx_ai_translator.providers.routing import normalize_provider_alias

    canonical = normalize_provider_alias(provider)
    if canonical == "auto":
        return requested
    if canonical == "deepl":
        return requested if requested in {"none", "nearby"} else "none"
    try:
        prompt_capable = provider_capabilities(canonical).supports_prompt_context
    except ValueError:
        return requested
    return requested if prompt_capable else "none"


def _manifest_results(manifest: Path, run_id: str, folder: Path) -> list[dict[str, Any]]:
    """An edited or missing output remains finished but is not a verified download."""
    with closing(sqlite3.connect(manifest.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        run = db.execute("SELECT options_json FROM runs WHERE id=?", (run_id,)).fetchone()
        options = _history_spec(run[0]) if run else None
        if options is None or ("folder" in options and options["folder"] != str(folder)):
            return []
        rows = db.execute(
            "SELECT j.*, (SELECT a.sha256 FROM artifacts a WHERE a.job_id=j.id AND a.path=j.output_path "
            "AND a.kind=CASE WHEN j.status='failed' THEN 'failed-output' ELSE 'translated-output' END "
            "ORDER BY a.id DESC LIMIT 1) AS digest FROM jobs j WHERE run_id=? ORDER BY input_path",
            (run_id,),
        ).fetchall()
        # The manifest keeps successful warnings in the latest attempt trace, not error_message.
        review_messages: dict[int, str] = {}
        for job_id, raw in db.execute(
            "SELECT e.job_id,e.details_json FROM events e JOIN jobs j ON j.id=e.job_id "
            "WHERE j.run_id=? AND j.status='completed-with-warnings' AND e.event='pipeline-trace' ORDER BY e.id",
            (run_id,),
        ):
            review = (_history_spec(raw) or {}).get("review_incomplete")
            message = review.get("message") if isinstance(review, dict) else None
            review_messages[job_id] = message if isinstance(message, str) and message.startswith(_INCOMPLETE_REVIEW) else ""
    results = []
    for row in rows:
        # Legacy runs without folder identity can show progress, never grant file access.
        if "folder" not in options and not Path(row["input_path"]).is_relative_to(folder):
            return []
        output = row["output_path"] if "folder" in options else None
        detail = row["error_message"] or ""
        if output and row["status"] in {"completed", "completed-with-warnings", "failed"}:
            if not checkpoint.verified_file(Path(output), row["digest"]):
                output = None
                detail = "Saved file changed or unavailable. Check the original run."
            elif not detail and row["status"] != "failed":
                detail = review_messages.get(row["id"]) or "Saved translated subtitle next to source: " + Path(output).name
        results.append({"input_path": row["input_path"], "status": row["status"],
                        "output_path": output, "detail": detail})
    return results


def _history_spec(raw: str) -> dict[str, Any] | None:
    """Fallback for SQLite builds without the optional JSON functions."""
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def _history_text(raw: str, path: str) -> str | None:
    value = (_history_spec(raw) or {}).get(path.removeprefix("$."))
    return value if isinstance(value, str) else None


def _history_fold(value: Any) -> str:
    """Match canonical equivalents without discarding accents or expanding SQL wildcards."""
    if not isinstance(value, str):
        return ""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", value).casefold())


def _ensure_history_functions(db: sqlite3.Connection) -> None:
    try:
        db.execute("SELECT json_valid('{}'), json_extract('{}', '$.provider')")
    except sqlite3.OperationalError as exc:
        if "no such function" not in str(exc):
            raise
        # This private connection only uses these functions for history filters.
        db.create_function("json_valid", 1, lambda raw: _history_spec(raw) is not None)
        db.create_function("json_extract", 2, _history_text)
    db.create_function("nyx_history_fold", 1, _history_fold, deterministic=True)


class StaleJob(ValueError):
    """The stored state, execution owner or validated options changed."""


class GuiJobService:
    """Thread-safe, secret-free view over background translation work."""

    def __init__(
        self,
        config_loader: Callable[[], dict[str, Any]],
        translator: Callable[..., Path] = core.translate_input_file,
        *,
        max_workers: int = 2,
        db_path: Path | None = None,
        agent_exchange_db_path: Path | None = None,
        folder_translator: Callable[..., list[Any]] = core.translate_folder,
        recover_interrupted: bool = True,
        park_agent_wait: bool = False,
    ) -> None:
        self._config_loader = config_loader
        self._translator = translator
        self._folder_translator = folder_translator
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="nyx-gui")
        self._lock = threading.RLock()
        self._jobs: dict[str, JobRecord] = {}
        self._invalidated_jobs: set[str] = set()
        self._last_persisted: dict[str, float] = {}
        self._stop_requested: set[str] = set()
        self._control = threading.Condition(self._lock)
        self._agent_exchange_db_path = (
            agent_exchange_db_path
            or (core.config_dir() / "agent-assisted.sqlite3")
        ).expanduser().resolve()
        self._park_agent_wait = bool(park_agent_wait)
        self.recovery_warnings: list[str] = []
        self._closed = False
        # A simultaneous first open on DrivePool can fail at schema commit.
        # Reopen once for an I/O error, before loading, claiming or running any job.
        for attempt in range(2):
            self._db = sqlite3.connect(str(db_path) if db_path else ":memory:", check_same_thread=False)
            try:
                self._ensure_schema()
                break
            except sqlite3.Error as exc:
                self._db.close()
                if attempt or (getattr(exc, "sqlite_errorcode", 0) & 0xff) != sqlite3.SQLITE_IOERR:
                    raise
                self.recovery_warnings.append("Job database I/O error during startup. Retrying once.")
                time.sleep(0.05)
        self.cleanup_stale_jobs()
        self.enforce_history_limit()
        if not current_policy().enabled:
            self._load_durable_jobs(recover_interrupted=recover_interrupted)

    def _ensure_schema(self) -> None:
        _ensure_history_functions(self._db)
        self._db.execute("BEGIN EXCLUSIVE")
        self._db.execute("CREATE TABLE IF NOT EXISTS gui_schema (version INTEGER NOT NULL)")
        if self._db.execute("SELECT COUNT(*) FROM gui_schema").fetchone()[0] == 0:
            self._db.execute("INSERT INTO gui_schema(version) VALUES (1)")
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS gui_jobs (
                id TEXT PRIMARY KEY, spec_json TEXT NOT NULL, state TEXT NOT NULL,
                message TEXT NOT NULL, progress_current INTEGER, progress_total INTEGER,
                output_path TEXT, report_path TEXT, error TEXT NOT NULL,
                usage_json TEXT NOT NULL, artifacts_json TEXT NOT NULL, events_json TEXT NOT NULL,
                batch_results_json TEXT NOT NULL DEFAULT '[]',
                created_at REAL NOT NULL, updated_at REAL NOT NULL,
                support_id TEXT NOT NULL DEFAULT ''
                ,archived INTEGER NOT NULL DEFAULT 0
            )
        """)
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(gui_jobs)").fetchall()}
        if "execution_owner" not in columns:
            self._db.execute("ALTER TABLE gui_jobs ADD COLUMN execution_owner TEXT")
        if "batch_run_id" not in columns:
            self._db.execute("ALTER TABLE gui_jobs ADD COLUMN batch_run_id TEXT")
        if "event_path" not in columns:
            self._db.execute("ALTER TABLE gui_jobs ADD COLUMN event_path TEXT")
        if "batch_results_json" not in columns:
            self._db.execute("ALTER TABLE gui_jobs ADD COLUMN batch_results_json TEXT NOT NULL DEFAULT '[]'")
        if "support_id" not in columns:
            self._db.execute("ALTER TABLE gui_jobs ADD COLUMN support_id TEXT NOT NULL DEFAULT ''")
        if "archived" not in columns:
            self._db.execute(
                "ALTER TABLE gui_jobs ADD COLUMN archived INTEGER NOT NULL DEFAULT 0"
            )
        self._db.execute("UPDATE gui_schema SET version=? WHERE version<>?", (GUI_DB_SCHEMA_VERSION,) * 2)
        self._db.commit()

    @property
    def schema_version(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT version FROM gui_schema LIMIT 1").fetchone()[0])

    def cleanup_stale_jobs(self, *, max_age_days: int = 90) -> int:
        """Age out terminal and invalid history, preserving active and recoverable work."""
        if max_age_days < 1:
            raise ValueError("stale job age must be at least one day")
        return self._prune_history(cutoff=time.time() - max_age_days * 86400)

    def enforce_history_limit(self, *, max_terminal_jobs: int = DEFAULT_MAX_TERMINAL_JOBS) -> int:
        if max_terminal_jobs < 100:
            raise ValueError("terminal job retention must be at least 100 records")
        return self._prune_history(limit=max_terminal_jobs)

    def _prune_history(self, *, cutoff: float | None = None, limit: int = 0) -> int:
        """Share the terminal budget with abandoned invalid requests. Never remove files."""
        db = self._db
        with self._lock, db:
            if limit and db.execute("SELECT count(*) FROM gui_jobs").fetchone()[0] <= limit:
                return 0
            db.execute("BEGIN IMMEDIATE")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            expired = []
            for key, state, raw, owner in db.execute(
                "SELECT id,state,spec_json,execution_owner FROM gui_jobs WHERE (? IS NULL OR updated_at < ?) "
                "ORDER BY updated_at DESC,id DESC", (cutoff, cutoff),
            ):
                if state not in TERMINAL_JOB_STATES:
                    try:
                        JobState(state)
                        self._decode_spec(raw)
                    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
                        pass
                    else:
                        continue
                if limit:
                    limit -= 1
                    continue
                if owner and execution.alive(owner) is not False:
                    continue
                if not owner and "agent_workers" in tables:
                    worker = db.execute("SELECT pid FROM agent_workers WHERE job_id=?", (key,)).fetchone()
                    if worker and worker[0] and (type(worker[0]) is not int or execution.probe(worker[0])[0] is not False):
                        continue
                if state == JobState.WAITING_AGENT and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", str(key)):
                    if current_policy().enabled:
                        continue  # Restricted inspection must not open an unrelated exchange.
                    self._cancel_legacy_exchange(key)
                expired.append((key,))
            if "agent_workers" in tables:
                db.executemany("DELETE FROM agent_workers WHERE job_id=?", expired)
            if "agent_idempotency" in tables:
                db.executemany("DELETE FROM agent_idempotency WHERE job_id=?", expired)
            db.executemany("DELETE FROM gui_jobs WHERE id=?", expired)
            for (key,) in expired:
                self._jobs.pop(key, None)
            return len(expired)

    @staticmethod
    def _decode_spec(raw: str | dict[str, Any]) -> tuple[GuiJobSpec, bool, AgentPathPolicy, dict[str, Any] | None]:
        spec_payload = raw.copy() if isinstance(raw, dict) else json.loads(raw)
        if not isinstance(spec_payload, dict):
            raise ValueError("invalid stored job")
        version = spec_payload.get("schema_version", 1)
        migrated_spec = version == "1" or (type(version) is int and version == 1)
        if migrated_spec:
            spec_payload["schema_version"] = 2
            spec_payload.setdefault("selected_inputs", [])
        # Stored jobs predating this field ran with the old Keep policy.
        spec_payload.setdefault("rtl_inline_style_cleanup", "off")
        policy = AgentPathPolicy.from_stored(spec_payload)
        spec_payload.pop("_agent_roots", None)
        route = spec_payload.pop("_route", None)
        return GuiJobSpec.from_mapping(spec_payload), migrated_spec, policy, route

    @staticmethod
    def stored_owner(database: Path, job_id: str) -> tuple[dict[str, Any], str | None] | None:
        """Inspect just the owning request, before recovery, migrations or exchange access."""
        if not database.is_file():
            return None
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            columns = {column[1] for column in db.execute("PRAGMA table_info(gui_jobs)")}
            if not columns:
                return None
            query = ("SELECT spec_json,batch_run_id FROM gui_jobs WHERE id=?" if "batch_run_id" in columns
                     else "SELECT spec_json,NULL FROM gui_jobs WHERE id=?")
            row = db.execute(query, (job_id,)).fetchone()
            if row is None:
                return None
            payload, run_id = _history_spec(row[0]) or {}, row[1]
            if not run_id and payload.get("input_mode") == "folder" and "events_json" in columns:
                events = db.execute("SELECT events_json FROM gui_jobs WHERE id=?", (job_id,)).fetchone()
                run_id = GuiJobService._legacy_run_id(json.loads(events[0])) if events else None
            return payload, run_id

    @staticmethod
    def _record_from_row(row: Sequence[Any]) -> tuple[JobRecord, bool]:
        spec, migrated_spec, policy, route = GuiJobService._decode_spec(row[1])
        usage = json.loads(row[9])
        resume = usage.pop("_resume", {}) if isinstance(usage, dict) else {}
        if not isinstance(usage, dict) or not isinstance(resume, dict):
            raise ValueError("Invalid stored usage")
        receipt = resume.get("publication_failure")
        if receipt is not None:
            if (not isinstance(receipt, dict) or receipt.get("target") not in spec.target_languages
                    or type(receipt.get("validation_passed")) is not bool or receipt.get("source_verified") is not False
                    or receipt.get("reason") != ("publication-failed" if receipt["validation_passed"] else "validation-failed")
                    or type(receipt.get("completed_cues", 0)) is not int
                    or receipt.keys() - {"target", "reason", "validation_passed", "recovery_operation",
                                         "source_verified", "completed_cues"}):
                raise ValueError("Invalid publication receipt")
            operation = receipt.get("recovery_operation")
            if operation is not None and (not isinstance(operation, str) or not _RECOVERY_ID.fullmatch(operation)):
                raise ValueError("Invalid recovery operation")
        for name in ("files", "targets"):
            entries = resume.get(name, {})
            if not isinstance(entries, dict) or not all(isinstance(e, dict) for e in entries.values()):
                raise ValueError("Invalid stored evidence")
        return (
            JobRecord(
                id=row[0], spec=spec, _stored_spec=row[1], _agent_policy=policy, _route=route,
                state=JobState(row[2]), message=row[3], progress_current=row[4],
                progress_total=row[5], output_path=Path(row[6]) if row[6] else None,
                report_path=Path(row[7]) if row[7] else None, error=row[8],
                usage=usage, _resume=resume,
                artifacts={key: Path(value) for key, value in json.loads(row[10]).items()},
                events=json.loads(row[11]), created_at=row[12], updated_at=row[13],
                batch_results=json.loads(row[14] or "[]"),
                support_id=str(row[15] or "") if len(row) > 15 else "",
                archived=bool(row[16]) if len(row) > 16 else False,
                _stored_state=row[2], _owner=row[17] if len(row) > 17 else None,
            ),
            migrated_spec,
        )

    def _decode_history(self, row: Sequence[Any]) -> tuple[JobRecord | HistoricalJob | None, bool]:
        try:
            return self._record_from_row(row)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
            self._jobs.pop(row[0], None)
            warning = str(exc) if isinstance(exc, InvalidJobOption) else "Invalid stored job options"
            category = type(exc).__name__
        safe_id = str(row[0])
        try:
            if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", safe_id):
                safe_id = "unknown"
                raise ValueError
            payload = json.loads(row[1])
            if not isinstance(payload, dict) or not all(math.isfinite(row[i]) for i in (12, 13)):
                raise ValueError
            state = JobState(row[2])
            source = payload.get("input_path")
            artifacts: dict[str, Path] = {}
            try:
                stored = json.loads(row[10])
            except (ValueError, TypeError, RecursionError):
                stored = {}
            if isinstance(stored, dict):
                for name, raw in stored.items():
                    if len(artifacts) >= 98:
                        break
                    path = _historical_path(raw)
                    if path and name not in {"output", "report"}:
                        try:
                            artifacts[validate_artifact_kind(name)] = path
                        except ValueError:
                            continue
            # A damaged display row can still have an independent report receipt.
            # Rebuild the link only in this read-only view, never a runnable spec.
            report = _historical_path(row[7])
            receipt = (_history_spec(row[9]) or {}).get("_resume")
            if isinstance(receipt, dict) and isinstance(receipt.get("files"), dict):
                report = None
                try:
                    policy = AgentPathPolicy.from_stored(payload)
                    for name in ("report", "estimate", "batch-report", "batch-results"):
                        entry = receipt["files"].get(name)
                        if isinstance(entry, dict) and entry.get("job") == safe_id:
                            report = _verified_receipt(policy, name, entry)
                            if report:
                                break
                except (ValueError, OSError, RuntimeError):
                    pass
            return HistoricalJob(
                safe_id, state, row[12], row[13], warning,
                source if isinstance(source, str) and len(source) <= 4096 else "",
                _historical_path(row[6]), report, artifacts,
            ), False
        except (ValueError, TypeError, OverflowError, RecursionError):
            message = f"Skipped corrupt job record {safe_id}: {category}"
            if len(self.recovery_warnings) < 100 and message not in self.recovery_warnings:
                self.recovery_warnings.append(message)
            return None, False

    def _cancel_legacy_exchange(self, job_id: str) -> None:
        # Older estimate jobs could already have a pending dialogue batch.
        if not self._agent_exchange_db_path.is_file():
            return
        with AgentTranslationExchange(self._agent_exchange_db_path) as exchange:
            exchange.cancel_registered_job(job_id)

    def park_interrupted_exchange(self, job: JobRecord) -> bool:
        """Preserve a pending or answered batch without starting more work on inspection."""
        if (job.state == JobState.STOPPING or job.spec.estimate_only
                or normalize_provider_alias(job.dispatch_provider) != "agent_assisted"
                or not self._agent_exchange_db_path.is_file()):
            return False
        with AgentTranslationExchange(self._agent_exchange_db_path) as exchange:
            if not exchange.registered(job.id):
                return False
            summary = exchange.job_summary(job.id)
        if summary["state"] != "active" or not (summary["pending"] or summary["submitted"]):
            return False
        self._update(job, JobState.WAITING_AGENT, "Worker interrupted. Continue after submitting the agent batch.")
        return True

    def _legacy_pid(self, job: JobRecord) -> int | None:
        if job._owner or job.state in TERMINAL_JOB_STATES or job.state == JobState.WAITING_AGENT:
            return None
        if self._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_workers'").fetchone():
            worker = self._db.execute("SELECT pid FROM agent_workers WHERE job_id=?", (job.id,)).fetchone()
            if worker and isinstance(worker[0], int):
                return int(worker[0])
        return None

    def _load_durable_jobs(self, *, recover_interrupted: bool) -> None:
        rows = self._db.execute(
            "SELECT id,spec_json,state,message,progress_current,progress_total,output_path,report_path,error,usage_json,artifacts_json,events_json,created_at,updated_at,batch_results_json,support_id,archived,execution_owner FROM gui_jobs"
        ).fetchall()
        for row in rows:
            record, migrated_spec = self._decode_history(row)
            if (record and record.state == JobState.WAITING_AGENT
                    and (not row[17] or execution.alive(row[17]) is False)
                    and (isinstance(record, HistoricalJob) or record.spec.estimate_only)):
                self._cancel_legacy_exchange(record.id)
            if not isinstance(record, JobRecord):
                continue
            self._jobs[record.id] = record
            if recover_interrupted and (pid := self._legacy_pid(record)) and execution.probe(pid)[0] is not False:
                continue
            if record.state not in TERMINAL_JOB_STATES and record._owner:
                if not recover_interrupted:
                    continue
                live = execution.alive(record._owner)
                if live is None:
                    record.message = execution.UNKNOWN
                if live is not False:
                    continue
            try:
                if recover_interrupted and record.state not in TERMINAL_JOB_STATES and (
                    record.spec.estimate_only or record.state != JobState.WAITING_AGENT
                ):
                    if record.spec.estimate_only:
                        self.interrupt_estimate(record.id, recovery=True, expected=record)
                    elif not self.park_interrupted_exchange(record):
                        self.recover_interrupted(record, "Recovered after GUI restart.")
                elif migrated_spec:
                    self._persist(record)
            except StaleJob:
                self.refresh(record.id)

    def _persist(self, job: JobRecord, *, retain_owner: bool = False, claim: str | None = None) -> None:
        # A failed statement or COMMIT can leave a transaction open. Keep the
        # shared connection locked until rollback, including an agent reservation.
        with self._lock:
            try:
                self._write_job(job, retain_owner=retain_owner, claim=claim)
            except sqlite3.Error as error:
                if self._jobs.get(job.id) is job:
                    # Mutations precede persistence. Reload on demand, outside contention.
                    del self._jobs[job.id]
                    self._invalidated_jobs.add(job.id)
                try:
                    self._db.rollback()
                except sqlite3.Error as rollback_error:
                    raise error from rollback_error
                raise

    def _write_job(self, job: JobRecord, *, retain_owner: bool, claim: str | None) -> None:
        payload = job.spec.durable_dict()
        if job._route is not None:
            payload["_route"] = job._route
        if job._agent_policy.enabled:
            payload["_agent_roots"] = [str(root) for root in job._agent_policy.allowed_roots]
        spec_json = json.dumps(payload, ensure_ascii=False)
        owner = claim or job._owner
        if not retain_owner and (job.state in TERMINAL_JOB_STATES or job.state == JobState.WAITING_AGENT):
            owner = None
        cursor = self._db.execute(
            """INSERT INTO gui_jobs
            (id,spec_json,state,message,progress_current,progress_total,output_path,report_path,error,usage_json,artifacts_json,events_json,created_at,updated_at,batch_results_json,support_id,archived,event_path,execution_owner)
            SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
            WHERE ? IS NULL OR EXISTS (SELECT 1 FROM gui_jobs WHERE id=?)
            ON CONFLICT(id) DO UPDATE SET
                spec_json=excluded.spec_json, state=excluded.state, message=excluded.message,
                progress_current=excluded.progress_current, progress_total=excluded.progress_total,
                output_path=excluded.output_path, report_path=excluded.report_path,
                error=excluded.error, usage_json=excluded.usage_json, artifacts_json=excluded.artifacts_json,
                events_json=excluded.events_json, created_at=excluded.created_at, updated_at=excluded.updated_at,
                batch_results_json=excluded.batch_results_json, support_id=excluded.support_id,
                archived=excluded.archived, execution_owner=excluded.execution_owner
            WHERE gui_jobs.spec_json=? AND gui_jobs.state=? AND gui_jobs.execution_owner IS ?""",
            (
                job.id, spec_json, job.state.value,
                job.message, job.progress_current, job.progress_total,
                str(job.output_path) if job.output_path else None,
                str(job.report_path) if job.report_path else None, job.error,
                json.dumps({**job.usage, "_resume": job._resume} if job._resume else job.usage, ensure_ascii=False),
                json.dumps({key: str(value) for key, value in job.artifacts.items()}, ensure_ascii=False),
                json.dumps(job.events, ensure_ascii=False), job.created_at, job.updated_at,
                json.dumps(job.batch_results, ensure_ascii=False),
                job.support_id,
                int(job.archived),
                str(event.absolute()) if (event := publication.current_event()) else None, owner,
                job._stored_spec, job.id, job._stored_spec, job._stored_state, job._owner,
            ),
        )
        self._db.commit()
        if not cursor.rowcount:
            self._jobs.pop(job.id, None)
            raise StaleJob("stored job options changed or execution is no longer current")
        job._stored_spec = spec_json
        job._stored_state = job.state.value
        job._owner = owner
        # A reader may have reloaded a different record while this worker continued.
        self._jobs[job.id] = job
        self._invalidated_jobs.discard(job.id)

    def submit(
        self,
        spec: GuiJobSpec,
        *,
        job_id: str | None = None,
        enqueue: bool = True,
        retry_of: JobRecord | None = None,
        selected_retry: bool = False,
        fresh: bool = False,
    ) -> JobRecord:
        job = self.prepare(spec, job_id=job_id, retry_of=retry_of, selected_retry=selected_retry, fresh=fresh)
        with self._lock:
            self.insert(job, launch=enqueue)
        try:
            self.register(job)
            if enqueue:
                self._enqueue(job)
        except Exception:
            with self._lock:
                job.error = "Worker failed to start. Check local storage and retry."
                self._update(job, JobState.FAILED, job.error)
            raise
        return job

    def _enqueue(self, job: JobRecord) -> None:
        self._executor.submit(self._run, job.id, Path(job.spec.input_path).expanduser().resolve(),
                              token=json.loads(job._owner or "{}").get("token"))

    def prepare(self, spec: GuiJobSpec, *, job_id: str | None = None,
                retry_of: JobRecord | None = None, selected_retry: bool = False, fresh: bool = False) -> JobRecord:
        path = Path(spec.input_path).expanduser().resolve()
        if spec.input_mode not in {"auto", "subtitle", "video", "folder"}:
            raise ValueError("unsupported GUI input mode")
        if spec.estimate_only:
            if spec.input_mode == "auto" and path.suffix.casefold() in TEXT_SUBTITLE_EXTENSIONS:
                spec = replace(spec, input_mode="subtitle")
            spec.validate_durable_estimate(path)
        if spec.input_mode == "folder":
            if not path.is_dir():
                raise ValueError("folder mode requires an existing directory")
            for raw in spec.selected_inputs:
                selected = Path(raw).expanduser().resolve()
                # Only pending rows must still exist when resuming a recorded selection.
                if not selected.is_relative_to(path) or (not spec.resume_run and not selected.is_file()):
                    raise ValueError("selected folder inputs must be existing files inside the chosen folder")
        elif not path.is_file():
            raise ValueError("input path must be an existing file")
        suffix = path.suffix.casefold()
        if spec.input_mode == "auto":
            if suffix in core.VIDEO_EXTENSIONS:
                spec = replace(spec, input_mode="video")
            elif suffix in TEXT_SUBTITLE_EXTENSIONS | IMAGE_SUBTITLE_EXTENSIONS:
                spec = replace(spec, input_mode="subtitle")
            else:
                raise ValueError("automatic input mode requires a supported media or subtitle file")
        if spec.input_mode == "video" and suffix not in core.VIDEO_EXTENSIONS:
            raise ValueError("embedded subtitle mode requires a supported media file")
        if spec.input_mode == "subtitle" and suffix not in TEXT_SUBTITLE_EXTENSIONS | IMAGE_SUBTITLE_EXTENSIONS:
            raise ValueError("external Quick Translate supports SRT, ASS, SSA, VTT/WebVTT, and PGS/SUP")
        if spec.input_mode == "folder" and len(spec.target_languages) != 1:
            raise ValueError("folder mode currently runs one target language per durable batch")
        if len(set(language.casefold() for language in spec.target_languages)) != len(spec.target_languages):
            raise ValueError("target languages must be unique")
        for target_language in spec.target_languages:
            resolve_target_profile(spec.target_profile, target_language)
        if len(spec.target_languages) > 1 and spec.glossary:
            raise ValueError(
                "multi-target jobs require separate target-specific glossary runs; "
                "clear the glossary or translate one target at a time"
            )
        if (
            spec.ocr.enabled
            and spec.ocr.language.casefold() in {"", "auto", "und", "unknown"}
            and spec.input_mode not in {"video", "folder"}
        ):
            raise ValueError(
                "confirm the visible image subtitle language before enabling OCR; "
                "automatic OCR language selection is available only for embedded tracks with language metadata"
            )
        route = ROUTES_BY_VALUE.get(spec.provider)
        from nyx_ai_translator.pipeline.profiles import profile_generation_enforced
        names = spec.character_name_style
        if not spec.estimate_only and names == "auto":
            names = self._config_loader().get("general", {}).get("character_name_style", "auto")
        if not spec.estimate_only and (names.startswith("model-") or names == "auto" and profile_generation_enforced(spec.provider)):
            incompatible = [p for p in spec.fallback_providers if not profile_generation_enforced(p)]
            if incompatible:
                raise ValueError("AI name formatting cannot use these backup translators: " + ", ".join(incompatible)
                                 + ". Remove them or choose approved-name formatting.")
        if not spec.estimate_only and (spec.rolling_summary or spec.term_proposals):
            if normalize_provider_alias(spec.provider) not in core.METADATA_PROVIDERS:
                raise ValueError("Batch summaries and term proposals require a supported concrete AI provider")
            if spec.fallback_providers:
                raise ValueError("Disable provider fallbacks when using batch summaries or term proposals")
        binding = None
        if not spec.estimate_only:
            config = self._configured_copy(spec, self._config_loader())
            binding = authorized_route(spec.provider, config)
            if retry_of is not None:
                verify_route(retry_of._route, binding, retry_of.spec.provider)
            if spec.review_provider:
                readiness = core.provider_setup_status(normalize_provider_alias(spec.review_provider), config)
                if readiness.startswith("needs") or readiness in {"disabled", "configuration unknown"}:
                    raise ValueError(f"review provider is not ready: {readiness}")
            canonical = binding["provider"]
            capabilities = provider_capabilities(canonical)
            if spec.glossary_analysis == "ai" and not capabilities.supports_prompt_context:
                raise ValueError(f"{canonical} does not support AI glossary analysis; choose local or off")
            readiness = core.provider_setup_status(canonical, config)
            if readiness.startswith("needs") or readiness in {"disabled", "configuration unknown"}:
                label = route.label if route else spec.provider
                raise ValueError(f"{label} is not ready: {readiness}")
        if spec.artifact_directory:
            artifact_directory = Path(spec.artifact_directory).expanduser().resolve()
            if artifact_directory.exists() and not artifact_directory.is_dir():
                raise ValueError("reports and artifacts path must be a directory")
            try:
                artifact_directory.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ValueError(f"cannot create reports and artifacts directory: {exc}") from exc
        job = JobRecord(id=job_id or secrets.token_urlsafe(12), spec=spec, _agent_policy=current_policy(), _route=binding)
        if fresh:
            job._resume["fresh"] = True
        elif retry_of and not spec.estimate_only:
            job._resume = copy.deepcopy(retry_of._resume)
            job._resume.pop("publication_failure", None)
            job._resume.pop("cue_progress", None)
            if selected_retry:
                job._resume["selected"] = True
            job._resume.pop("includes_previous_usage", None)
            job._resume["warning"] = retry_of.retry_warning()
            if job._resume["warning"]:
                self._update(job, JobState.CREATED, job._resume["warning"], preparing=True)
        if spec.domain_pack == "fantasy-rpg":
            self._update(job, JobState.CREATED, core.LEGACY_PACK_NOTICE, preparing=True)
        if spec.estimate_only:
            self._update(job, JobState.CREATED, "Created local estimate", preparing=True)
        elif route and route.certification == "not-tested":
            self._update(job, JobState.CREATED, "Warning: Not tested by SubNyx — this provider route may fail", preparing=True)
        self._update(job, JobState.QUEUED,
                     "Queued for estimate" if spec.estimate_only else "Queued for translation", preparing=True)
        return job

    def insert(self, job: JobRecord, *, launch: bool) -> None:
        # The insert commits any idempotency reservation on this same connection.
        if launch:
            job._owner = execution.identity(launch=True)
        self._persist(job)

    def register(self, job: JobRecord) -> None:
        if not job.spec.estimate_only and normalize_provider_alias(job.dispatch_provider) == "agent_assisted":
            with AgentTranslationExchange(self._agent_exchange_db_path) as exchange:
                exchange.register_job(job.id)
                current = self.get(job.id)
                if not current or current.state in TERMINAL_JOB_STATES:
                    exchange.cancel_registered_job(job.id)
                    return
        self._announce(job, job.state, job.message)

    def get(self, job_id: str) -> JobRecord | None:
        with self._lock:
            if self._closed:
                return self._jobs.get(job_id)
            job = self.lookup(job_id)
            return job if isinstance(job, JobRecord) else None

    def lookup(self, job_id: str, *, refresh: bool = False) -> JobRecord | HistoricalJob | None:
        """Public lookup preserves live progress only while the durable spec still matches."""
        with self._lock:
            row = self._db.execute(
                "SELECT id,spec_json,state,message,progress_current,progress_total,"
                "output_path,report_path,error,usage_json,artifacts_json,events_json,"
                "created_at,updated_at,batch_results_json,support_id,archived,execution_owner "
                "FROM gui_jobs WHERE id=?",
                (job_id,),
            ).fetchone()
            self._invalidated_jobs.discard(job_id)
            if row is None:
                self._jobs.pop(job_id, None)
                return None
            cached = self._jobs.get(job_id)
            if (not refresh and cached is not None and cached._stored_spec == row[1]
                    and cached._stored_state == row[2] and cached._owner == row[17] and cached.updated_at >= row[13]):
                return cached
            record, _migrated = self._decode_history(row)
            if isinstance(record, JobRecord):
                self._jobs[job_id] = record
            return record

    def refresh(self, job_id: str) -> JobRecord | None:
        """Workers must never receive a display-only record."""
        job = self.lookup(job_id, refresh=True)
        return job if isinstance(job, JobRecord) else None

    def _controllable(self, job_id: str) -> JobRecord:
        job = self.lookup(job_id, refresh=True)
        if job is None:
            raise ValueError("job not found")
        if isinstance(job, HistoricalJob):
            raise ValueError("Invalid saved options. Submit a new job with valid settings.")
        return job

    def run_pending(self, job_id: str, *, token: str | None = None) -> JobRecord:
        """Run one pre-created queued job in the current worker process."""
        job = self.refresh(job_id)
        if job is None:
            raise ValueError("job not found")
        if job.spec.estimate_only:
            if job.state in {JobState.STOPPED, JobState.CANCELLED}:
                return job
            if job.state in {JobState.PAUSED, JobState.STOPPING}:
                return self.interrupt_estimate(job_id, recovery=True)
        if job.state not in {JobState.QUEUED, JobState.PAUSED, JobState.STOPPING}:
            raise ValueError(f"cannot run a {job.state.value} job")
        with job._agent_policy.active():
            self._run(job.id, Path(job.spec.input_path).expanduser().resolve(), token=token)
        completed = self.refresh(job_id)
        if completed is None:
            raise ValueError("job disappeared during execution")
        return completed

    def list(self) -> list[JobRecord]:
        with self._lock:
            if not self._closed:
                for job_id in tuple(self._invalidated_jobs):
                    self.lookup(job_id)
            return sorted(self._jobs.values(), key=lambda job: job.created_at, reverse=True)

    def history_page(
        self,
        *,
        page: int = 1,
        page_size: int = DEFAULT_HISTORY_PAGE_SIZE,
        state: str = "",
        provider: str = "",
        query: str = "",
        archived: bool = False,
    ) -> dict[str, Any]:
        """Return one bounded history page without exposing subtitle content."""
        page = max(1, int(page))
        page_size = min(MAX_HISTORY_PAGE_SIZE, max(1, int(page_size)))
        clauses = ["archived=?", "json_valid(spec_json)"]
        values: list[Any] = [int(archived)]
        if state:
            clauses.append("state=?")
            values.append(state)
        if provider:
            clauses.append("json_extract(spec_json, '$.provider')=?")
            values.append(provider)
        if query.strip():
            clauses.append(
                "(instr(nyx_history_fold(json_extract(spec_json, '$.input_path')), ?) > 0 "
                "OR instr(nyx_history_fold(message), ?) > 0)"
            )
            needle = _history_fold(query)
            values.extend((needle, needle))
        where = " AND ".join(clauses)
        offset = (page - 1) * page_size
        select = (
            "SELECT id,spec_json,state,message,progress_current,progress_total,"
            "output_path,report_path,error,usage_json,artifacts_json,events_json,"
            "created_at,updated_at,batch_results_json,support_id,archived,execution_owner "
            f"FROM gui_jobs WHERE {where} ORDER BY created_at DESC LIMIT ? OFFSET ?"  # nosec B608
        )
        with self._lock:
            total = int(self._db.execute(
                f"SELECT COUNT(*) FROM gui_jobs WHERE {where}",  # nosec B608
                values,
            ).fetchone()[0])
            rows = self._db.execute(
                select, (*values, page_size, offset),
            ).fetchall()
            jobs: list[dict[str, Any]] = []
            for row in rows:
                record, _migrated = self._decode_history(row)
                if record is not None:
                    jobs.append(record.public())
        return {
            "jobs": jobs,
            "page": page,
            "page_size": page_size,
            "total": total,
            "pages": max(1, (total + page_size - 1) // page_size),
            "archived": archived,
        }

    def archive(self, job_id: str, archived: bool = True) -> JobRecord:
        with self._lock:
            job = self._controllable(job_id)
            if job.state not in TERMINAL_JOB_STATES:
                raise ValueError("only terminal jobs can be archived")
            job.archived = bool(archived)
            job.updated_at = time.time()
            self._jobs[job.id] = job
            self._persist(job, retain_owner=True)
            return job

    def pause(self, job_id: str) -> JobRecord:
        with self._control:
            job = self._controllable(job_id)
            if job.spec.estimate_only:
                raise ValueError("Estimates cannot be paused. Stop the estimate instead.")
            if job.state in TERMINAL_JOB_STATES or job.state == JobState.STOPPING:
                raise ValueError(f"cannot pause a {job.state.value} job")
            if job.state == JobState.WAITING_AGENT:
                raise ValueError(
                    "cannot pause a job that is waiting for an agent; submit or stop it"
                )
            if job.state == JobState.PAUSED:
                return job
            message = ("Paused before worker start" if job.state == JobState.QUEUED
                       else "Pause requested; waiting for the current provider request to finish")
            self._update(job, JobState.PAUSED, message)
            return job

    def continue_job(self, job_id: str) -> JobRecord:
        with self._control:
            job = self._controllable(job_id)
            if job.spec.estimate_only:
                raise ValueError("Estimates cannot be continued. Submit a new estimate.")
            if job.state == JobState.WAITING_AGENT:
                if not self.resume_submitted(job):
                    raise ValueError("Submit the pending agent batch before continuing.")
                self._enqueue(job)
                return job
            if job.state != JobState.PAUSED:
                raise ValueError("job is not paused")
            pending = job.message == "Paused before worker start"
            self._update(job, JobState.QUEUED if pending else JobState.TRANSLATING,
                         "Queued after early pause" if pending else "Continuing from the next safe boundary")
            self._control.notify_all()
            return job

    def interrupt_estimate(self, job_id: str, *, recovery: bool = False, expected: JobRecord | None = None) -> JobRecord:
        """Serialize cancellation with the worker's decision to begin publication."""
        with self._control, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            job = self.refresh(job_id)
            if expected and job and (job._owner, job.state, job._stored_spec) != (
                expected._owner, expected.state, expected._stored_spec
            ):
                return job
            if job is None or not job.spec.estimate_only:
                raise ValueError("Estimate is no longer available")
            if job.state in TERMINAL_JOB_STATES:
                if recovery:
                    return job
                raise ValueError("Estimate already finished")
            if job.state == JobState.VALIDATING and not recovery:
                raise ValueError("Estimate report is already being finalized")
            message = "Estimate interrupted. Submit a new estimate." if recovery else "Estimate stopped"
            if recovery:
                try:
                    job.spec.validate_durable_estimate()
                except (OSError, ValueError) as exc:
                    message = str(exc) if isinstance(exc, ValueError) else "Estimate input unavailable"
            if job.state == JobState.WAITING_AGENT:
                self._cancel_legacy_exchange(job_id)
            if job.state == JobState.VALIDATING:
                job.error = message
                self._update(job, JobState.FAILED, message)
            elif job.state == JobState.CREATED:
                self._update(job, JobState.CANCELLED, message)
            else:
                if not can_transition(job.state, JobState.STOPPED):
                    self._update(job, JobState.STOPPING, "Stopping local estimate")
                self._update(job, JobState.STOPPED, message)
            return job

    def stop(self, job_id: str) -> JobRecord:
        with self._control:
            job = self._controllable(job_id)
            if job.state in TERMINAL_JOB_STATES:
                raise ValueError(f"cannot stop a {job.state.value} job")
            pid = self._legacy_pid(job)
            live = execution.alive(job._owner) if job._owner else execution.probe(pid)[0] if pid else True
            # Preserve legacy PID evidence only when revoking a possibly active worker.
            legacy = execution.identity(pid=pid) if pid and pid > 0 and live is not False else None
            if job.spec.estimate_only:
                return self.interrupt_estimate(job_id, recovery=live is not True)
            if live is None:
                self._update(job, JobState.STOPPED, "Stopped. " + execution.UNKNOWN
                             + " Check for .recovery files beside the output.", retain_owner=True, claim=legacy)
                self._control.notify_all()
                return job
            if job.state == JobState.WAITING_AGENT:
                self._stop_requested.add(job_id)
                self._update(
                    job,
                    JobState.STOPPED,
                    "Stopped while waiting for a connected agent",
                )
                self._control.notify_all()
                return job
            if job._owner and (job.state == JobState.QUEUED or (
                job.state == JobState.PAUSED and job.message == "Paused before worker start"
            )):
                self._update(job, JobState.STOPPED, "Stopped before worker start")
            elif job.state == JobState.STOPPING or live is False:
                self._update(job, JobState.STOPPED, self._stop_message(job) if job.output_path else
                             "Stopped. A request already sent may still finish. Check for .recovery files beside the output.",
                             retain_owner=live is not False, claim=legacy)
            else:
                self._update(job, JobState.STOPPING, "Stopping after the current provider request")
            self._control.notify_all()
            return job

    def check_retry_owner(self, job: JobRecord) -> None:
        if job.state == JobState.STOPPED and job._owner:
            if execution.alive(job._owner) is not False:
                raise ValueError(execution.UNKNOWN)
            with self._lock, self._db:
                self._db.execute("UPDATE gui_jobs SET execution_owner=NULL WHERE id=? "
                                 "AND execution_owner=? AND state='stopped' AND spec_json=?",
                                 (job.id, job._owner, job._stored_spec))

    def retry_payload(self, original: JobRecord, paths: Sequence[str] | None = None) -> dict[str, Any]:
        self.check_retry_owner(original)
        original.spec.validate_durable_estimate()
        if original.state not in TERMINAL_JOB_STATES:
            raise ValueError("only terminal jobs can be retried")
        payload = original.spec.as_dict()
        payload["resume"] = True
        if paths is not None:
            if original.spec.input_mode != "folder":
                raise ValueError("selected retry requires a terminal folder job")
            retryable = {str(item.get("input_path")) for item in original.batch_results
                         if item.get("status") in {"failed", "needs-ocr"}}
            selected = sorted({str(Path(item).expanduser().resolve()) for item in paths})
            if not selected or not set(selected) <= retryable:
                raise ValueError("choose one or more files that failed or required OCR in this batch")
            payload["selected_inputs"] = selected
        if (not original.spec.estimate_only and original.spec.input_mode != "folder"
                and original.output_path and not original._resume.get("targets")):
            raise ValueError("Cannot verify the previous subtitle. Check it first, then submit a new job.")
        if original.spec.input_mode == "folder":
            payload["resume_run"] = self._folder_run_id(original)
            if not payload["resume_run"] and (paths is not None or not original.before_translation()):
                raise ValueError(_UNVERIFIED_RUN)
        return payload

    @staticmethod
    def checked_retry_spec(original: JobRecord, spec: GuiJobSpec, *, explicit: bool) -> GuiJobSpec:
        """Bound a selected retry to this run's unfinished failures before creating another job."""
        if not explicit and not original._resume.get("selected"):
            return spec  # An initial folder selection belongs to whole-run resume.
        if not spec.resume_run or not spec.selected_inputs:
            raise ValueError(_UNVERIFIED_RUN)
        folder = Path(spec.input_path).expanduser().resolve()
        root = spec.run_dir or spec.artifact_directory
        manifest = (Path(root).expanduser().resolve() if root else folder / ".nyx-runs") / "manifest.sqlite3"
        with original._agent_policy.active():
            current_policy().check_database(manifest)
            try:
                with closing(sqlite3.connect(manifest.as_uri() + "?mode=ro", uri=True)) as db:
                    db.row_factory = sqlite3.Row
                    db.execute("BEGIN")
                    run = db.execute("SELECT options_json,execution_owner FROM runs WHERE id=?",
                                     (spec.resume_run,)).fetchone()
                    options = _history_spec(run["options_json"]) if run else None
                    if (not options or options.get("folder") != str(folder) or not original._route
                            or options.get("_route") != original._route
                            or options.get("target_language") != spec.target_languages[0]
                            or options.get("source_language") != spec.source_language):
                        raise ValueError(_UNVERIFIED_RUN)
                    if run["execution_owner"] and execution.alive(run["execution_owner"]) is not False:
                        raise ValueError(execution.UNKNOWN)
                    rows = db.execute("SELECT input_path,status,input_sha256 FROM jobs WHERE run_id=?",
                                      (spec.resume_run,)).fetchall()
                    failures = core.BatchManifest.failure_paths(db, spec.resume_run, rows)
            except (sqlite3.Error, OSError) as exc:
                raise ValueError(_UNVERIFIED_RUN) from exc

            records = {row["input_path"]: row for row in rows}
            shown = {row["input_path"]: row["status"] for row in original.batch_results
                     if row["status"] != "not-queued"}
            if (len(records) != len(rows) or not set(spec.selected_inputs) <= records.keys()
                    or (shown and shown.keys() != records.keys())):
                raise ValueError(_UNVERIFIED_RUN)
            finished = {"completed", "completed-with-warnings", "skipped-existing"}
            failed = {"failed", "needs-ocr"}
            interrupted = {"pending", *core.BatchManifest.ACTIVE_STATUSES}
            for path, row in records.items():
                if row["status"] not in finished and (
                    row["status"] not in failed | interrupted or shown.get(path) in finished
                ):
                    raise ValueError(_UNVERIFIED_RUN)
            selected = tuple(path for path in spec.selected_inputs if records[path]["status"] not in finished)
            if not failures.issuperset(selected) or (explicit and (
                selected != spec.selected_inputs or any(records[path]["status"] not in failed for path in selected)
            )):
                raise ValueError(_UNVERIFIED_RUN)

            def verified(path: str) -> bool:
                source = Path(path)
                return source.is_relative_to(folder) and checkpoint.verified_file(source, records[path]["input_sha256"])

            if not selected:
                if all(row["status"] in finished for row in rows):
                    raise ValueError("No files remain to retry in this batch.")
                if any(status in failed and records[path]["status"] in failed and verified(path)
                       for path, status in shown.items()):
                    raise ValueError(_RETRY_OTHER_FILES)
                if all(row["status"] in interrupted and shown.get(path) == row["status"] and verified(path)
                       for path, row in records.items() if row["status"] not in finished):
                    raise ValueError(
                        "The selected files are finished. In Jobs, check the original stopped job and "
                        "choose Retry there to resume unfinished files."
                    )
                raise ValueError(_UNVERIFIED_RUN)
            if not all(map(verified, selected)):
                raise ValueError(_UNVERIFIED_RUN)
        return replace(spec, selected_inputs=selected)

    def run_again(self, job_id: str) -> JobRecord:
        with self._lock:
            original = self._controllable(job_id)
            if original.state not in {JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS} or original.spec.estimate_only:
                raise ValueError("Run again requires a completed translation")
            spec = replace(original.spec, resume_run=None, contributor_opt_in=False,
                           translator_note_text=None, translator_note="auto")
        return self.submit(spec, fresh=True, retry_of=original)

    def retry(self, job_id: str) -> JobRecord:
        return self._retry(job_id, None)

    def retry_selected(self, job_id: str, paths: Sequence[str]) -> JobRecord:
        return self._retry(job_id, paths)

    def _retry(self, job_id: str, paths: Sequence[str] | None) -> JobRecord:
        with self._lock:
            original = self._controllable(job_id)
            payload = self.retry_payload(original, paths)
        spec = self.checked_retry_spec(original, GuiJobSpec.from_mapping(payload), explicit=paths is not None)
        return self.submit(spec, retry_of=original, selected_retry=paths is not None)

    def _recovery_candidates(self, job: JobRecord, source: Path) -> Sequence[dict[str, Any]]:
        receipt = job._resume.get("publication_failure")
        targets = job.spec.target_languages
        if "publication_failure" in job._resume:
            if not receipt or not receipt["validation_passed"] or not receipt.get("recovery_operation"):
                return []
            return [row for row in recovery.list_completed(source, core.config_dir)
                    if row["target"] == receipt["target"] and row["operation"] == receipt["recovery_operation"]]

        # Legacy records attest to the bytes only. Do not offer another job's known operation.
        if ((job.events and (not isinstance(job.events[-1], dict) or job.events[-1].get("error_category")))
                or any(key.startswith("failed-output") for key in job.artifacts)):
            return []
        records = [row for row in recovery.list_completed(source, core.config_dir)
                   if row["target"] in targets and row["target"] not in job._resume.get("targets", {})]
        with self._lock:
            return [row for row in records if not self._db.execute(
                "SELECT 1 FROM gui_jobs WHERE id<>? AND state='failed' AND instr(usage_json, ?) LIMIT 1",
                (job.id, row["operation"]),
            ).fetchone()]

    def job_recovery(self, job_id: str, operation: str | None = None,
                     destination: str | None = None) -> dict[str, Any]:
        """List or explicitly save a copy. Never attach v1 bytes to a job or resume translation."""
        job = self.refresh(job_id)
        if job is None or job.state != JobState.FAILED or job.spec.estimate_only or job.spec.input_mode == "folder":
            raise ValueError("Recovery requires a failed single-file translation")
        policy = current_policy().intersect(job._agent_policy).intersect(AgentPathPolicy.from_roots(None))
        with policy.active():
            source = Path(job.spec.input_path).expanduser()
            if not source.is_absolute() or policy.resolve(source, label="job input") != source:
                raise ValueError("Cannot verify the original input path")
            records = self._recovery_candidates(job, source)
            if operation is None:
                receipt = job._resume.get("publication_failure")
                return {"records": records, "source_verified": False,
                        "operation_recorded": isinstance(receipt, dict) and bool(receipt.get("recovery_operation"))}
            row = next((item for item in records if item["operation"] == operation), None)
            if row is None:
                raise ValueError("Unknown recovery selection")
            if destination is None:
                # Keep the first choice stable across repeated saves, even when occupied.
                names = core._output_names(source, row["target"], row["extension"])
                output = next(name for name in names if name != source)
            else:
                output = Path(destination)
            if (not output.is_absolute() or ".." in output.parts
                    or (policy.enabled and not any(output.parent.is_relative_to(root) for root in policy.allowed_roots))
                    or policy.resolve(output.parent, label="recovery folder") != output.parent
                    or policy.resolve(output, label="recovery destination") != output):
                raise ValueError("Choose an absolute, unredirected destination")
            path, created = recovery.save_copy(source, operation, output, core.config_dir,
                                               expected_target=row["target"])
            return {"path": str(path), "created": created, "source_verified": False}

    def artifact(self, job_id: str, kind: str) -> Path | None:
        job = self.lookup(job_id)
        if job is None:
            return None
        path = job.output_path if kind == "output" else job.report_path if kind == "report" else job.artifacts.get(kind)
        if path and isinstance(job, JobRecord):
            return path if job.valid_artifact(kind, path) else None
        return path if path and path.is_file() else None

    def _update(
        self,
        job: JobRecord,
        state: JobState,
        message: str,
        current: int | None = None,
        total: int | None = None,
        *, error_category: str | None = None, retry_after: float | None = None,
        force: bool = False, preparing: bool = False, retain_owner: bool = False, claim: str | None = None,
    ) -> None:
        previous_state = job.state
        if state == JobState.FAILED and not job.spec.estimate_only and job.spec.input_mode != "folder":
            # Distinguish a known unrelated failure from a legacy row with no receipt.
            job._resume.setdefault("publication_failure", None)
        if job.spec.estimate_only and previous_state != state and not can_transition(previous_state, state):
            raise ValueError(f"invalid estimate transition: {previous_state} to {state}")
        job.state = state
        if state in TERMINAL_JOB_STATES:
            job.draft_preview.clear()
        job.message = message
        if current is not None:
            job.progress_current = current
        if total is not None:
            job.progress_total = total
        job.updated_at = time.time()
        job.events.append({
            "sequence": (job.events[-1].get("sequence", len(job.events)) if job.events else 0) + 1,
            "state": state.value,
            "message": message,
            "progress_current": job.progress_current,
            "progress_total": job.progress_total,
        })
        if error_category:
            job.events[-1]["error_category"] = error_category
            if error_category == "rate-limit":
                job.events[-1]["retry_after"] = retry_after
        if len(job.events) > 500:
            del job.events[:-500]
        if preparing:
            return
        last_persisted = self._last_persisted.get(job.id, 0.0)
        if (
            force or previous_state != state
            or state in TERMINAL_JOB_STATES
            or job.updated_at - last_persisted >= 0.25
        ):
            while True:
                try:
                    self._persist(job, retain_owner=retain_owner, claim=claim)
                    break
                except StaleJob:
                    if not job._executing:
                        raise
                    # A pause can land between a checkpoint and this write.
                    # Wait for Continue without replaying the operation. Stop,
                    # changed spec or lost ownership must still win.
                    event = job.events[-1]
                    self._boundary(job)
                    job.state = state
                    event["sequence"] = job.events[-1]["sequence"] + 1 if job.events else 1
                    job.events.append(event)
                    del job.events[:-500]
                    job.updated_at = time.time()
            self._last_persisted[job.id] = job.updated_at
        self._announce(job, state, message)

    def _announce(self, job: JobRecord, state: JobState, message: str) -> None:
        activate_diagnostic_context(job_id=job.id)
        record_event(
            "gui-job",
            "gui.job.state",
            stage="job",
            status="transition",
            support_id=job.support_id,
            state=state.value,
            provider=normalize_provider_alias(job.spec.provider),
            model=job.spec.model or "",
            input_mode=job.spec.input_mode,
            target_count=len(job.spec.target_languages),
        )
        if job.spec.project_path and (
            state in TERMINAL_JOB_STATES
            or state in {JobState.CREATED, JobState.QUEUED}
        ):
            try:
                ProjectStore.open(Path(job.spec.project_path)).record_job(
                    job_id=job.id,
                    input_path=Path(job.spec.input_path),
                    provider=job.spec.provider,
                    model=job.spec.model,
                    state=state.value,
                    output_path=job.output_path,
                    qa={"message": message},
                    usage=job.usage,
                )
            except (OSError, ProjectError):
                # A relocated/read-only project must not corrupt or hide the
                # translation job. Doctor reports the project-history issue.
                pass
        if (
            not job.spec.estimate_only
            and normalize_provider_alias(job.dispatch_provider) == "agent_assisted"
            and state in TERMINAL_JOB_STATES
        ):
            exchange_state = (
                "completed"
                if state in {JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS}
                else "cancelled"
                if state in {JobState.CANCELLED, JobState.STOPPED}
                else "failed"
            )
            with AgentTranslationExchange(
                self._agent_exchange_db_path
            ) as exchange:
                if not exchange.registered(job.id):
                    return
                if exchange_state in {"cancelled", "failed"}:
                    exchange.cancel_job(job.id)
                exchange.set_job_state(job.id, exchange_state)

    def _boundary(self, job: JobRecord, *, publishing: bool = False) -> None:
        """Poll the durable request, including controls from other GUI or CLI processes."""
        with self._control:
            while True:
                row = self._db.execute(
                    "SELECT state,execution_owner,spec_json FROM gui_jobs WHERE id=?", (job.id,),
                ).fetchone()
                if not row or row[1:] != (job._owner, job._stored_spec) or row[0] in TERMINAL_JOB_STATES:
                    raise JobStopped("Worker no longer owns this job")
                if publishing:
                    # An ordinary Stop drains finished work. Revocation, a changed
                    # spec or another owner above still prevents the commit.
                    return
                if row[0] != job._stored_state or job.state != row[0]:
                    job._stored_state = row[0]
                    job.state = JobState(row[0])
                    events = self._db.execute("SELECT events_json FROM gui_jobs WHERE id=?", (job.id,)).fetchone()
                    job.events = json.loads(events[0])
                if job.id in self._stop_requested or row[0] == JobState.STOPPING:
                    raise JobStopped("Stopped after the current provider request")
                if row[0] != JobState.PAUSED:
                    return
                self._control.wait(timeout=0.2)

    @staticmethod
    def _configured_copy(spec: GuiJobSpec, cfg: dict[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(cfg)
        result.setdefault("_runtime", {})["encoding_choice"] = spec.input_encoding
        general = result.setdefault("general", {})
        general.update({
            "default_quality": spec.quality,
            "input_encoding": spec.input_encoding,
            "translation_style": spec.translation_style,
            "domain_pack": spec.domain_pack,
            "target_profile": spec.target_profile,
            "arabic_gender_mode": spec.arabic_gender_mode,
            "rtl_inline_style_cleanup": spec.rtl_inline_style_cleanup,
            "rtl_ass_auto_direction": spec.rtl_ass_auto_direction,
            "character_name_style": (general.get("character_name_style", "auto") if spec.character_name_style == "auto"
                                     else spec.character_name_style),
            "formality": spec.formality,
            "nfo_context": spec.nfo_context,
            "confirmed_srt_speakers": spec.confirmed_srt_speakers,
            "qa_mode": spec.qa_mode,
            "readability_profile": spec.readability_profile,
            "readability_config": dict(spec.readability_config),
            "reflow_target": spec.reflow_target,
            "style_profile": spec.style_profile,
            "shorten_long_dialogue": spec.shorten_long_dialogue,
            "full_review": spec.full_review,
            "best_review_model": spec.best_review_model or cfg.get("general", {}).get("best_review_model", ""),
            "context_memory": _effective_context_memory(spec.provider, spec.context_memory),
            "context": spec.context,
            "context_file": spec.context_file or "",
            "glossary": spec.glossary or "",
            "project_path": spec.project_path or "",
            "show_name": spec.show_name,
            "cast_file": spec.cast_file or "",
            "cast": [dict(row) for row in spec.cast],
            "series_memory": spec.series_memory,
            "cast_scene_list": spec.cast_scene_list,
            "batch_mode": spec.batch_mode,
            "scene_aware_batching": spec.batch_mode == "scene",
            "batch_token_budget": spec.batch_tokens,
            "request_token_limit": spec.request_token_limit,
            "rolling_summary": spec.rolling_summary,
            "term_proposals": spec.term_proposals,
            "review_provider": spec.review_provider,
            "review_model": spec.review_model,
            "review_max_cues": spec.review_max_cues,
            "reviewer_consent": spec.reviewer_consent,
            "scene_hard_gap_seconds": spec.scene_gap_seconds,
            "parallel": spec.parallel,
            "episode_workers": spec.episode_workers,
            "request_interval": spec.request_interval,
            "bilingual_output": spec.bilingual,
            "fallback_providers": list(spec.fallback_providers),
            "translation_memory": spec.translation_memory or "",
            "glossary_analysis": spec.glossary_analysis,
            "context_token_budget": spec.context_token_budget,
            "price_input_per_million": spec.price_input_per_million,
            "price_output_per_million": spec.price_output_per_million,
            "overwrite_existing": spec.overwrite,
        })
        existing_ocr = dict(result.get("ocr") or {})
        result["ocr"] = {
            "enabled": spec.ocr.enabled,
            "engine": spec.ocr.engine,
            "language": spec.ocr.language,
            "components_dir": spec.ocr.components_dir or existing_ocr.get("components_dir"),
            "allow_download": spec.ocr.allow_download,
            "install_confirmed": spec.ocr.install_runtime,
            "keep_intermediate": spec.ocr.keep_intermediate,
            "confidence_threshold": float(existing_ocr.get("confidence_threshold", 65.0)),
            "cue_timeout_seconds": float(existing_ocr.get("cue_timeout_seconds", 30.0)),
            "max_workers": int(existing_ocr.get("max_workers", 1)),
        }
        result.setdefault("_runtime", {})["explicit_quality_controls"] = [
            "batch_token_budget", "context_memory", "qa_mode",
        ]
        if spec.model:
            provider = resolve_provider(spec.provider, result)
            if provider in result.get("providers", {}):
                result["providers"][provider]["model"] = spec.model
        openrouter = result.setdefault("providers", {}).setdefault("openrouter", {})
        if spec.openrouter_sort:
            openrouter["sort"] = spec.openrouter_sort
        if spec.openrouter_provider_order or "provider_order" not in openrouter:
            openrouter["provider_order"] = list(spec.openrouter_provider_order)
        openrouter["allow_fallbacks"] = spec.openrouter_allow_fallbacks and openrouter.get("allow_fallbacks", True)
        openrouter["reasoning_effort"] = spec.reasoning_effort
        return core.with_run_credit(
            result, contributor=(spec.translator_note_text or "").strip() if spec.contributor_opt_in else "",
            previous_text=spec.translator_note_text,
        )

    @staticmethod
    def preflight_targets(spec: GuiJobSpec, path: Path, cfg: dict[str, Any], provider: str,
                          targets: Sequence[str]) -> None:
        if spec.resume:
            core.preflight_file_targets(
                path, cfg, provider, spec.source_language, targets,
                checkpoint_dir=Path(spec.checkpoint_dir).expanduser().resolve() if spec.checkpoint_dir else None,
            )

    @staticmethod
    def target_context(spec: GuiJobSpec, cfg: dict[str, Any]) -> tuple[dict[str, Any], ProviderUsage]:
        return (copy.deepcopy(cfg) if len(spec.target_languages) > 1 else cfg), ProviderUsage()

    @staticmethod
    def _redacted_error(exc: BaseException, cfg: dict[str, Any]) -> str:
        if isinstance(exc, core.SubtitleEncodingUncertain):
            return exc.choice_message
        message = str(exc).strip() or exc.__class__.__name__
        secrets = collect_secret_values(cfg)
        for provider in (cfg.get("providers") or {}).values():
            for key in ("api_key", "token", "secret"):
                if secret := provider.get(key):
                    secrets.append(str(secret))
        return redact_text(message, secrets).replace("[REDACTED]", "[redacted]")[:2000]

    def _estimate_step(
        self, job: JobRecord, expected: JobState, target: JobState, message: str,
        *, report: Path | None = None, estimate: dict[str, Any] | None = None,
    ) -> bool:
        # The GUI and detached worker can have separate connections. Recheck under
        # the SQLite write lock so an accepted stop always wins over a stale worker.
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute(
                "SELECT state,spec_json,execution_owner FROM gui_jobs WHERE id=?", (job.id,),
            ).fetchone()
            if row != (expected.value, job._stored_spec, job._owner):
                self.refresh(job.id)
                return False
            self._jobs[job.id] = job
            if target == JobState.FAILED:
                job.error = message
            if report is not None:
                job.report_path = report
                job.artifacts["estimate"] = report
                job.usage = {"estimate": estimate}
                self._update(job, target, message, 1, 1)
            else:
                self._update(job, target, message)
            return True

    def _run_estimate(self, job: JobRecord) -> None:
        if not self._estimate_step(job, JobState.QUEUED, JobState.SCANNING, "Scanning subtitle for estimate"):
            return
        cfg: dict[str, Any] = {}
        try:
            spec = job.spec
            path = Path(spec.input_path).expanduser().resolve()
            spec.validate_durable_estimate(path)
            cfg = self._config_loader()
            estimate = core.estimate_file(
                path, spec.price_input_per_million, spec.price_output_per_million,
                spec.input_encoding, quality=spec.quality,
                batch_token_budget=spec.batch_tokens,
                cfg=self._configured_copy(spec, cfg), provider=spec.provider,
                source_language=spec.source_language, targets=spec.target_languages,
                resume=spec.resume, checkpoint_dir=Path(spec.checkpoint_dir) if spec.checkpoint_dir else None,
            )
            if not self._estimate_step(job, JobState.SCANNING, JobState.VALIDATING, "Finalizing estimate report"):
                return
            directory = Path(spec.artifact_directory).expanduser().resolve() if spec.artifact_directory else path.parent
            with publication.collect() as evidence:
                report = publish_estimate_report(directory / f"{path.stem}.nyx-estimate.json", estimate)
                job.remember("estimate", report, evidence.hashes["estimate"])
        except Exception as exc:
            job.support_id, _ = record_exception(
                "gui-job", "gui.job.failed", exc, stage="estimate", input_mode=job.spec.input_mode,
            )
            self._estimate_step(job, job.state, JobState.FAILED, self._redacted_error(exc, cfg))
            return
        self._estimate_step(
            job, JobState.VALIDATING, JobState.COMPLETED, "Estimate completed; no provider request was made",
            report=report, estimate=estimate,
        )

    def resume_submitted(self, job: JobRecord) -> bool:
        if (job.state != JobState.WAITING_AGENT or job.spec.estimate_only
                or normalize_provider_alias(job.dispatch_provider) != "agent_assisted"):
            return False
        with AgentTranslationExchange(self._agent_exchange_db_path) as exchange:
            summary = exchange.job_summary(job.id)
        if summary["state"] != "active" or not summary["submitted"] or summary["pending"]:
            return False
        try:
            with self._lock, self._db:
                self._db.execute("BEGIN IMMEDIATE")
                # A later parking cycle can have the same state and no owner.
                row = self._db.execute("SELECT updated_at FROM gui_jobs WHERE id=?", (job.id,)).fetchone()
                if row != (job.updated_at,):
                    return False
                self._update(job, JobState.QUEUED, "Agent submission received; resuming translation",
                             claim=execution.identity(launch=True))
        except StaleJob:
            return False  # another submitter or the parking worker won the same CAS
        return True

    def _run(self, job_id: str, path: Path, *, token: str | None = None) -> None:
        while True:
            job = self.get(job_id)
            if not job or job.state in TERMINAL_JOB_STATES:
                return
            policy = current_policy().intersect(job._agent_policy)
            if policy.enabled:
                policy.check_job(job.spec.as_dict(), run_id=self._folder_run_id(job))
                if policy.resolve(job.spec.input_path, label="worker input") != path:
                    raise ValueError("stored job input changed")
            expected = job._stored_spec
            with self._lock, self._db:
                self._db.execute("BEGIN IMMEDIATE")
                job = self.get(job_id)
                if not job or job.state in TERMINAL_JOB_STATES:
                    return
                if job._stored_spec != expected:
                    raise StaleJob("stored job options changed")
                pid = self._legacy_pid(job)
                if pid and pid not in {-1, os.getpid()} and execution.probe(pid)[0] is not False:
                    raise StaleJob("Another worker may still own this job")
                launch = json.loads(job._owner) if job._owner else {}
                if ((launch and not launch.get("launch")) or (token and launch.get("token") != token)
                        or (launch.get("pid", -1) not in {-1, os.getpid()} and not token)):
                    raise StaleJob("Worker claim is no longer valid")
                if job.state == JobState.STOPPING:
                    self._update(job, JobState.STOPPED, "Stopped before worker start")
                    return
                if job.state not in {JobState.QUEUED, JobState.PAUSED}:
                    raise StaleJob("Worker cannot claim this job")
                row = self._db.execute("SELECT event_path FROM gui_jobs WHERE id=?", (job_id,)).fetchone()
                owner = execution.identity(token=launch.get("token"))
                self._persist(job, claim=owner)
                job._executing = not job.spec.estimate_only
            event = Path(row[0]) if row and row[0] else publication.current_event()
            try:
                with (
                    publication.event_stream(event),
                    control.controlled(lambda: self._boundary(job), publish=lambda: self._boundary(job, publishing=True)),
                    leases.interruptible(control.checkpoint),
                ):
                    self._run_impl(job, path)
            except (StaleJob, control.JobStopped):
                self._settle_control(job, owner)
            finally:
                job._executing = False
                with self._lock, self._db:
                    self._db.execute("UPDATE gui_jobs SET execution_owner=NULL WHERE id=? "
                                     "AND execution_owner=? AND state='stopped' AND spec_json=?",
                                     (job_id, owner, job._stored_spec))
            # Submission can commit between observing pending and committing WAITING_AGENT.
            # Recheck after parking. The submitter and this worker share one conditional claim.
            if not self.resume_submitted(job):
                return
            token = json.loads(job._owner or "{}").get("token")

    def _settle_control(self, job: JobRecord, owner: str) -> None:
        with self._lock:
            current = self.refresh(job.id)
            if not current or current._owner != owner or current._stored_spec != job._stored_spec:
                return
            if current.state == JobState.STOPPING:
                current.usage, current.artifacts = job.usage, job.artifacts
                current._resume = job._resume
                current.output_path, current.report_path = job.output_path, job.report_path
                self._update(current, JobState.STOPPED, self._stop_message(current))

    @staticmethod
    def _stop_message(job: JobRecord) -> str:
        return (f"Stopped. Subtitle already saved at {job.output_path}" if job.output_path
                else "Stopped after the current provider request")

    @staticmethod
    def _target_summary(trace: dict[str, Any]) -> dict[str, Any]:
        # Retain QA and review status without storing cue text or the whole report.
        summary: dict[str, Any] = {}
        if trace.get("review_incomplete"):
            summary["review_incomplete"] = trace["review_incomplete"]
        review = trace.get("best_review")
        if review:
            summary["best_review"] = {k: review.get(k) for k in
                                      ("scope", "state", "checked", "eligible", "requests", "reported_tokens")}
        if trace.get("estimate_vs_actual"):
            summary["estimate_vs_actual"] = trace["estimate_vs_actual"]
        if ((trace.get("multilingual_qa") or {}).get("status") == "warning" or any(
                str(issue.get("severity") or "warning").casefold() in {"warning", "error"}
                for issue in ((trace.get("professional_qa") or {}).get("issues") or []))):
            summary["qa_warning"] = True
        return summary

    def _save_evidence(self, job: JobRecord) -> None:
        """Use the owning worker's existing conditional write, including pause/stop races."""
        with self._lock:
            while True:
                try:
                    job.updated_at = time.time()
                    self._persist(job)
                    return
                except StaleJob:
                    self._boundary(job)

    def _run_impl(self, job: JobRecord, path: Path) -> None:
        activate_diagnostic_context(run_id=new_run_id(), job_id=job.id)
        if job.spec.estimate_only:
            self._run_estimate(job)
            return
        cfg: dict[str, Any] = {}
        usage = ProviderUsage()
        trace: dict[str, Any] = {"targets": {}}
        artifact_root = (
            Path(job.spec.artifact_directory).expanduser().resolve()
            if job.spec.artifact_directory else None
        )

        def control_checkpoint() -> None:
            self._boundary(job)

        def draft_preview(payload: dict[str, Any]) -> None:
            with self._lock:
                if job.id not in self._stop_requested and job.state not in TERMINAL_JOB_STATES:
                    job.draft_preview = payload

        def progress(message: str) -> None:
            control_checkpoint()
            with self._control:
                lowered = message.casefold()
                state = (
                    JobState.OCR if any(term in lowered for term in ("ocr", "recogniz", "sup frame", "image subtitle"))
                    else JobState.VALIDATING if lowered.startswith("multilingual qa")
                    else JobState.EXTRACTING if any(term in lowered for term in ("extract", "selected subtitle"))
                    else JobState.TRANSLATING
                )
                self._update(job, state, message)

        try:
            control_checkpoint()
            with self._lock:
                if job.id in self._stop_requested:
                    self._update(job, JobState.STOPPED, "Stopped before provider work")
                    return
                self._update(job, JobState.SCANNING, f"Reading {path.name}")
            cfg = self._config_loader()
            cfg = self._configured_copy(job.spec, cfg)
            if job.spec.domain_pack == "fantasy-rpg":
                cfg["_runtime"]["pack_notified"] = True  # Recorded on the job before it was queued.
            verify_route(job._route, authorized_route(job.spec.provider, cfg), job.spec.provider)
            cfg.setdefault("_runtime", {})["agent_exchange"] = {
                "job_id": job.id,
                "db_path": str(self._agent_exchange_db_path),
            }
            cfg["_runtime"]["agent_exchange_wait_checkpoint"] = control_checkpoint
            cfg["_runtime"]["agent_exchange_park_on_pending"] = self._park_agent_wait
            cfg["_runtime"]["draft_preview"] = draft_preview
            if job._resume.pop("fresh", False):
                cfg["_runtime"]["fresh_translation"] = True
            with self._lock:
                self._update(job, JobState.TRANSLATING, "Starting translation")
            if job.spec.input_mode == "folder":
                self._run_folder(job, path, cfg, progress)
                return
            notices: list[str] = []
            outputs: list[Path] = []
            used_keys: set[str] = set()
            source_digest = checkpoint.file_sha256(path)
            finished = job._resume.setdefault("targets", {})
            previous_credits: dict[str, set[str]] = {lang: set() for lang in finished}
            contracts = {lang: checkpoint.resume_contract(
                cfg, job.dispatch_provider, job.spec.source_language, lang, previous_credits=previous_credits.get(lang),
            ) for lang in job.spec.target_languages}
            for lang, entry in finished.items():
                if (lang in contracts and entry["contract"] != contracts[lang]
                        and checkpoint.affected_resume(cfg, job.dispatch_provider, lang)
                        and entry["contract"] == checkpoint.resume_contract(
                            cfg, job.dispatch_provider, job.spec.source_language, lang, legacy=True)):
                    raise checkpoint.RetiredCheckpoint(checkpoint.RETIRED_NOTICE)
                if (lang not in contracts or entry["source"] != source_digest
                        or entry["contract"] not in previous_credits[lang]
                        or not checkpoint.verified_file(Path(entry["output"]), entry["sha256"])):
                    raise ValueError("Cannot verify the saved target, input or settings. Check outputs and submit a new job.")
            self.preflight_targets(job.spec, path, cfg, job.dispatch_provider,
                                   [lang for lang in job.spec.target_languages if lang not in finished])
            if finished:
                with self._lock:
                    job.cue_progress()
            for target_index, target_language in enumerate(job.spec.target_languages, 1):
                control_checkpoint()
                key = publication.target_key(target_language, used_keys)
                if target_language in finished:
                    saved = finished[target_language]
                    output = Path(saved["output"])
                    usage.merge(ProviderUsage(**saved["usage"]))
                    job._resume["includes_previous_usage"] = True
                    outputs.append(output)
                    trace["targets"][target_language] = {"reused": True, **saved["summary"]}
                    notices.extend(saved["warnings"])
                    for companion in (f"review-{key}", f"glossary-{key}"):
                        if kept := job.recorded_file(companion):
                            job.artifacts[companion] = kept
                    with self._lock:
                        job.artifacts[f"target-{key}"] = output
                        job.output_path = outputs[0]
                        job.usage = usage.as_dict()
                    continue
                target_trace: dict[str, Any] = {}
                target_cfg, target_usage = self.target_context(job.spec, cfg)
                target_work: WorkProgress | None = None

                def work_progress(snapshot: WorkProgress) -> None:
                    nonlocal target_work
                    with self._lock:
                        target_work = snapshot
                        job.cue_progress(snapshot)
                        # Persist at a change of accepted batch or phase, not per cue.
                        self._save_evidence(job)

                target_cfg["_runtime"]["work_progress"] = work_progress
                with self._lock:
                    if "cue_progress" in job._resume:
                        job._resume["cue_progress"]["stage"] = "translating"
                    self._update(
                        job, JobState.TRANSLATING,
                        f"Target {target_index}/{len(job.spec.target_languages)}: {target_language}",
                    )
                safe_target = re.sub(r"[^A-Za-z0-9._-]+", "-", target_language).strip("-.") or f"target-{target_index}"
                review_csv: bool | Path = job.spec.review_csv
                if job.spec.review_csv and artifact_root:
                    review_csv = artifact_root / f"{path.stem}.{safe_target}.review.csv"

                def target_saved(kind: str, actual: Path, digest: str) -> None:
                    if kind == "translated-output":
                        job.artifacts[f"target-{key}"] = actual
                        job.output_path = job.output_path or actual
                        finished[target_language] = {
                            "source": source_digest, "contract": contracts[target_language],
                            "output": str(actual.absolute()), "sha256": digest,
                            "usage": asdict(target_usage), "warnings": list(evidence.warnings),
                            "summary": self._target_summary(target_trace),
                            **({"work": asdict(target_work)} if target_work else {}),
                        }
                    elif kind in {"review", "glossary"}:
                        job.remember(f"{kind}-{key}", actual, digest)
                    elif kind == "failed-output":
                        job.remember(f"failed-output-{target_index}", actual, digest)
                    else:
                        return
                    total = copy.deepcopy(usage)
                    total.merge(target_usage)
                    job.usage = total.as_dict()
                    self._save_evidence(job)

                with publication.collect(review_csv if isinstance(review_csv, Path) else None) as evidence:
                    evidence.on_saved = target_saved
                    try:
                        output = self._translator(
                            path,
                            job.spec.source_language,
                            target_language,
                            job.dispatch_provider,
                            target_cfg,
                            track_choice=job.spec.track,
                            preferred_languages=list(job.spec.subtitle_languages),
                            overwrite=job.spec.overwrite,
                            resume=job.spec.resume,
                            checkpoint_dir=Path(job.spec.checkpoint_dir) if job.spec.checkpoint_dir else None,
                            review_csv=review_csv,
                            progress=progress,
                            trace=target_trace,
                            usage=target_usage,
                        )
                        if (target_language not in finished and output.is_file() and output != path
                                and "failed-output" not in evidence.paths):
                            target_saved("translated-output", output, checkpoint.file_sha256(output))
                    except (control.JobStopped, StaleJob, AgentExchangePending):
                        raise
                    except Exception as exc:
                        if (isinstance(exc, publication.ValidationFailure)
                                or target_language not in finished or "translated-output" not in evidence.paths):
                            job._resume["publication_failure"] = _publication_failure(exc, target_language, target_trace)
                            raise
                        output = evidence.paths["translated-output"]
                        evidence.warnings.append(
                            f"Subtitle saved at {output}. Optional processing failed ({type(exc).__name__})."
                        )
                    finally:
                        usage.merge(target_usage)
                        if target_language in finished:
                            finished[target_language].update(usage=asdict(target_usage), warnings=list(evidence.warnings),
                                                             summary=self._target_summary(target_trace))
                    notices.extend(evidence.warnings)
                    if evidence.paths:
                        target_trace["artifacts"] = {k: str(v) for k, v in evidence.paths.items()}
                outputs.append(output)
                trace["targets"][target_language] = target_trace
                with self._lock:
                    job.artifacts[f"target-{key}"] = output
                    job.output_path = outputs[0]
                    job.usage = usage.as_dict()
                    if target_language in finished:
                        saved_notice = (target_trace.get("review_incomplete") or {}).get("message")
                        self._update(job, JobState.TRANSLATING, saved_notice or f"Saved {output.name}", force=True)
            control_checkpoint()
            output = outputs[0]
            report_path = job.recorded_file("report") if all(
                details.get("reused") for details in trace["targets"].values()) else None
            if job.spec.report_json and not report_path:
                report_path = (
                    artifact_root / f"{path.stem}.nyx-report.json"
                    if artifact_root else output.with_suffix(".nyx-report.json")
                )
                report_trace = (
                    trace["targets"][job.spec.target_languages[0]]
                    if len(job.spec.target_languages) == 1 else trace
                )
                report = {
                    "schema_version": job.spec.schema_version,
                    "job_id": job.id,
                    "input_path": str(path),
                    "output_path": str(output),
                    "provider": job.spec.provider,
                    "source_language": job.spec.source_language,
                    "target_languages": list(job.spec.target_languages),
                    "quality": job.spec.quality,
                    "usage": usage.as_dict(),
                    "trace": report_trace,
                }
                try:
                    with publication.collect() as report_evidence:
                        report_path = publication.json_artifact("report", report_path, report)
                except Exception as exc:
                    report_path = None
                    notices.append(f"Report JSON could not be saved ({type(exc).__name__}). Subtitle saved at {output}")
                else:
                    job.remember("report", report_path, report_evidence.hashes["report"])
                    self._save_evidence(job)
            control_checkpoint()
            with self._lock:
                job.output_path = output
                job.report_path = report_path
                primary_trace = trace["targets"].get(job.spec.target_languages[0], {})
                extracted = primary_trace.get("extracted_path")
                if extracted and Path(extracted).is_file():
                    job.artifacts["extracted-source"] = Path(extracted)
                review_source = (primary_trace.get("best_review") or {}).get("review_source")
                if review_source and Path(review_source).is_file():
                    job.artifacts["review-source"] = Path(review_source)
                for name, artifact in ((primary_trace.get("ocr") or {}).get("artifacts") or {}).items():
                    candidate = Path(str(artifact))
                    if candidate.is_file():
                        job.artifacts[str(name).replace("_", "-")] = candidate
                job.usage = usage.as_dict()
                job.usage["review_coverage"] = {
                    lang: {key: details["best_review"].get(key) for key in
                           ("scope", "state", "checked", "eligible", "requests", "reported_tokens")}
                    for lang, details in trace["targets"].items() if details.get("best_review")
                }
                if primary_trace.get("estimate_vs_actual"):
                    job.usage["estimate_vs_actual"] = primary_trace["estimate_vs_actual"]
                has_warnings = any(details.get("qa_warning") or self._target_summary(details).get("qa_warning")
                                   for details in trace["targets"].values())
                final_state = JobState.COMPLETED_WITH_WARNINGS if has_warnings or notices else JobState.COMPLETED
                saved_message = (
                    f"Saved {len(outputs)} target subtitle(s)" if len(outputs) > 1 else f"Saved {output.name}"
                )
                if has_warnings:
                    saved_message += " with QA warnings"
                incomplete = [notice for notice in notices if notice.startswith(_INCOMPLETE_REVIEW)]
                if incomplete:
                    notices = [notice for notice in notices if not notice.startswith(_INCOMPLETE_REVIEW)]
                    if len(outputs) == 1 and not has_warnings and not notices:
                        saved_message = ""
                if notices:
                    saved_message += ". " + " ".join(notices)
                if incomplete:
                    saved_message = "\n".join([*incomplete, saved_message]).rstrip()
                # Keep historical output counts only for adapters with no structured plan.
                count = None if "cue_progress" in job._resume else len(outputs)
                self._update(job, final_state, saved_message, count, count)
        except AgentExchangePending as exc:
            with self._lock:
                job.error = ""
                job.usage = usage.as_dict()
                self._update(job, JobState.WAITING_AGENT, str(exc))
        except control.JobStopped as exc:
            with self._lock:
                job.error = ""
                if not job.spec.estimate_only and job.spec.input_mode == "folder":
                    try:
                        self._restore_partial_folder_state(job)
                    except (OSError, sqlite3.Error):
                        self.recovery_warnings.append("Stopped folder details unavailable. Check the manifest.")
                else:
                    job.usage = usage.as_dict()
                self._update(job, JobState.STOPPED, self._stop_message(job) if job.output_path else str(exc))
        except StaleJob:
            raise
        except Exception as exc:  # provider and validation errors become job state
            with self._lock:
                job.usage = usage.as_dict()
                job.support_id, _summary = record_exception(
                    "gui-job",
                    "gui.job.failed",
                    exc,
                    stage="job",
                    provider=normalize_provider_alias(job.spec.provider),
                    model=job.spec.model or "",
                    input_mode=job.spec.input_mode,
                )
                from nyx_ai_translator.ocr.pipeline import OcrReviewRequired
                if isinstance(exc, OcrReviewRequired) and exc.review_path is not None:
                    job.artifacts["ocr-review"] = exc.review_path
                job.error = self._redacted_error(exc, cfg)
                if not isinstance(exc, ProviderError) and job.error.casefold().startswith("needs-ocr"):
                    detail = job.error.split(". Standard SubNyx", 1)[0].split(". Standard Nyx", 1)[0].rstrip(". ")
                    job.error = (
                        detail + ". Enable Standard SubNyx OCR above, confirm the visible image "
                        "language, and run the job again."
                    )
                    state = JobState.NEEDS_OCR
                else:
                    state = JobState.FAILED
                self._update(job, state, job.error, error_category=failure_category(exc),
                             retry_after=exc.retry_after if isinstance(exc, ProviderError) else None)

    def _folder_run_id(self, job: JobRecord) -> str | None:
        if job.spec.resume_run:
            return job.spec.resume_run
        with self._lock:
            row = self._db.execute("SELECT batch_run_id FROM gui_jobs WHERE id=?", (job.id,)).fetchone()
        if row and row[0]:
            return str(row[0])
        return self._legacy_run_id(job.events)

    @staticmethod
    def _legacy_run_id(events: Sequence[dict[str, Any]]) -> str | None:
        # Legacy histories only recorded the manifest announcement.
        for event in reversed(events):
            match = re.match(r"run-id:\s*([A-Za-z0-9_-]+); manifest:", str(event.get("message") or ""))
            if match:
                return match.group(1)
        return None

    @staticmethod
    def _folder_usage(job: JobRecord, manifest: Path, run_id: str | None,
                      warnings: MutableSequence[str]) -> dict[str, Any]:
        # Count each recorded attempt once, including stops after a paid request.
        totals: dict[str, Any] = dict(request_count=0, retry_count=0, prompt_tokens=None,
                                      completion_tokens=None, total_tokens=None, cached_tokens=None, cost=None)
        empty = totals.copy()
        if not run_id or not manifest.is_file():
            return totals
        try:
            with closing(sqlite3.connect(manifest.as_uri() + "?mode=ro", uri=True)) as db:
                for raw, recorded in db.execute(
                    "SELECT e.details_json,e.created_at FROM events e JOIN jobs j ON j.id=e.job_id "
                    "WHERE j.run_id=? AND e.event='pipeline-trace'", (run_id,),
                ):
                    try:
                        trace = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    usage = trace.get("usage") if isinstance(trace, dict) else None
                    if not isinstance(usage, dict):
                        continue
                    if recorded < job.created_at and usage.get("request_count"):
                        job._resume["includes_previous_usage"] = True
                    add_observation(totals, usage, "prompt_tokens", "completion_tokens", "total_tokens",
                                    "cached_tokens", "cost", "missing_usage_requests")
        except (OSError, sqlite3.Error):
            warnings.append("Folder usage unavailable. Check the manifest before retrying.")
            return empty
        return totals

    def recover_interrupted(self, job: JobRecord, message: str) -> None:
        """Inspect durable evidence only. Never infer a numbered path or launch work."""
        try:
            with job._agent_policy.active():
                if job.spec.input_mode == "folder":
                    current_policy().check_job(job.spec.as_dict(), run_id=self._folder_run_id(job))
                    self._restore_partial_folder_state(job)
                else:
                    if job.output_path and not job.valid_artifact("output", job.output_path):
                        job.output_path = None
                    for kind, output in list(job.artifacts.items()):
                        if kind.startswith("target-") and not job.valid_artifact(kind, output):
                            job.artifacts.pop(kind)
                for name in job._resume.get("files", {}):
                    if not job.recorded_file(name):
                        job.artifacts.pop(name, None)
                if job.report_path and not job.valid_artifact("report", job.report_path):
                    job.report_path = None
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError):
            job.output_path = job.report_path = None
            job.artifacts.clear()
            self.recovery_warnings.append("Could not verify saved files. Inspect the original job before retrying.")
        self._update(job, JobState.STOPPED, self._stop_message(job) if job.output_path else message)

    def _restore_partial_folder_state(self, job: JobRecord) -> None:
        folder = Path(job.spec.input_path).expanduser().resolve()
        run_root = (
            Path(job.spec.run_dir).expanduser().resolve()
            if job.spec.run_dir else
            Path(job.spec.artifact_directory).expanduser().resolve()
            if job.spec.artifact_directory else
            folder / ".nyx-runs"
        )
        manifest = run_root / "manifest.sqlite3"
        run_id = self._folder_run_id(job)
        if not manifest.is_file() or not run_id:
            return
        results = _manifest_results(manifest, run_id, folder)
        if not results:
            return
        job.batch_results = results
        for index, item in enumerate(results, 1):
            if not item["output_path"]:
                continue
            output = Path(item["output_path"])
            if item["status"] in {"completed", "completed-with-warnings"}:
                job.output_path = job.output_path or output
                job.artifacts[f"translated-output-{index}"] = output
            elif item["status"] == "failed":
                job.artifacts[f"failed-output-{index}"] = output
        job.usage = self._folder_usage(job, manifest, run_id, self.recovery_warnings)
        job.artifacts["batch-manifest"] = manifest

    def _run_folder(
        self,
        job: JobRecord,
        folder: Path,
        cfg: dict[str, Any],
        progress: Callable[[str], None],
    ) -> None:
        run_root = (
            Path(job.spec.run_dir).expanduser().resolve()
            if job.spec.run_dir else
            Path(job.spec.artifact_directory).expanduser().resolve()
            if job.spec.artifact_directory else
            folder / ".nyx-runs"
        )
        # A parked Agent-assisted folder job must re-enter the same manifest.
        # Otherwise every submitted batch starts a new run and the already
        # claimed file can never be promoted.
        effective_resume_run = job.spec.resume_run or self._folder_run_id(job)

        def batch_started(run_id: str) -> None:
            with self._lock, self._db:
                changed = self._db.execute(
                    "UPDATE gui_jobs SET batch_run_id=? WHERE id=? AND execution_owner=? "
                    "AND spec_json=? AND state NOT IN ('stopped','cancelled')",
                    (run_id, job.id, job._owner, job._stored_spec),
                )
                if not changed.rowcount:
                    raise JobStopped("Worker no longer owns this job")

        def folder_progress(total: int, excluded: int, result=None) -> None:
            with self._lock:
                saved, skipped, _ = job._resume.get("folder_counts", (0, excluded, total))
                if result is not None:
                    if result.status in {"completed", "completed-with-warnings"} and result.output_path:
                        saved += 1
                    elif result.status == "skipped-existing":
                        skipped += 1
                job._resume["folder_counts"] = (saved, skipped, total)

        # A resumed manifest can include earlier results outside this invocation.
        job._resume.pop("folder_counts", None)
        if not effective_resume_run:
            cfg["_runtime"]["folder_progress"] = folder_progress
        cfg["_runtime"].update(batch_started=batch_started, execution_owner=job._owner,
                               retry_selected=job._resume.get("selected", False))
        def batch_saved(kind: str, path: Path, digest: str) -> None:
            if kind.startswith("batch-"):
                job.remember(kind, path, digest, run=run.run_id)
                self._save_evidence(job)

        with publication.collect() as run:
            run.on_saved = batch_saved
            results = self._folder_translator(
                folder,
                job.spec.source_language,
                job.spec.target_languages[0],
                job.dispatch_provider,
                cfg,
                recursive=job.spec.recursive,
                track_choice=job.spec.track,
                preferred_languages=list(job.spec.subtitle_languages),
                overwrite_policy=job.spec.overwrite_policy,
                skip_existing=job.spec.skip_existing or job.spec.overwrite_policy == "never",
                existing_subtitles=job.spec.existing_subtitles,
                resume=job.spec.resume,
                review_csv=job.spec.review_csv,
                progress=progress,
                run_dir=run_root,
                resume_run=effective_resume_run,
                review_html=job.spec.review_html,
                report_json=job.spec.report_json,
                include_paths=[Path(item) for item in job.spec.selected_inputs] if job.spec.selected_inputs else None,
            )
        run_id = run.run_id or effective_resume_run
        public_results = [{
            "input_path": str(result.input_path),
            "status": result.status,
            "output_path": str(result.output_path) if result.output_path else None,
            "detail": result.detail or (
                f"Saved translated subtitle next to source: {result.output_path.name}"
                if result.output_path and result.status in {"completed", "completed-with-warnings"} else ""
            ),
        } for result in results]
        # A resumed Agent-assisted run returns only the files processed during
        # that invocation.  Rehydrate the complete run from the manifest so the
        # final GUI/machine result does not omit files completed before an
        # earlier waiting-agent boundary.
        manifest_path = run_root / "manifest.sqlite3"
        if effective_resume_run and run_id and manifest_path.is_file():
            public_results = _manifest_results(manifest_path, run_id, folder)
        if not public_results:
            raise ValueError(
                "Batch contained no runnable inputs. Refresh discovery, select at least one ready file, "
                "or verify the resume run ID. No subtitle output was created."
            )
        counts: dict[str, int] = {}
        for result in public_results:
            counts[result["status"]] = counts.get(result["status"], 0) + 1
        batch_json = run_root / f"gui-{job.id}-batch-results.json"
        batch_artifact: Path | None = None
        try:
            with publication.collect() as batch_evidence:
                batch_evidence.on_saved = batch_saved
                batch_artifact = publication.json_artifact("batch-results", batch_json, {
                    "job_id": job.id, "run_id": run_id, "folder": str(folder),
                    "counts": counts, "results": public_results,
                })
        except Exception as exc:
            run.warnings.append(f"Batch results JSON could not be saved ({type(exc).__name__}).")
        else:
            if run.run_id and manifest_path.is_file():
                try:
                    with core.BatchManifest(run_root) as batch_manifest:
                        batch_manifest.add_run_artifact(run.run_id, "batch-results", batch_artifact,
                                                        batch_evidence.hashes["batch-results"])
                except (OSError, sqlite3.Error):
                    run.warnings.append(f"Batch results saved at {batch_artifact}. Manifest registration failed.")
        report_path = run.paths.get("batch-report")
        aggregate_usage = self._folder_usage(job, manifest_path, run_id, run.warnings)
        completed_outputs = [
            Path(item["output_path"]) for item in public_results
            if item["status"] in {"completed", "completed-with-warnings"} and item["output_path"]
        ]
        existing_outputs = [Path(item["output_path"]) for item in public_results if item["status"] == "skipped-existing" and item["output_path"]]
        failed_outputs = [Path(item["output_path"]) for item in public_results if item["status"] == "failed" and item["output_path"]]
        usable_outputs = [output for output in completed_outputs + existing_outputs if output.is_file()]
        hard_failures = sum(counts.get(status, 0) for status in ("failed", "needs-ocr"))
        warnings = len(run.warnings) + hard_failures + counts.get("completed-with-warnings", 0)
        self._boundary(job)
        with self._lock:
            job.batch_results = public_results
            job.usage = aggregate_usage
            job.output_path = usable_outputs[0] if usable_outputs else None
            job.report_path = report_path if report_path and report_path.is_file() else batch_artifact
            if batch_artifact:
                job.artifacts["batch-results"] = batch_artifact
            job.artifacts.update({name: path for name, path in run.paths.items() if name.startswith("batch-")})
            manifest = run_root / "manifest.sqlite3"
            if manifest.is_file():
                job.artifacts["batch-manifest"] = manifest
            for index, output in enumerate(completed_outputs, 1):
                if output.is_file():
                    job.artifacts[f"translated-output-{index}"] = output
            for index, output in enumerate(failed_outputs, 1):
                if output.is_file():
                    job.artifacts[f"failed-output-{index}"] = output
            if hard_failures and not usable_outputs:
                state = JobState.FAILED
                message = (
                    f"Batch produced no subtitle that passed QA: {len(public_results)} file(s) · "
                    + ", ".join(f"{key}={value}" for key, value in sorted(counts.items()))
                )
                job.error = message
            else:
                state = JobState.COMPLETED_WITH_WARNINGS if warnings else JobState.COMPLETED
                message = (
                    f"Batch saved {len(completed_outputs)} translated subtitle(s) next to their source files: "
                    + ", ".join(f"{key}={value}" for key, value in sorted(counts.items()))
                )
            if run.warnings:
                message += ". " + " ".join(run.warnings)
                if job.output_path:
                    message += f" Saved subtitle at {job.output_path}"
            # Keep one example of each reason in the summary. Every file keeps its own detail.
            incomplete: dict[str, str] = {}
            for row in public_results:
                if row["status"] == "completed-with-warnings" and row["output_path"]:
                    for notice in row["detail"].split(" | "):
                        if notice.startswith(_INCOMPLETE_REVIEW):
                            incomplete.setdefault(notice.partition(" Saved to ")[0], notice)
            if incomplete:
                message = "\n".join([*incomplete.values(), message])
            failed = [item for item in results if item.status == "failed"]
            categories = {item.error_category for item in failed}
            category = (categories.pop() if state == JobState.FAILED and len(categories) == 1
                        and len(failed) == hard_failures else None)
            self._update(job, state, message, len(public_results), len(public_results),
                         error_category=category,
                         retry_after=max((item.retry_after for item in failed if item.retry_after is not None), default=None))

    def shutdown(self) -> None:
        with self._control:
            self._stop_requested.update(self._invalidated_jobs)
            self._stop_requested.update(
                job_id for job_id, job in self._jobs.items()
                if job.state not in TERMINAL_JOB_STATES
            )
            self._control.notify_all()
        self._executor.shutdown(wait=True)
        with self._lock:
            self._db.close()
            self._closed = True


class JobStopped(core.BatchControlSignal):
    pass
