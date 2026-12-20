"""Atomic, recoverable storage for portable Nyx project directories."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import closing, contextmanager, nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator, Mapping

from nyx_ai_translator.providers.routing import normalize_provider_alias
from nyx_ai_translator.storage import leases, publication

from .contracts import PROJECT_SCHEMA_VERSION, ProjectDefaults, ProjectManifest
from nyx_ai_translator.diagnostics import record_event


PROJECT_SUFFIX = ".nyx-project"
_SAFE_NAME = re.compile(r"^[^<>:\"/\\|?*\x00-\x1f]+$")
_CREDENTIAL_KEYS = frozenset({"api_key", "apikey", "token", "secret", "password", "authorization"})
_PROCESS_LOCKS: dict[str, threading.RLock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()


class ProjectError(ValueError):
    """A safe user-facing project error."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _contains_secret_key(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key).casefold() in _CREDENTIAL_KEYS or _contains_secret_key(item):
                return True
    elif isinstance(value, (list, tuple)):
        return any(_contains_secret_key(item) for item in value)
    return False


def _validate_name(name: str) -> str:
    value = name.strip()
    if (
        not value
        or value in {".", ".."}
        or not _SAFE_NAME.fullmatch(value)
        or value.endswith((".", " "))
        or len(value) > 120
    ):
        raise ProjectError("project name contains unsafe or unsupported characters")
    return value


def _project_path(parent: Path, name: str) -> Path:
    return parent.expanduser().resolve() / f"{_validate_name(name)}{PROJECT_SUFFIX}"


def _lock_for(path: Path) -> threading.RLock:
    key = os.path.normcase(str(path.resolve()))
    with _PROCESS_LOCKS_GUARD:
        return _PROCESS_LOCKS.setdefault(key, threading.RLock())


class ProjectStore:
    """Owns one explicit local ``*.nyx-project`` directory."""

    def __init__(self, path: Path) -> None:
        raw = path.expanduser()
        if raw.suffix.casefold() != PROJECT_SUFFIX:
            raise ProjectError(f"project directory must end with {PROJECT_SUFFIX}")
        self.path = raw.resolve()
        self.manifest_path = self.path / "project.json"
        self.glossary_path = self.path / "glossary.json"
        self.memory_path = self.path / "translation-memory.sqlite3"
        self.history_path = self.path / "project-history.sqlite3"
        self.benchmarks_path = self.path / "benchmarks.sqlite3"
        self._lock = _lock_for(self.path)
        self._preview = False
        self._editing = False

    @classmethod
    def create(
        cls,
        parent: Path,
        name: str,
        *,
        kind: str = "series",
        season: str = "",
        defaults: ProjectDefaults | None = None,
        notes: str = "",
    ) -> "ProjectStore":
        path = _project_path(parent, name)
        if path.exists():
            raise ProjectError("a project with that name already exists")
        path.mkdir(parents=True)
        store = cls(path)
        timestamp = _now()
        manifest = ProjectManifest(
            project_id=str(uuid.uuid4()),
            name=_validate_name(name),
            kind=kind,
            season=season.strip(),
            defaults=defaults or ProjectDefaults(),
            notes=notes,
            created_at=timestamp,
            updated_at=timestamp,
        )
        try:
            for directory in ("exports", "reports"):
                (path / directory).mkdir()
            store._atomic_json(store.glossary_path, {"schema_version": 1, "entries": []})
            store._atomic_json(store.manifest_path, manifest.as_dict())
            store._initialize_databases()
        except Exception:
            shutil.rmtree(path, ignore_errors=True)
            raise
        record_event(
            "project",
            "project.created",
            stage="project",
            status="completed",
            operation="create",
            state=manifest.status,
        )
        return store

    @classmethod
    def open(cls, path: Path, *, preview: bool = False) -> "ProjectStore":
        store = cls(path)
        if not store.path.is_dir():
            raise ProjectError("project directory does not exist")
        if preview:
            store._preview = True
            store.load()
            return store
        store.recover_stale_lock()
        store.load()
        store._initialize_databases()
        return store

    def recover_stale_lock(self, *, max_age_seconds: float = 300.0) -> bool:
        with self._lock:
            lock_path = self.path / ".nyx.lock"
            if self._editing or not lock_path.exists():
                return False
            try:
                with leases.lease(self.path, exclusive=True, wait=False):
                    try:
                        payload = json.loads(lock_path.read_text(encoding="utf-8"))
                        age = time.time() - float(payload.get("time", 0))
                    except (OSError, AttributeError, TypeError, ValueError):
                        age = max_age_seconds + 1
                    if age <= max_age_seconds:
                        return False
                    lock_path.unlink(missing_ok=True)
                    return True
            except leases.Busy:
                return False  # Another process is editing. Do not touch its diagnostic.

    @contextmanager
    def edit_lock(self, *, timeout: float = 5.0) -> Iterator[None]:
        busy = "project is busy; try again after the current edit finishes"
        if not self._lock.acquire(timeout=timeout):
            raise ProjectError(busy)
        try:
            # Nested saves and recovery share the outer edit. The lease is keyed
            # by directory, so replacing a JSON file cannot change the lock.
            if self._editing:
                yield
                return
            with leases.lease(self.path, exclusive=True, wait=False):
                lock_path = self.path / ".nyx.lock"
                marker = json.dumps({"pid": os.getpid(), "time": time.time()}).encode()
                try:
                    with lock_path.open("xb") as handle:
                        handle.write(marker)
                except FileExistsError:
                    # Replace stale diagnostics without following a link or unlinking first.
                    self._replace_bytes(lock_path, marker)
                self._editing = True
                try:
                    yield
                finally:
                    self._editing = False
                    lock_path.unlink(missing_ok=True)
        except leases.Busy as exc:
            raise ProjectError(busy) from exc
        finally:
            self._lock.release()

    @staticmethod
    def _replace_bytes(path: Path, data: bytes) -> None:
        temporary = path.with_suffix(path.suffix + f".{uuid.uuid4().hex}.tmp")
        handle = temporary.open("xb")
        try:
            with handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _atomic_json(self, path: Path, payload: Mapping[str, Any], *, rotate: bool = True) -> None:
        if _contains_secret_key(payload):
            raise ProjectError("credentials and secrets cannot be stored in a project")
        encoded = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if rotate and path.exists():
            self._replace_bytes(path.with_suffix(path.suffix + ".bak"), path.read_bytes())
        self._replace_bytes(path, encoded.encode("utf-8"))

    def _validate_backup(self, path: Path, value: dict[str, Any]) -> None:
        if path == self.manifest_path:
            ProjectManifest.from_mapping(value)
        elif path == self.glossary_path:
            from .terminology import GlossaryEntry
            rows = value.get("entries")
            if value.get("schema_version", 1) != 1 or not isinstance(rows, list):
                raise ProjectError("Invalid glossary backup")
            for row in rows:
                if not isinstance(row, dict):
                    raise ProjectError("Invalid glossary backup row")
                GlossaryEntry.from_mapping(row)
        else:
            from .cast import normalize_sheet
            normalize_sheet(value)

    def _read_json_recoverable(self, path: Path) -> dict[str, Any]:
        def read(source: Path) -> dict[str, Any]:
            try:
                value = json.loads(source.read_text(encoding="utf-8-sig"))
            except FileNotFoundError:
                raise
            except OSError as exc:
                raise ProjectError(f"Cannot read {source.name}. Check access and try again.") from exc
            if not isinstance(value, dict):
                raise ProjectError(f"{source.name} must contain a JSON object")
            return value

        try:
            return read(path)
        except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
            pass
        # Another editor may have repaired or updated the primary while we waited.
        with nullcontext() if self._preview else self.edit_lock():
            try:
                return read(path)
            except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
                pass
            try:
                value = read(path.with_suffix(path.suffix + ".bak"))
                self._validate_backup(path, value)
            except (OSError, ValueError, TypeError, AttributeError, OverflowError) as exc:
                raise ProjectError(f"{path.name} is missing or corrupted and no valid backup exists") from exc
            if not self._preview:
                self._atomic_json(path, value, rotate=False)
            return value

    def load(self) -> ProjectManifest:
        with self._lock:
            payload = self._read_json_recoverable(self.manifest_path)
            try:
                return ProjectManifest.from_mapping(payload)
            except (TypeError, ValueError) as exc:
                raise ProjectError(str(exc)) from exc

    def _save_locked(self, manifest: ProjectManifest) -> ProjectManifest:
        updated = replace(manifest, updated_at=_now())
        self._atomic_json(self.manifest_path, updated.as_dict())
        return updated

    def save(self, manifest: ProjectManifest) -> ProjectManifest:
        with self.edit_lock():
            if manifest.project_id != self.load().project_id:
                raise ProjectError("project identity cannot be changed")
            return self._save_locked(manifest)

    def update(self, changes: Mapping[str, Any]) -> ProjectManifest:
        forbidden = {"project_id", "schema_version", "created_at"}
        if forbidden.intersection(changes):
            raise ProjectError("immutable project metadata cannot be changed")
        if _contains_secret_key(changes):
            raise ProjectError("credentials and secrets cannot be stored in a project")
        with self.edit_lock():
            payload = self.load().as_dict()
            payload.update(dict(changes))
            try:
                updated = ProjectManifest.from_mapping(payload)
            except (TypeError, ValueError) as exc:
                raise ProjectError(str(exc)) from exc
            return self._save_locked(updated)

    def set_comparison_provider(self, route: str) -> ProjectDefaults:
        provider = normalize_provider_alias(route)
        with self.edit_lock():
            current = self.load()
            previous = current.defaults
            model = previous.model if normalize_provider_alias(previous.provider) == provider else None
            defaults = replace(previous, provider=provider, model=model)
            return self._save_locked(replace(current, defaults=defaults)).defaults

    def archive(self, archived: bool = True) -> ProjectManifest:
        manifest = self.update({
            "status": "archived" if archived else "active",
            "archived_at": _now() if archived else None,
            "deleted_at": None,
        })
        record_event(
            "project",
            "project.lifecycle.completed",
            stage="project",
            status="completed",
            operation="archive" if archived else "restore",
            state=manifest.status,
        )
        return manifest

    def mark_deleted(self) -> ProjectManifest:
        """Delete only project metadata logically; never remove media or outputs."""
        manifest = self.update({"status": "deleted", "deleted_at": _now()})
        record_event(
            "project",
            "project.lifecycle.completed",
            stage="project",
            status="completed",
            operation="delete",
            state=manifest.status,
        )
        return manifest

    def duplicate(self, parent: Path, name: str) -> "ProjectStore":
        target = _project_path(parent, name)
        if target.exists():
            raise ProjectError("duplicate project destination already exists")
        with self.edit_lock():
            shutil.copytree(self.path, target, ignore=shutil.ignore_patterns(".nyx.lock", "*.tmp"))
        duplicate = ProjectStore.open(target)
        manifest = duplicate.load()
        timestamp = _now()
        duplicate._atomic_json(
            duplicate.manifest_path,
            replace(
                manifest,
                project_id=str(uuid.uuid4()),
                name=_validate_name(name),
                status="active",
                archived_at=None,
                deleted_at=None,
                created_at=timestamp,
                updated_at=timestamp,
            ).as_dict(),
        )
        record_event(
            "project",
            "project.lifecycle.completed",
            stage="project",
            status="completed",
            operation="duplicate",
            state="active",
        )
        return duplicate

    def relocate(self, destination_parent: Path) -> "ProjectStore":
        target = destination_parent.expanduser().resolve() / self.path.name
        if target.exists():
            raise ProjectError("project relocation destination already exists")
        with self.edit_lock():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(self.path), str(target))
        record_event(
            "project",
            "project.lifecycle.completed",
            stage="project",
            status="completed",
            operation="relocate",
            state="active",
        )
        return ProjectStore.open(target)

    def bind_job_payload(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Apply project defaults only where a job did not supply an explicit value."""
        result = dict(payload)
        manifest = self.load()
        defaults = manifest.defaults.as_dict()
        provider = str(result.get("provider", defaults["provider"]))
        if normalize_provider_alias(provider) != normalize_provider_alias(manifest.defaults.provider):
            defaults.pop("model", None)
        for key, value in defaults.items():
            result.setdefault(key, value)
        result["project_path"] = str(self.path)
        result.setdefault("show_name", manifest.name)
        result.setdefault("glossary", str(self.glossary_path))
        result.setdefault("translation_memory", str(self.memory_path))
        result.setdefault("artifact_directory", str(self.path / "reports"))
        return result

    def _initialize_databases(self) -> None:
        with closing(sqlite3.connect(self.memory_path)) as db:
            db.executescript("""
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
                CREATE INDEX IF NOT EXISTS tm_lookup ON translations(
                    source_language,target_language,source_normalized,context_hash,status
                );
            """)
            db.commit()
        with closing(sqlite3.connect(self.history_path)) as db:
            db.executescript("""
                    CREATE TABLE IF NOT EXISTS project_schema(version INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS jobs(
                        job_id TEXT PRIMARY KEY, input_path TEXT NOT NULL,
                        source_fingerprint TEXT NOT NULL, output_path TEXT,
                        provider TEXT NOT NULL, model TEXT, state TEXT NOT NULL,
                        qa_json TEXT NOT NULL DEFAULT '{}',
                        usage_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS consistency_findings(
                        id TEXT PRIMARY KEY, rule TEXT NOT NULL,
                        source_path TEXT NOT NULL, output_path TEXT NOT NULL,
                        cue_id TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
                        source_text TEXT NOT NULL, target_text TEXT NOT NULL,
                        expected TEXT NOT NULL, alternatives_json TEXT NOT NULL,
                        confidence REAL NOT NULL, status TEXT NOT NULL,
                        resolution TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                    );
                """)
            if db.execute("SELECT COUNT(*) FROM project_schema").fetchone()[0] == 0:
                db.execute("INSERT INTO project_schema(version) VALUES (?)", (PROJECT_SCHEMA_VERSION,))
            db.commit()
        with closing(sqlite3.connect(self.benchmarks_path)) as db:
            db.executescript("""
                    CREATE TABLE IF NOT EXISTS comparisons(
                        id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
                        sample_json TEXT NOT NULL, routes_json TEXT NOT NULL,
                        estimated_requests INTEGER NOT NULL, status TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS comparison_results(
                        comparison_id TEXT NOT NULL, route TEXT NOT NULL,
                        job_id TEXT, output_path TEXT, status TEXT NOT NULL,
                        elapsed_seconds REAL, requests INTEGER, tokens INTEGER,
                        cost REAL, qa_json TEXT NOT NULL DEFAULT '{}',
                        rating INTEGER, error TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY(comparison_id, route)
                    );
                """)
            db.commit()

    @staticmethod
    def source_fingerprint(path: Path) -> str:
        hasher = hashlib.sha256()
        if path.is_dir():
            for child in sorted(
                (item for item in path.rglob("*") if item.is_file()),
                key=lambda item: item.relative_to(path).as_posix().casefold(),
            ):
                stat = child.stat()
                relative = child.relative_to(path).as_posix()
                hasher.update(relative.encode("utf-8", errors="surrogatepass"))
                hasher.update(f"\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode())
            return hasher.hexdigest()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
        return hasher.hexdigest()

    def record_job(
        self,
        *,
        job_id: str,
        input_path: Path,
        provider: str,
        model: str | None,
        state: str,
        output_path: Path | None = None,
        qa: Mapping[str, Any] | None = None,
        usage: Mapping[str, Any] | None = None,
    ) -> None:
        timestamp = _now()
        with closing(sqlite3.connect(self.history_path)) as db:
            db.execute(
                """INSERT INTO jobs(
                    job_id,input_path,source_fingerprint,output_path,provider,model,
                    state,qa_json,usage_json,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id) DO UPDATE SET
                    output_path=excluded.output_path,state=excluded.state,
                    qa_json=excluded.qa_json,usage_json=excluded.usage_json,
                    updated_at=excluded.updated_at""",
                (
                    job_id, str(input_path.resolve()), self.source_fingerprint(input_path),
                    str(output_path.resolve()) if output_path else None,
                    provider, model, state,
                    json.dumps(dict(qa or {}), ensure_ascii=False),
                    json.dumps(dict(usage or {}), ensure_ascii=False),
                    timestamp, timestamp,
                ),
            )
            db.commit()
        record_event(
            "project",
            "project.job.recorded",
            stage="project-history",
            status="completed",
            provider=provider,
            model=model or "",
            state=state,
        )

    def jobs(self) -> list[dict[str, Any]]:
        with closing(sqlite3.connect(self.history_path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT * FROM jobs ORDER BY created_at DESC").fetchall()
        return [
            {
                **dict(row),
                "qa": json.loads(row["qa_json"]),
                "usage": json.loads(row["usage_json"]),
            }
            for row in rows
        ]

    def doctor(self) -> dict[str, Any]:
        issues: list[str] = []
        try:
            manifest = self.load()
        except ProjectError as exc:
            return {"status": "failed", "issues": [str(exc)]}
        required = [self.glossary_path, self.memory_path, self.history_path, self.benchmarks_path]
        for path in required:
            if not path.exists():
                issues.append(f"missing {path.name}")
        if _contains_secret_key(manifest.as_dict()):
            issues.append("project contains a forbidden credential field")
        for database in (self.memory_path, self.history_path, self.benchmarks_path):
            if database.exists():
                try:
                    with closing(sqlite3.connect(database)) as db:
                        result = db.execute("PRAGMA integrity_check").fetchone()
                    if not result or result[0] != "ok":
                        issues.append(f"{database.name} failed integrity check")
                except sqlite3.DatabaseError:
                    issues.append(f"{database.name} is not a valid SQLite database")
        return {
            "status": "ok" if not issues else "warning",
            "project_id": manifest.project_id,
            "schema_version": manifest.schema_version,
            "issues": issues,
        }

    def diagnostic_snapshot(self) -> dict[str, Any]:
        manifest = self.load()
        glossary = self._read_json_recoverable(self.glossary_path)
        with closing(sqlite3.connect(self.memory_path)) as db:
            memory_count = int(db.execute("SELECT COUNT(*) FROM translations").fetchone()[0])
        with closing(sqlite3.connect(self.history_path)) as db:
            job_count = int(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])
            finding_count = int(
                db.execute("SELECT COUNT(*) FROM consistency_findings").fetchone()[0]
            )
        with closing(sqlite3.connect(self.benchmarks_path)) as db:
            comparison_count = int(
                db.execute("SELECT COUNT(*) FROM comparisons").fetchone()[0]
            )
        return {
            "schema_version": manifest.schema_version,
            "project_id": manifest.project_id,
            "status": manifest.status,
            "kind": manifest.kind,
            "doctor": self.doctor(),
            "counts": {
                "glossary_entries": len(glossary.get("entries") or []),
                "memory_entries": memory_count,
                "jobs": job_count,
                "consistency_findings": finding_count,
                "comparisons": comparison_count,
            },
            "privacy": {
                "credentials_included": False,
                "subtitle_text_included": False,
                "media_paths_included": False,
            },
        }

    def export_diagnostics(self, path: Path) -> Path:
        if path.suffix.casefold() != ".json":
            raise ProjectError("project diagnostic export must end in .json")
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(self.diagnostic_snapshot(), ensure_ascii=False, indent=2)
        publication.publish(data.encode("utf-8-sig"), [path])
        record_event(
            "project",
            "project.diagnostics.exported",
            stage="project",
            status="completed",
            operation="diagnostic-export",
            output_count=1,
        )
        return path.resolve()
