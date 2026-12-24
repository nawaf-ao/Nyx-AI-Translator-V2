"""Cross-process durable job orchestration for the agent interfaces."""

from __future__ import annotations

from functools import cached_property
import hashlib
import json
import os
import secrets
import sqlite3
# Worker launch uses a fixed interpreter/module argv and never a user shell.
import subprocess  # nosec B404
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from nyx_ai_translator import core
from nyx_ai_translator.agent.security import AGENT_ALLOWED_ROOTS_ENV, current_policy, in_agent_request
from nyx_ai_translator.gui.contracts import GuiJobSpec, JobState, TERMINAL_JOB_STATES
from nyx_ai_translator.gui.jobs import GuiJobService, HistoricalJob, JobRecord, StaleJob
from nyx_ai_translator.pipeline import execution
from nyx_ai_translator.providers.routing import normalize_provider_alias


AGENT_JOB_EVENT_LIMIT = 100
AGENT_JOB_RESULT_LIMIT = 100
AGENT_WAIT_MAX_SECONDS = 30.0
AGENT_REPORT_MAX_BYTES = 1_048_576

WorkerLauncher = Callable[[Path, str], int | None]


def default_agent_job_db() -> Path:
    return core.config_dir() / "agent-jobs.sqlite3"


def _fingerprint(spec: GuiJobSpec, parent: str | None = None) -> str:
    if spec.rtl_inline_style_cleanup == "keep":
        spec = replace(spec, rtl_inline_style_cleanup="off")
    payload = spec.durable_dict()
    encoded = json.dumps(
        {"retry_of": parent, "spec": payload} if parent else payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def launch_agent_worker(db_path: Path, job_id: str, *, token: str | None = None) -> int:
    """Launch one detached local worker without a shell or listening socket."""
    command = [
        sys.executable,
        "-m",
        "nyx_ai_translator.agent.worker",
        "--db",
        str(db_path),
        "--job-id",
        job_id,
    ]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    policy = current_policy()
    if policy.enabled:
        kwargs["env"] = {**os.environ, AGENT_ALLOWED_ROOTS_ENV: os.pathsep.join(map(str, policy.allowed_roots))}
    if token:
        kwargs.setdefault("env", os.environ.copy())["NYX_WORKER_TOKEN"] = token
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.CREATE_NO_WINDOW
            | subprocess.DETACHED_PROCESS
        )
    else:
        kwargs["start_new_session"] = True
    # The executable/module and flag structure are fixed; values are argv data.
    process = subprocess.Popen(  # nosec B603
        command,
        **kwargs,
    )
    return process.pid


def bounded_job_public(job: JobRecord | HistoricalJob) -> dict[str, Any]:
    if isinstance(job, HistoricalJob):
        return job.public()
    public = job.public()
    events = public.get("events") or []
    batch_results = public.get("batch_results") or []
    public["events"] = events[-AGENT_JOB_EVENT_LIMIT:]
    public["events_truncated"] = len(events) > AGENT_JOB_EVENT_LIMIT
    public["batch_results"] = batch_results[-AGENT_JOB_RESULT_LIMIT:]
    public["batch_results_truncated"] = len(batch_results) > AGENT_JOB_RESULT_LIMIT
    # Bound strings once in AgentService, after redaction and allowed-root checks.
    return public


class AgentJobManager:
    """Persist idempotency and control jobs that execute in detached workers."""

    def __init__(
        self,
        *,
        db_path: Path | None = None,
        config_loader: Callable[[], dict[str, Any]] = core.load_config,
        translator: Callable[..., Path] = core.translate_input_file,
        folder_translator: Callable[..., list[Any]] = core.translate_folder,
        worker_launcher: WorkerLauncher = launch_agent_worker,
        agent_exchange_db_path: Path | None = None,
    ) -> None:
        self.db_path = (db_path or default_agent_job_db()).expanduser().resolve()
        self.agent_exchange_db_path = (
            agent_exchange_db_path
            or (core.config_dir() / "agent-assisted.sqlite3")
        ).expanduser().resolve()
        self._worker_launcher = worker_launcher
        self._config_loader = config_loader
        self._translator = translator
        self._folder_translator = folder_translator
        # Direct startup still maintains history. Requests inspect ownership first.
        if not in_agent_request():
            _ = self._jobs, self._db

    @cached_property
    def _jobs(self) -> GuiJobService:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        return GuiJobService(
            self._config_loader,
            self._translator,
            db_path=self.db_path,
            agent_exchange_db_path=self.agent_exchange_db_path,
            folder_translator=self._folder_translator,
            recover_interrupted=False,
        )

    @cached_property
    def _db(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        db = self._jobs._db
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_idempotency (
                idempotency_key TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                job_id TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_workers (
                job_id TEXT PRIMARY KEY,
                pid INTEGER,
                launched_at REAL NOT NULL
            )
            """
        )
        # Keep ambiguous keys for the retention period and while a worker might still be live.
        cutoff = time.time() - 90 * 86400
        for key, pid in db.execute(
            "SELECT job_id,pid FROM agent_workers WHERE job_id NOT IN (SELECT id FROM gui_jobs) AND launched_at < ?",
            (cutoff,),
        ).fetchall():
            if not pid or (type(pid) is int and execution.probe(pid)[0] is False):
                db.execute("DELETE FROM agent_workers WHERE job_id=? AND pid IS ? AND launched_at < ? "
                           "AND job_id NOT IN (SELECT id FROM gui_jobs)", (key, pid, cutoff))
        db.execute("DELETE FROM agent_idempotency WHERE job_id NOT IN (SELECT id FROM gui_jobs) "
                   "AND job_id NOT IN (SELECT job_id FROM agent_workers) AND created_at < ?", (cutoff,))
        db.commit()
        return db

    def close(self) -> None:
        if "_jobs" in self.__dict__:
            self._jobs.shutdown()

    def __enter__(self) -> "AgentJobManager":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def _reserve(self, spec: GuiJobSpec, idempotency_key: str | None, *,
                 parent: str | None = None, legacy: dict[str, Any] | None = None) -> tuple[str, bool]:
        """Caller holds BEGIN IMMEDIATE through the queued job insert."""
        job_id = f"job-{secrets.token_urlsafe(12)}"
        if idempotency_key is None:
            return job_id, False
        fingerprint = _fingerprint(spec, parent)
        existing = self._db.execute(
            "SELECT fingerprint,job_id FROM agent_idempotency WHERE idempotency_key=?", (idempotency_key,),
        ).fetchone()
        if existing:
            saved = existing[0].removeprefix("v2:")
            if saved != fingerprint:
                # Pre-preset requests materialized omitted controls as Balanced.
                # Older clients also fingerprinted input_mode before auto detection.
                if not parent and legacy:
                    old = GuiJobSpec.from_mapping(legacy)
                    candidates = [spec, old, replace(old, input_mode=spec.input_mode)]
                    # Before Remove became the default, omission materialized as off.
                    # New keys distinguish an explicit off from an omitted choice.
                    if saved == existing[0] and "rtl_inline_style_cleanup" not in legacy:
                        candidates = [replace(item, rtl_inline_style_cleanup="off") for item in candidates]
                    if any(saved == _fingerprint(item) for item in candidates):
                        return str(existing[1]), True
                raise ValueError("idempotency key was already used with a different translation request")
            return str(existing[1]), True
        self._db.execute(
            "INSERT INTO agent_idempotency(idempotency_key,fingerprint,job_id,created_at) VALUES (?,?,?,?)",
            (idempotency_key, "v2:" + fingerprint, job_id, time.time()),
        )
        return job_id, False

    def _launch(self, job: JobRecord, *, register: bool = False) -> None:
        launch = job._owner
        assert launch
        token = json.loads(launch)["token"]
        try:
            if register:
                self._jobs.register(job)
            pid: int | None
            if self._worker_launcher is launch_agent_worker:
                pid = launch_agent_worker(self.db_path, job.id, token=token)
            else:
                pid = self._worker_launcher(self.db_path, job.id)
        except Exception as exc:
            current = self._jobs.refresh(job.id)
            if current and current._owner == launch and current._stored_spec == job._stored_spec:
                current.error = f"Agent worker launch failed ({type(exc).__name__}). Check the installation and retry."
                self._jobs._update(current, JobState.FAILED, current.error)
            raise
        # A fast child may already own, finish or park the job. Never replace its identity.
        owner = execution.identity(launch=True, pid=pid, token=token) if pid else None
        with self._db:
            changed = self._db.execute(
                "UPDATE gui_jobs SET execution_owner=? WHERE id=? AND execution_owner=? AND spec_json=? "
                "AND state IN ('queued','paused','stopping')", (owner, job.id, launch, job._stored_spec),
            )
            if changed.rowcount:
                self._db.execute("INSERT OR REPLACE INTO agent_workers VALUES (?,?,?)", (job.id, pid, time.time()))

    @staticmethod
    def _pid_alive(pid: int | None) -> bool | None:
        return execution.probe(pid)[0] if pid else False

    def _recover_if_orphaned(self, job: JobRecord) -> JobRecord:
        if job.state in TERMINAL_JOB_STATES or job.state == JobState.WAITING_AGENT:
            return job
        if job._owner:
            live = execution.alive(job._owner)
        else:
            worker = self._db.execute("SELECT pid FROM agent_workers WHERE job_id=?", (job.id,)).fetchone()
            if not worker and time.time() - job.created_at < 30:
                return job  # compatibility with legacy launchers only
            live = self._pid_alive(worker[0] if worker else None)
        if live is None:
            job.message = execution.UNKNOWN
        if live is not False:
            return job
        if job.spec.estimate_only:
            return self._jobs.interrupt_estimate(job.id, recovery=True, expected=job)
        try:
            if self._jobs.park_interrupted_exchange(job):
                return job
            self._jobs.recover_interrupted(job, "Recovered after agent worker interruption.")
        except StaleJob:
            fresh = self._jobs.refresh(job.id)
            if fresh is None:
                raise
            return fresh
        return job

    def start(
        self, payload: dict[str, Any], *, idempotency_key: str | None, retry_of: JobRecord | None = None,
        selected_retry: bool = False,
    ) -> tuple[JobRecord, bool]:
        spec = GuiJobSpec.from_mapping(payload) if retry_of else GuiJobSpec.from_request(payload)
        current_policy().check_job(spec.as_dict())
        spec.validate_durable_estimate()
        job = self._jobs.prepare(spec, retry_of=retry_of, selected_retry=selected_retry)
        # Fingerprint the requested selection. Verify potentially large inputs outside the write lock.
        requested = job.spec
        refusal = None
        if retry_of:
            try:
                job.spec = self._jobs.checked_retry_spec(retry_of, requested, explicit=selected_retry)
            except ValueError as exc:
                if idempotency_key is None:
                    raise
                refusal = exc  # A replay can still return an existing job without running anything.
        db = self._db
        with self._jobs._lock, db:
            db.execute("BEGIN IMMEDIATE")
            if refusal and not db.execute("SELECT 1 FROM agent_idempotency WHERE idempotency_key=?",
                                          (idempotency_key,)).fetchone():
                raise refusal
            job.id, reused = self._reserve(requested, idempotency_key,
                                            parent=retry_of.id if retry_of else None, legacy=payload)
            if not reused:
                self._jobs.insert(job, launch=True)
        if reused:
            existing = self._jobs.refresh(job.id)
            if existing is None:
                raise ValueError("The idempotency key has no usable job history. Check prior outputs and provider "
                                 "usage before deliberately submitting with a new key.")
            current_policy().intersect(existing._agent_policy).check_job(
                existing.spec.as_dict(), run_id=self._jobs._folder_run_id(existing))
            return self._recover_if_orphaned(existing), True
        self._launch(job, register=True)
        return job, False

    def get(self, job_id: str) -> JobRecord | HistoricalJob:
        job = self._jobs.lookup(job_id, refresh=True)
        if job is None:
            raise ValueError("job not found")
        if isinstance(job, HistoricalJob):
            current_policy().resolve(job.input_path, label="stored job input path")
            return job
        policy = current_policy().intersect(job._agent_policy)
        if policy.enabled:
            if job.state in TERMINAL_JOB_STATES:
                policy.resolve(job.spec.input_path, label="stored job input path")
            else:
                policy.check_job(job.spec.as_dict(), run_id=self._jobs._folder_run_id(job))
        return self._recover_if_orphaned(job)

    def wake_agent_assisted(self, job_id: str) -> bool:
        """Only a parked job with a committed answer can win the launch claim."""
        job = self._jobs.refresh(job_id)
        if job is None:
            raise ValueError("job not found")
        policy = current_policy().intersect(job._agent_policy)
        policy.check_job(job.spec.as_dict(), run_id=self._jobs._folder_run_id(job))
        if job.spec.estimate_only or job.state in TERMINAL_JOB_STATES:
            return False
        if normalize_provider_alias(job.dispatch_provider) != "agent_assisted":
            raise ValueError("job is not using the Agent-assisted provider")
        if job.state != JobState.WAITING_AGENT:
            job = self._recover_if_orphaned(job)
        if job.state != JobState.WAITING_AGENT or not self._jobs.resume_submitted(job):
            return False
        with policy.active():
            self._launch(job)
        return True

    def wait(self, job_id: str, timeout_seconds: float) -> JobRecord | HistoricalJob:
        timeout = float(timeout_seconds)
        if not 0 <= timeout <= AGENT_WAIT_MAX_SECONDS:
            raise ValueError(
                f"wait timeout must be between 0 and {AGENT_WAIT_MAX_SECONDS:g} seconds"
            )
        deadline = time.monotonic() + timeout
        while True:
            job = self.get(job_id)
            if isinstance(job, HistoricalJob) or job.state in TERMINAL_JOB_STATES or time.monotonic() >= deadline:
                return job
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))

    def pause(self, job_id: str) -> JobRecord:
        self.get(job_id)
        return self._jobs.pause(job_id)

    def continue_job(self, job_id: str) -> JobRecord:
        job = self.get(job_id)
        if isinstance(job, JobRecord) and job.state == JobState.WAITING_AGENT:
            if not self.wake_agent_assisted(job_id):
                raise ValueError("Submit the pending agent batch before continuing.")
            return self._jobs._controllable(job_id)
        return self._jobs.continue_job(job_id)

    def cancel(self, job_id: str) -> JobRecord:
        self.get(job_id)
        return self._jobs.stop(job_id)

    def retry(
        self,
        job_id: str,
        *,
        idempotency_key: str | None,
        selected_inputs: list[str] | None = None,
    ) -> tuple[JobRecord, bool]:
        original = self.get(job_id)
        if isinstance(original, HistoricalJob):
            raise ValueError(original.public()["message"])
        payload = self._jobs.retry_payload(original, selected_inputs)
        return self.start(payload, idempotency_key=idempotency_key, retry_of=original,
                          selected_retry=selected_inputs is not None)

    @staticmethod
    def artifact_paths(job: JobRecord | HistoricalJob) -> dict[str, Path]:
        paths: dict[str, Path] = {}
        if job.output_path is not None:
            paths["output"] = job.output_path
        if job.report_path is not None:
            paths["report"] = job.report_path
        seen = {path.resolve() for path in paths.values()}
        for name, path in job.artifacts.items():
            resolved = path.resolve()
            if resolved not in seen:
                paths[name] = path
                seen.add(resolved)
        return paths

    @staticmethod
    def read_report(job: JobRecord | HistoricalJob) -> tuple[Path, dict[str, Any]]:
        if job.report_path is None or not job.report_path.is_file():
            raise ValueError("job report is not available")
        if job.report_path.stat().st_size > AGENT_REPORT_MAX_BYTES:
            raise ValueError("job report exceeds the agent response size limit")
        if isinstance(job, JobRecord) and not job.valid_artifact("report", job.report_path):
            raise ValueError("Saved report changed or cannot be verified. Inspect the original file.")
        value = json.loads(job.report_path.read_text(encoding="utf-8-sig"))
        if not isinstance(value, dict):
            raise ValueError("job report must contain a JSON object")
        return job.report_path, value
