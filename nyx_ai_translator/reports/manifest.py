"""Resumable SQLite batch manifest."""

from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from nyx_ai_translator.models import ProviderUsage

from nyx_ai_translator.agent.security import AgentPathPolicy, current_policy
from nyx_ai_translator.pipeline import execution
from nyx_ai_translator.pipeline.checkpoint import RETIRED_NOTICE, RetiredCheckpoint, file_sha256, verified_file
from nyx_ai_translator.providers.routing import verify_route
from nyx_ai_translator.security import redact_text, redact_value
from nyx_ai_translator.storage import publication

class BatchManifest:
    ACTIVE_STATUSES = ("scanning", "selected", "extracting", "translating", "validating")

    @classmethod
    def check_resume_inputs(cls, database: Path, run_id: str, policy: AgentPathPolicy) -> None:
        """Include interrupted inputs that start_run will make pending again."""
        if not database.is_file():
            raise ValueError("Run manifest not found")
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            for path, status in db.execute("SELECT input_path,status FROM jobs WHERE run_id=?", (run_id,)):
                if status in {"pending", "failed", "needs-ocr"} or status in cls.ACTIVE_STATUSES:
                    policy.resolve(path, label="manifest input")

    def __init__(self, directory: Path, secrets: list[str] | None = None):
        if current_policy().enabled:
            current_policy().check_database(directory / "manifest.sqlite3")
        directory.mkdir(parents=True, exist_ok=True)
        self.secrets = list(secrets or [])
        self.owner: str | None = None
        self._owned_run: str | None = None
        self._snapshot: tuple[sqlite3.Row, list[sqlite3.Row]] | None = None
        self._selected: set[str] | None = None
        self.path = directory / "manifest.sqlite3"
        self.connection = sqlite3.connect(self.path, timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA busy_timeout=30000")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, created_at REAL NOT NULL, options_json TEXT NOT NULL,
                status TEXT NOT NULL, updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, input_path TEXT NOT NULL,
                input_sha256 TEXT, status TEXT NOT NULL DEFAULT 'pending', output_path TEXT,
                error_class TEXT, error_message TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL, UNIQUE(run_id, input_path)
            );
            CREATE TABLE IF NOT EXISTS artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL, kind TEXT NOT NULL,
                path TEXT NOT NULL, sha256 TEXT, created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS run_artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, kind TEXT NOT NULL,
                path TEXT NOT NULL, sha256 TEXT, created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, level TEXT NOT NULL,
                event TEXT NOT NULL, details_json TEXT NOT NULL, created_at REAL NOT NULL
            );
        """)
        with self.connection as db:
            db.execute("BEGIN IMMEDIATE")
            if "execution_owner" not in {row[1] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN execution_owner TEXT")

    def _read_run(self, run_id: str) -> tuple[sqlite3.Row, list[sqlite3.Row]]:
        run = self.connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not run:
            raise ValueError(f"Run ID not found in manifest: {run_id}")
        rows = self.connection.execute(
            "SELECT * FROM jobs WHERE run_id=? ORDER BY input_path", (run_id,),
        ).fetchall()
        return run, rows

    def _pending(self, row: sqlite3.Row) -> bool:
        return (row["status"] in (*self.ACTIVE_STATUSES, "pending", "failed", "needs-ocr")
                and (self._selected is None or row["input_path"] in self._selected))

    @staticmethod
    def failure_paths(db: sqlite3.Connection, run_id: str, rows: list[sqlite3.Row]) -> set[str]:
        """Include prior failures for an interrupted or parked selection. Check current status separately."""
        paths = {row["input_path"] for row in rows if row["status"] in {"failed", "needs-ocr"}}
        paths.update(value[0] for value in db.execute(
            "SELECT j.input_path FROM jobs j JOIN events e ON j.id=e.job_id "
            "WHERE j.run_id=? AND e.event IN ('failed','needs-ocr')", (run_id,),
        ))
        return paths

    def activate_resume(self, run_id: str, options: dict[str, Any]) -> None:
        """Validate files without a write lock, then claim exactly the inspected rows."""
        assert self._snapshot
        run, rows = self._snapshot
        previous = json.loads(run["options_json"])
        if "_route" in options:
            verify_route(previous.get("_route"), options["_route"], previous.get("provider", options["provider"]))
        if "folder" in options:
            self._validate_resume(run, rows, previous, options)
        with self.connection as db:
            db.execute("BEGIN IMMEDIATE")
            if self._read_run(run_id) != self._snapshot:
                raise ValueError("Run changed during preflight. Check the active worker and retry.")
            now = time.time()
            db.execute("UPDATE runs SET execution_owner=?,status='running',updated_at=? WHERE id=?",
                       (self.owner, now, run_id))
            db.executemany("UPDATE jobs SET status='pending', error_class=NULL, error_message=NULL, updated_at=? "
                           "WHERE id=?", [(now, row["id"]) for row in rows if self._pending(row)])
        self._owned_run = run_id
        self._snapshot = None

    def _validate_resume(self, run: sqlite3.Row, rows: list[sqlite3.Row], previous: dict[str, Any],
                         options: dict[str, Any]) -> None:
        if not previous.get("_route") or not rows:
            raise ValueError("Cannot verify the original run or producing route. Submit a new job.")
        # The GUI now sends "never", which enables skipping unless the
        # existing-subtitle policy itself forbids it. Compare an older "always"
        # run on those terms only when its skip behavior was already identical.
        # Keep the original manifest and all other resume checks intact.
        if (previous.get("_contract") and previous.get("overwrite_policy") == "always"
                and options["overwrite_policy"] == "never" and options["skip_existing"] is True
                and (previous.get("skip_existing") is True or (
                    previous.get("skip_existing") is False and previous.get("existing_subtitles") == "never-skip"
                ))):
            previous = {**previous, "overwrite_policy": "never", "skip_existing": True}
        keys = ("folder", "source_language", "target_language", "recursive", "track_choice",
                "preferred_languages", "overwrite_policy", "existing_subtitles", "context_memory")
        if any(previous.get(key) != options[key] for key in keys):
            raise ValueError("Folder, languages, track or output settings changed. Submit a new job.")
        if ("_retired_contract" in options and previous.get("_contract") != options["_contract"]
                and previous.get("_contract") in (None, options["_retired_contract"])):
            raise RetiredCheckpoint(RETIRED_NOTICE)
        if "_contract" in previous:
            if (previous["_contract"] != options["_contract"]
                    and previous["_contract"] not in options.get("_previous_credits", ())):
                raise ValueError("Translation settings changed. Submit a new job.")
            if previous["skip_existing"] != options["skip_existing"]:
                raise ValueError("Translation settings changed. Submit a new job.")
        elif run["status"] == "running" and not run["execution_owner"]:
            # 31c run IDs include the creator PID but no creation time.
            parts = run["id"].split("_")
            if len(parts) < 4 or not parts[2].isdigit() or execution.probe(int(parts[2]))[0] is not False:
                raise ValueError("Cannot verify the original folder worker. Close it or restart the computer, then retry.")
        if self._selected is not None:
            retryable = self.failure_paths(self.connection, run["id"], rows)
            if not self._selected <= retryable or not any(self._pending(row) for row in rows):
                raise ValueError("Select only files that failed or required OCR in this run.")
        elif ("selection" in previous and previous["selection"] != options["selection"]) or (
            "selection" not in previous and options["selection"] is not None
            and set(options["selection"]) != {row["input_path"] for row in rows}
        ):
            raise ValueError("Folder selection changed. Submit a new job.")
        folder = Path(options["folder"])
        for row in rows:
            if not self._pending(row):
                continue
            path = Path(row["input_path"])
            if not path.is_relative_to(folder) or not verified_file(path, row["input_sha256"]):
                raise ValueError("A run input changed or is missing. Check the files and submit a new job.")

    def start_run(self, options: dict[str, Any], resume_run: str | None = None, *,
                  preflight_resume: bool = False, owner: str | None = None,
                  selected: set[str] | None = None) -> str:
        now = time.time()
        self.owner = owner or self.owner or execution.identity()
        if resume_run:
            self._selected = selected
            self._snapshot = self._read_run(resume_run)
            if current_policy().enabled:
                for row in self._snapshot[1]:
                    current_policy().resolve(row["input_path"], label="manifest input")
            existing = self._snapshot[0]["execution_owner"]
            if existing and self._owned_run != resume_run and execution.alive(existing) is not False:
                raise ValueError("Run has an active or unverified worker. Close the original worker before retrying.")
            if not preflight_resume:
                self.activate_resume(resume_run, options)
            return resume_run
        base = time.strftime("%Y%m%d_%H%M%S") + f"_{os.getpid()}_{int(now * 1000) % 100000:05d}"
        run_id = base
        payload = json.dumps(redact_value(options, self.secrets), ensure_ascii=False, sort_keys=True)
        while not self.connection.execute(
            "INSERT INTO runs(id, created_at, options_json, status, updated_at, execution_owner) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(id) DO NOTHING",
            (run_id, now, payload, "running", now, self.owner),
        ).rowcount:
            run_id = f"{base}_{secrets.token_hex(4)}"
        self.connection.commit()
        self._owned_run = run_id
        return run_id

    def seed_jobs(self, run_id: str, paths: list[Path]) -> None:
        if current_policy().enabled:
            for path in paths:
                current_policy().resolve(path, label="discovered input")
        now = time.time()
        self.connection.executemany(
            "INSERT OR IGNORE INTO jobs(run_id,input_path,input_sha256,status,updated_at) VALUES(?,?,?,?,?)",
            [(run_id, str(path.resolve()), file_sha256(path), "pending", now) for path in paths],
        )
        self.connection.commit()

    def pending_paths(self, run_id: str) -> list[Path]:
        rows = self.connection.execute(
            "SELECT input_path FROM jobs WHERE run_id=? AND status='pending' ORDER BY input_path", (run_id,)
        ).fetchall()
        if self._snapshot:
            rows = [row for row in self._snapshot[1] if self._pending(row)]
        paths = [Path(row["input_path"]) for row in rows]
        if current_policy().enabled:
            for path in paths:
                current_policy().resolve(path, label="manifest input")
        return paths

    def claim(self, run_id: str, path: Path) -> int | None:
        self.connection.execute("BEGIN IMMEDIATE")
        row = self.connection.execute(
            "SELECT id FROM jobs WHERE run_id=? AND input_path=? AND status='pending' "
            "AND EXISTS (SELECT 1 FROM runs WHERE runs.id=jobs.run_id AND execution_owner=?)",
            (run_id, str(path.resolve()), self.owner)
        ).fetchone()
        if not row:
            self.connection.rollback()
            return None
        self.connection.execute(
            "UPDATE jobs SET status='scanning', attempts=attempts+1, updated_at=? WHERE id=?",
            (time.time(), row["id"]),
        )
        self.connection.commit()
        return int(row["id"])

    def update_job(self, job_id: int, status: str, output: Path | None = None, error: Exception | None = None) -> None:
        safe_error = redact_text(error, self.secrets) if error else None
        self.connection.execute(
            "UPDATE jobs SET status=?, output_path=?, error_class=?, error_message=?, updated_at=? WHERE id=?",
            (status, str(output) if output else None, type(error).__name__ if error else None, safe_error, time.time(), job_id),
        )
        self.connection.commit()

    def add_run_artifact(self, run_id: str, kind: str, path: Path, digest: str) -> None:
        self.connection.execute(
            "INSERT INTO run_artifacts(run_id,kind,path,sha256,created_at) VALUES(?,?,?,?,?)",
            (run_id, kind, str(path.absolute()), digest, time.time()),
        )
        self.connection.commit()

    def published_paths(self, run_id: str) -> dict[Path, Path]:
        """Keep an interrupted run's outputs and companions assigned to their original inputs."""
        return {Path(row["path"]): Path(row["input_path"]) for row in self.connection.execute(
            "SELECT a.path, j.input_path FROM jobs j JOIN artifacts a ON a.job_id=j.id "
            "WHERE j.run_id=? AND a.kind IN ('translated-output','failed-output','review','glossary')",
            (run_id,),
        )}

    def has_translation(self, job_id: int, path: Path, digest: str) -> bool:
        """Match both the recorded source and the completed output bytes."""
        return self.connection.execute(
            "SELECT 1 FROM artifacts a JOIN jobs prior ON prior.id=a.job_id "
            "JOIN jobs current ON current.id=? AND current.input_path=prior.input_path "
            "AND current.input_sha256=prior.input_sha256 "
            "WHERE a.kind='translated-output' AND a.path=? AND a.sha256=? LIMIT 1",
            (job_id, str(path.absolute()), digest),
        ).fetchone() is not None

    def add_artifact(self, job_id: int, kind: str, path: Path, digest: str | None = None) -> None:
        outer = self.connection.in_transaction
        self.connection.execute(
            "INSERT INTO artifacts(job_id,kind,path,sha256,created_at) VALUES(?,?,?,?,?)",
            (job_id, kind, str(path.absolute()), digest or (file_sha256(path) if path.exists() else None), time.time()),
        )
        if not outer:
            self.connection.commit()

    @contextmanager
    def attempt(self, job_id: int, trace: dict[str, Any], usage: ProviderUsage,
                valid_output: Callable[[Path, str], bool]) -> Iterator[publication.Result]:
        """Make the verified subtitle durable before optional exports or review."""
        run = publication.result()
        event_id: int | None = None

        def account() -> None:
            nonlocal event_id
            details = {**trace, "usage": usage.as_dict()}
            try:
                if event_id is None:
                    event_id = self.add_event(job_id, "info", "pipeline-trace", details)
                else:
                    with self.connection as db:
                        db.execute("UPDATE events SET details_json=? WHERE id=? AND job_id=?",
                                   (json.dumps(redact_value(details, self.secrets), ensure_ascii=False), event_id, job_id))
            except (sqlite3.Error, OSError):
                warning = "Folder usage could not be recorded. Check provider usage before retrying."
                if warning not in evidence.warnings:
                    evidence.warnings.append(warning)
                if warning not in run.warnings:
                    run.warnings.append(warning)

        def saved(kind: str, path: Path, digest: str) -> None:
            if kind not in {"translated-output", "failed-output", "review", "glossary"}:
                return
            if kind == "translated-output" and not valid_output(path, digest):
                evidence.paths.pop(kind)
                raise RuntimeError("completed output failed batch promotion QA")
            try:
                with self.connection as db:
                    if kind.endswith("-output"):
                        # The translator has already validated and published the exact bytes.
                        status = "failed" if kind == "failed-output" else "completed-with-warnings"
                        db.execute("UPDATE jobs SET status=?,output_path=?,updated_at=? WHERE id=?",
                                   (status, str(path), time.time(), job_id))
                    self.add_artifact(job_id, kind, path, digest)
                    if kind.endswith("-output"):
                        account()
            except (OSError, sqlite3.Error) as exc:
                evidence.warnings.append(f"Could not register {kind} ({type(exc).__name__}). Saved file at {path}")

        with publication.collect() as evidence:
            evidence.on_saved = saved
            try:
                yield evidence
            finally:
                if event_id is not None or usage.request_count or usage.retry_count or evidence.paths:
                    account()

    def add_event(self, job_id: int | None, level: str, event: str, details: dict[str, Any] | None = None) -> int | None:
        outer = self.connection.in_transaction
        entry = self.connection.execute(
            "INSERT INTO events(job_id,level,event,details_json,created_at) VALUES(?,?,?,?,?)",
            (job_id, level, event, json.dumps(redact_value(details or {}, self.secrets), ensure_ascii=False), time.time()),
        )
        if not outer:
            self.connection.commit()
        return entry.lastrowid

    def abort_preflight(self, run_id: str, *, resumed: bool = False) -> None:
        if resumed:
            self.connection.rollback()
            return
        with self.connection:
            self.connection.execute("UPDATE runs SET status='aborted', updated_at=? WHERE id=?", (time.time(), run_id))
            self.connection.execute(
                "INSERT INTO events(job_id,level,event,details_json,created_at) VALUES(NULL,?,?,?,?)",
                ("warning", "preflight-aborted", json.dumps({"run_id": run_id}), time.time()),
            )

    def finish_run(self, run_id: str) -> None:
        hard_failures = self.connection.execute(
            "SELECT COUNT(*) FROM jobs WHERE run_id=? AND status NOT IN "
            "('completed','completed-with-warnings','skipped-existing')",
            (run_id,),
        ).fetchone()[0]
        warnings = self.connection.execute(
            "SELECT COUNT(*) FROM jobs WHERE run_id=? AND status='completed-with-warnings'",
            (run_id,),
        ).fetchone()[0]
        status = (
            "completed-with-errors" if hard_failures
            else "completed-with-warnings" if warnings
            else "completed"
        )
        self.connection.execute("UPDATE runs SET status=?, updated_at=? WHERE id=?", (status, time.time(), run_id))
        self.connection.commit()

    def close(self) -> None:
        try:
            if self._owned_run:
                with self.connection as db:
                    db.execute("UPDATE runs SET execution_owner=NULL WHERE id=? AND execution_owner=?",
                               (self._owned_run, self.owner))
                self._owned_run = None
        finally:
            self.connection.close()

    def __enter__(self) -> "BatchManifest":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def __del__(self) -> None:
        connection = getattr(self, "connection", None)
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass
