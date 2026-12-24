"""Privacy-safe application diagnostics shared by every Nyx surface.

The diagnostics layer is intentionally metadata-only.  Callers provide event
codes and allowlisted scalar fields; they must never pass subtitle dialogue,
translations, prompts, provider response bodies, configuration dictionaries,
or arbitrary exception representations.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import io
import json
import logging
import math
import os
import platform
import re
import secrets as secrets_module
import sys
import threading
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterator, Mapping

from nyx_ai_translator.security import collect_secret_values, redact_text
from nyx_ai_translator.storage import log_rotations, publication
from nyx_ai_translator.storage.leases import Busy, lease


DIAGNOSTICS_SCHEMA_VERSION = 1
DEFAULT_MAX_BYTES = 1_000_000
DEFAULT_BACKUP_COUNT = 3
MAX_TEXT_LENGTH = 500
HUMAN_LOG_NAME = "nyx.log"
EVENT_LOG_NAME = "nyx-events.jsonl"
LOGGER_NAME = "nyx"
SUPPORT_BUNDLE_SCHEMA_VERSION = 1
MAX_BUNDLE_EVENTS = 2_000

_run_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "nyx_diagnostics_run_id", default=""
)
_job_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "nyx_diagnostics_job_id", default=""
)
_request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "nyx_diagnostics_request_id", default=""
)

_WINDOWS_PATH_RE = re.compile(
    r"(?i)(?:[a-z]:\\|\\\\)[^\s\"'<>|]+"
)
_POSIX_PRIVATE_PATH_RE = re.compile(
    r"(?<![\w])/(?:Users|home|tmp|private|var|mnt|media|Volumes)/"
    r"[^\s\"'<>|]+"
)
_EMAIL_RE = re.compile(
    r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"
)
_IPV4_RE = re.compile(
    r"(?<!\d)(?:"
    r"(?:25[0-5]|2[0-4]\d|1?\d?\d)\."
    r"){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?!\d)"
)
_URL_RE = re.compile(r"(?i)\bhttps?://[^\s\"'<>]+")

# Fields are deliberately narrow.  Adding a field requires a privacy review and
# a test proving that it cannot contain source/translated subtitle content.
SAFE_EVENT_FIELDS = frozenset({
    "action",
    "architecture",
    "attempt",
    "batch_count",
    "component_ready",
    "cue_count",
    "duration_ms",
    "error_category",
    "error_class",
    "exit_code",
    "format",
    "http_status",
    "input_mode",
    "language",
    "level_name",
    "model",
    "operation",
    "output_count",
    "platform",
    "provider",
    "request_count",
    "retry_count",
    "route",
    "state",
    "target_count",
    "tool",
    "tool_version",
    "version",
    "warning_count",
})


def new_run_id() -> str:
    return f"run-{secrets_module.token_hex(6)}"


def new_support_id() -> str:
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"NYX-{day}-{secrets_module.token_hex(4).upper()}"


def _bounded(value: Any, *, limit: int = MAX_TEXT_LENGTH) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text


def sanitize_diagnostic_text(
    value: Any,
    configured_secrets: list[str] | None = None,
    *,
    limit: int = MAX_TEXT_LENGTH,
) -> str:
    """Remove credentials and common private identifiers from diagnostic text."""
    text = redact_text(value, configured_secrets or [])
    home = str(Path.home())
    if home:
        text = text.replace(home, "[HOME]")
        text = text.replace(home.replace("\\", "/"), "[HOME]")
    text = _URL_RE.sub("[URL]", text)
    text = _EMAIL_RE.sub("[EMAIL]", text)
    text = _IPV4_RE.sub("[IP]", text)
    text = _WINDOWS_PATH_RE.sub("[PATH]", text)
    text = _POSIX_PRIVATE_PATH_RE.sub("[PATH]", text)
    return _bounded(text, limit=limit)


def _safe_scalar(value: Any, secrets: list[str]) -> str | int | float | bool | None:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return round(value, 6)
    return sanitize_diagnostic_text(value, secrets)


def safe_event_fields(
    fields: Mapping[str, Any],
    configured_secrets: list[str] | None = None,
) -> dict[str, str | int | float | bool | None]:
    unknown = sorted(set(fields) - SAFE_EVENT_FIELDS)
    if unknown:
        raise ValueError(
            "unsupported diagnostic field(s): " + ", ".join(unknown)
        )
    secrets_to_hide = configured_secrets or []
    return {
        key: _safe_scalar(value, secrets_to_hide)
        for key, value in fields.items()
    }


def classify_exception(exc: BaseException) -> tuple[str, str]:
    """Return a content-free category and human-safe summary."""
    lowered = str(exc).casefold()
    class_name = exc.__class__.__name__.casefold()
    provider_category = str(getattr(exc, "category", "") or "").casefold()
    if provider_category == "provider-http" and getattr(exc, "status", None) == 404:
        return "not_found", "A required provider route or component was not found"
    provider_categories = {
        "blocked": ("blocked", "The provider blocked translation content"),
        "request-size": ("request_size", "The provider request is too large"),
        "authentication": (
            "authentication",
            "Provider authentication failed",
        ),
        "quota": (
            "quota",
            "The provider quota or payment limit was reached",
        ),
        "rate-limit": (
            "rate_limit",
            "The provider rate limit was reached",
        ),
        "provider-unavailable": (
            "provider_unavailable",
            "The provider is temporarily unavailable",
        ),
        "provider-http": (
            "provider_http",
            "The provider rejected the request",
        ),
        "network": (
            "network",
            "The provider network request failed",
        ),
        "delivery-uncertain": (
            "delivery_uncertain",
            "The provider response was lost. Check provider usage before retrying.",
        ),
        "malformed-response": (
            "provider_response",
            "The provider returned an invalid response",
        ),
    }
    if provider_category in provider_categories:
        return provider_categories[provider_category]
    if "needs-ocr" in lowered or "ocr" in class_name:
        return "ocr", "OCR could not complete"
    if (
        "api key" in lowered
        and any(term in lowered for term in ("missing", "required", "not configured"))
    ):
        return "configuration", "A provider credential must be configured"
    status = re.search(r"\bhttp(?:/\d(?:\.\d)?)?\s+(\d{3})\b", lowered)
    code = status.group(1) if status else ""
    if code == "429" or "rate limit" in lowered or "too many requests" in lowered:
        return "rate_limit", "The provider rate limit was reached"
    if code in ("401", "403") or "unauthor" in lowered or "forbidden" in lowered:
        return "authentication", "Provider authentication failed"
    if code == "404" or "not found" in lowered:
        return "not_found", "A required provider route or component was not found"
    if code.startswith("5"):
        return "provider_unavailable", "The provider is temporarily unavailable"
    if "timeout" in lowered or "timed out" in lowered or "timeouterror" in class_name:
        return "timeout", "The operation timed out"
    if isinstance(exc, PermissionError) or "permission denied" in lowered or "access is denied" in lowered:
        return "permission", "SubNyx could not access a required file or directory"
    if isinstance(exc, FileNotFoundError):
        return "missing_file", "A required file or component was not found"
    if isinstance(exc, (ValueError, UnicodeError)):
        return "invalid_input", "The supplied input could not be validated"
    if isinstance(exc, OSError):
        return "operating_system", "The operating system could not complete the operation"
    return "internal", "SubNyx encountered an unexpected error"


@dataclass(frozen=True)
class DiagnosticPaths:
    directory: Path
    human_log: Path
    event_log: Path


@dataclass(frozen=True)
class DiagnosticContext:
    run_id: str = ""
    job_id: str = ""
    request_id: str = ""


def current_context() -> DiagnosticContext:
    return DiagnosticContext(
        run_id=_run_id_var.get(),
        job_id=_job_id_var.get(),
        request_id=_request_id_var.get(),
    )


@contextlib.contextmanager
def diagnostic_context(
    *,
    run_id: str | None = None,
    job_id: str | None = None,
    request_id: str | None = None,
) -> Iterator[DiagnosticContext]:
    tokens: list[tuple[contextvars.ContextVar[str], contextvars.Token[str]]] = []
    if run_id is not None:
        tokens.append((_run_id_var, _run_id_var.set(_bounded(run_id, limit=80))))
    if job_id is not None:
        tokens.append((_job_id_var, _job_id_var.set(_bounded(job_id, limit=80))))
    if request_id is not None:
        tokens.append((_request_id_var, _request_id_var.set(_bounded(request_id, limit=80))))
    try:
        yield current_context()
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


class DiagnosticRedactionFilter(logging.Filter):
    def __init__(self, configured_secrets: list[str] | None = None) -> None:
        super().__init__()
        self.configured_secrets = list(configured_secrets or [])

    def filter(self, record: logging.LogRecord) -> bool:
        # Legacy log calls are still sanitized.  Structured calls carry their
        # already-safe event in ``nyx_event``.
        if not isinstance(getattr(record, "nyx_event", None), dict):
            record.msg = sanitize_diagnostic_text(
                record.getMessage(), self.configured_secrets
            )
            record.args = ()
        return True


class JsonLineEventFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, "nyx_event", None)
        if not isinstance(event, dict):
            event = {
                "schema_version": DIAGNOSTICS_SCHEMA_VERSION,
                "timestamp": datetime.fromtimestamp(
                    record.created, timezone.utc
                ).isoformat(),
                "level": record.levelname.lower(),
                "component": "legacy",
                "event": "legacy.message",
                "stage": "legacy",
                "status": "observed",
                "message": sanitize_diagnostic_text(record.getMessage()),
            }
        return json.dumps(event, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


class HumanEventFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, "nyx_event", None)
        if not isinstance(event, dict):
            return (
                f"{datetime.fromtimestamp(record.created, timezone.utc).isoformat()} "
                f"{record.levelname} {sanitize_diagnostic_text(record.getMessage())}"
            )
        identifiers = " ".join(
            f"{name}={event[name]}"
            for name in ("run_id", "job_id", "request_id", "support_id")
            if event.get(name)
        )
        fields = " ".join(
            f"{key}={value}"
            for key, value in sorted((event.get("fields") or {}).items())
        )
        suffix = " ".join(item for item in (identifiers, fields) if item)
        return (
            f"{event['timestamp']} {event['level'].upper()} "
            f"{event['component']} {event['event']} "
            f"stage={event['stage']} status={event['status']}"
            + (f" {suffix}" if suffix else "")
        )


_configure_lock = threading.RLock()
_configured_paths: DiagnosticPaths | None = None
_configured_secrets: list[str] = []
_configuration_error = ""


def diagnostic_paths(log_dir: Path) -> DiagnosticPaths:
    directory = log_dir.expanduser().resolve()
    return DiagnosticPaths(
        directory=directory,
        human_log=directory / HUMAN_LOG_NAME,
        event_log=directory / EVENT_LOG_NAME,
    )


class SharedRotatingFileHandler(RotatingFileHandler):
    """Release Windows handles between events so another Nyx process can rotate.

    Rotation is best effort under simultaneous writers. When rotation or
    ownership checks must wait, count omitted events for a later notice.
    """

    _created: os.stat_result | None = None
    rotation_deferred = False
    _missed = 0

    def _open(self) -> Any:
        if self.mode == "a":
            try:
                stream = open(self.baseFilename, "x", encoding=self.encoding, errors=self.errors)
            except FileExistsError:
                pass
            else:
                self._created = os.fstat(stream.fileno())
                return stream
        return super()._open()

    @staticmethod
    def _move(source: Path, destination: Path, identity: os.stat_result) -> os.stat_result:
        if os.name == "nt":
            from nyx_ai_translator.storage import windows
            return windows.track_publication(source, destination, (identity.st_dev, identity.st_ino), os.rename)
        return SharedRotatingFileHandler._move_posix(source, destination, identity)

    @staticmethod
    def _move_posix(source: Path, destination: Path, identity: os.stat_result) -> os.stat_result:
        publication._publish_no_clobber(source, destination)
        after = destination.lstat()
        if not os.path.samestat(identity, after):
            raise OSError("Rotation changed")
        if after.st_nlink == 2:
            publication.Stage(source, identity, source.parent.stat()).retire()
            after = destination.lstat()
            if not os.path.samestat(identity, after) or after.st_nlink != 1 or os.path.lexists(source):
                raise OSError("Incomplete rotation")
        return after

    def inactive_logs(self) -> dict[Path, os.stat_result]:
        base = Path(self.baseFilename)
        try:
            with log_rotations.evidence(base) as book:
                return dict(log_rotations.verified(base, book, min(self.backupCount, DEFAULT_BACKUP_COUNT)).values())
        except (OSError, ValueError, RecursionError):
            return {}

    def rotate(self, source: str, dest: str, book: log_rotations.Book | None = None) -> None:
        base = Path(source)
        before = base.lstat()
        count = self.backupCount
        if book is None:
            with log_rotations.evidence(base, update=True) as held:
                self.rotate(source, dest, held)
            return
        active = log_rotations.entry(0, before)
        owned = book.get("0") == active or (
            self._created is not None and active == log_rotations.entry(0, self._created)
        )
        known = log_rotations.verified(base, book, count)
        slots = log_rotations.slots(base, known, count)
        if count in known:
            publication.Stage(slots[-1], known[count][1], base.parent.stat()).retire()
            if os.path.lexists(slots[-1]):
                raise OSError("Rotation still in use")
        book.clear()
        for index in reversed(range(1, count)):
            if index in known:
                moved = self._move(slots[index-1], slots[index], known[index][1])
                book[str(index+1)] = log_rotations.entry(int(slots[index].suffix[1:]), moved)
        after = self._move(base, slots[0], before)
        self._created = None
        if owned:
            book["1"] = log_rotations.entry(int(slots[0].suffix[1:]), after)

    def doRollover(self, book: log_rotations.Book | None = None) -> None:
        try:
            base = Path(self.baseFilename)
            # Never queue while holding the handler lock. A collector may
            # already hold the directory lease while inventorying log files.
            with lease(base.parent, exclusive=True, wait=False):
                self.close()
                if self.backupCount <= 0:
                    return
                self.rotate(str(base), f"{base}.1", book)
                self.rotation_deferred = False
        except (OSError, ValueError, NotImplementedError, RecursionError):
            self.rotation_deferred = True

    def _remember_append(self, base: Path, before: os.stat_result, written: os.stat_result,
                         book: log_rotations.Book) -> None:
        """Only extend an active creation witness through our own append."""
        current = base.lstat()
        if not os.path.samestat(before, current) or written.st_size != current.st_size:
            return
        previous = log_rotations.entry(0, before)
        created = self._created is not None and log_rotations.entry(0, self._created) == previous
        self._created = None
        if created or book.get("0") == previous:
            book["0"] = log_rotations.entry(0, current)
            self._created = current

    def emit(self, record: logging.LogRecord) -> None:
        base = Path(self.baseFilename)
        try:
            with contextlib.ExitStack() as stack:
                try:
                    book = stack.enter_context(log_rotations.evidence(base, update=True))
                except (Busy, FileExistsError):
                    # Only fall back on acquisition. A later receipt error must not replay a line.
                    self.rotation_deferred = True
                    self._emit_busy(record, base)
                    return
                self._emit_locked(record, base, book)
        except Exception:
            self._missed += 1
            self.handleError(record)
        finally:
            self.close()

    def _write_line(self, record: logging.LogRecord) -> int:
        # StreamHandler.emit swallows write and flush errors. Here we need
        # positive confirmation before advancing a witness or clearing a count.
        stream = self.stream
        if stream is None:
            raise OSError("Diagnostic stream is closed")
        line = self.format(record) + self.terminator
        size = len(line.replace("\n", os.linesep).encode(stream.encoding, stream.errors or "strict"))
        if stream.write(line) != len(line):
            raise OSError("Incomplete diagnostic write")
        self.flush()
        return size

    def _report_missed(self) -> int:
        if not self._missed:
            return 0
        notice = logging.LogRecord("nyx", logging.WARNING, "", 0,
                                   "Diagnostic rotation delayed. Omitted events: %d.", (self._missed,), None)
        try:
            size = self._write_line(notice)
        except Exception:
            self.handleError(notice)
            return 0
        self._missed = 0
        return size

    def _emit_busy(self, record: logging.LogRecord, base: Path) -> None:
        if self.stream is None:
            self.stream = self._open()
        before = os.fstat(self.stream.fileno())
        if ((self.maxBytes and before.st_size >= self.maxBytes) or self._created is None
                or log_rotations.entry(0, before) != log_rotations.entry(0, self._created)):
            self._missed += 1
            return
        appended = self._report_missed() + self._write_line(record)
        try:
            written = os.fstat(self.stream.fileno())
            self.close()
            # We cannot update the shared receipt here. Carry the local
            # witness only through our own bytes, never a competing append.
            if written.st_size == before.st_size + appended:
                self._remember_append(base, before, written, {})
            else:
                self._created = None
        except (OSError, ValueError):
            # The record was flushed. A failed identity check is not an omission.
            self._created = None
            self.handleError(record)

    def _emit_locked(self, record: logging.LogRecord, base: Path, book: log_rotations.Book) -> None:
        if self.shouldRollover(record):
            self.doRollover(book)
            if self.maxBytes and base.exists() and base.stat().st_size >= self.maxBytes:
                self.rotation_deferred = True
                self._missed += 1
                return
        else:
            # Another process may already have completed the rotation.
            self.rotation_deferred = False
        if self.stream is None:
            self.stream = self._open()
        before = os.fstat(self.stream.fileno())
        self._report_missed()
        logging.FileHandler.emit(self, record)
        written = os.fstat(self.stream.fileno())
        self.close()
        self._remember_append(base, before, written, book)

    def close(self) -> None:
        """Release a failed stream even when buffered flush/close hits ENOSPC.

        FileHandler.close can raise on its flush or on TextIOWrapper.close,
        which flushes again. Diagnostics must not turn disk pressure into an
        application failure, and a poisoned stream must not survive reconfigure.
        """
        global _configuration_error
        self.acquire()
        try:
            stream, self.stream = self.stream, None
            if stream is not None:
                try:
                    stream.flush()
                except OSError:
                    _configuration_error = "DiagnosticWriteError"
                finally:
                    try:
                        stream.close()
                    except OSError:
                        _configuration_error = "DiagnosticWriteError"
        finally:
            logging.Handler.close(self)
            self.release()

    def handleError(self, record: logging.LogRecord) -> None:
        global _configuration_error
        # Never dump a record/traceback on stdout or stderr. Expose a safe
        # diagnostic-health flag instead if writing itself is unavailable.
        _configuration_error = "DiagnosticWriteError"


def _flush_handler_safely(handler: logging.Handler) -> None:
    global _configuration_error
    try:
        handler.flush()
    except OSError:
        _configuration_error = "DiagnosticWriteError"


def _close_handler_safely(handler: logging.Handler) -> None:
    global _configuration_error
    _flush_handler_safely(handler)
    try:
        handler.close()
    except OSError:
        _configuration_error = "DiagnosticWriteError"
        # A third-party handler may fail before clearing its registration.
        logging.Handler.close(handler)


def configure_diagnostics(
    log_dir: Path,
    cfg: Mapping[str, Any] | None = None,
    *,
    level: int = logging.INFO,
) -> DiagnosticPaths:
    """Configure bounded human and structured logs without breaking startup."""
    global _configured_paths, _configured_secrets, _configuration_error
    paths = diagnostic_paths(log_dir)
    secrets_to_hide = collect_secret_values(cfg or {})
    with _configure_lock:
        logger = logging.getLogger(LOGGER_NAME)
        # Clear stale health only at the start of a new configuration attempt;
        # failures during teardown must remain visible even if reopening works.
        _configuration_error = ""
        _configured_paths = None
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            _close_handler_safely(handler)
        logger.setLevel(level)
        logger.propagate = False
        _configured_secrets = secrets_to_hide
        created_handlers: list[logging.Handler] = []
        try:
            paths.directory.mkdir(parents=True, exist_ok=True)
            redaction = DiagnosticRedactionFilter(secrets_to_hide)
            human = SharedRotatingFileHandler(
                paths.human_log,
                maxBytes=DEFAULT_MAX_BYTES,
                backupCount=DEFAULT_BACKUP_COUNT,
                encoding="utf-8", delay=True,
            )
            created_handlers.append(human)
            human.setFormatter(HumanEventFormatter())
            human.addFilter(redaction)
            structured = SharedRotatingFileHandler(
                paths.event_log,
                maxBytes=DEFAULT_MAX_BYTES,
                backupCount=DEFAULT_BACKUP_COUNT,
                encoding="utf-8", delay=True,
            )
            created_handlers.append(structured)
            structured.setFormatter(JsonLineEventFormatter())
            structured.addFilter(redaction)
            # Keep the startup write check, but release both handles before the first event.
            for handler in (human, structured):
                with log_rotations.evidence(Path(handler.baseFilename), update=True) as book:
                    with handler._open() as stream:
                        if handler._created is not None:
                            book["0"] = log_rotations.entry(0, os.fstat(stream.fileno()))
                logger.addHandler(handler)
            _configured_paths = paths
        except (OSError, ValueError) as exc:
            # Diagnostics must never prevent translation or GUI startup.
            for handler in created_handlers:
                logger.removeHandler(handler)
                _close_handler_safely(handler)
            logger.addHandler(logging.NullHandler())
            _configured_paths = None
            _configuration_error = exc.__class__.__name__
    return paths


def configured_paths() -> DiagnosticPaths | None:
    return _configured_paths


def configuration_error() -> str:
    if _configuration_error:
        return _configuration_error
    if any(getattr(handler, "rotation_deferred", False) for handler in logging.getLogger(LOGGER_NAME).handlers):
        return "DiagnosticRotationDeferred"
    return ""


def activate_diagnostic_context(
    *,
    run_id: str | None = None,
    job_id: str | None = None,
    request_id: str | None = None,
) -> DiagnosticContext:
    """Set entry-point context for the lifetime of the current execution flow."""
    if run_id is not None:
        _run_id_var.set(_bounded(run_id, limit=80))
    if job_id is not None:
        _job_id_var.set(_bounded(job_id, limit=80))
    if request_id is not None:
        _request_id_var.set(_bounded(request_id, limit=80))
    return current_context()


def record_event(
    component: str,
    event: str,
    *,
    stage: str,
    status: str,
    level: int = logging.INFO,
    support_id: str = "",
    **fields: Any,
) -> dict[str, Any]:
    context = current_context()
    safe_fields = safe_event_fields(fields, _configured_secrets)
    payload: dict[str, Any] = {
        "schema_version": DIAGNOSTICS_SCHEMA_VERSION,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "level": logging.getLevelName(level).casefold(),
        "component": _bounded(component, limit=64),
        "event": _bounded(event, limit=96),
        "stage": _bounded(stage, limit=64),
        "status": _bounded(status, limit=32),
        "fields": safe_fields,
    }
    for key, value in (
        ("run_id", context.run_id),
        ("job_id", context.job_id),
        ("request_id", context.request_id),
        ("support_id", support_id),
    ):
        if value:
            payload[key] = _bounded(value, limit=80)
    logging.getLogger(LOGGER_NAME).log(
        level,
        event,
        extra={"nyx_event": payload},
    )
    return payload


def record_exception(
    component: str,
    event: str,
    exc: BaseException,
    *,
    stage: str,
    support_id: str | None = None,
    **fields: Any,
) -> tuple[str, str]:
    existing = str(getattr(exc, "_nyx_support_id", "") or "")
    identifier = support_id or existing or new_support_id()
    category, summary = classify_exception(exc)
    record_event(
        component,
        event,
        stage=stage,
        status="failed",
        level=logging.ERROR,
        support_id=identifier,
        error_category=category,
        error_class=exc.__class__.__name__,
        **fields,
    )
    try:
        setattr(exc, "_nyx_support_id", identifier)
    except (AttributeError, TypeError):
        pass
    return identifier, summary


def flush_diagnostics() -> None:
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        _flush_handler_safely(handler)


def close_diagnostics() -> None:
    global _configured_paths, _configured_secrets
    with _configure_lock:
        logger = logging.getLogger(LOGGER_NAME)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            _close_handler_safely(handler)
        _configured_paths = None
        _configured_secrets = []


def default_log_directory(config_directory: Path) -> Path:
    override = os.environ.get("NYX_LOG_DIR", "").strip()
    return Path(override).expanduser().resolve() if override else config_directory / "logs"


def inactive_application_logs(directory: Path) -> dict[Path, os.stat_result]:
    """Only exact, witnessed rotations. The caller holds the directory lease."""
    entries = {}
    with _configure_lock:
        for handler in logging.getLogger(LOGGER_NAME).handlers:
            if (isinstance(handler, SharedRotatingFileHandler)
                    and Path(handler.baseFilename) in (directory / HUMAN_LOG_NAME, directory / EVENT_LOG_NAME)):
                entries.update(handler.inactive_logs())
    return entries


def _event_log_candidates(log_dir: Path, base_name: str) -> list[Path]:
    candidates = [
        item for item in log_dir.glob(base_name + "*")
        if item.is_file() and (
            item.name == base_name
            or item.name.removeprefix(base_name + ".").isdigit()
        )
    ]
    return sorted(
        candidates,
        key=lambda item: (
            0 if item.name == base_name else -int(item.name.rsplit(".", 1)[1])
        ),
    )


def _sanitized_bundle_event(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    required = {"timestamp", "level", "component", "event", "stage", "status"}
    if not required.issubset(value):
        return None
    raw_fields_value = value.get("fields")
    raw_fields: dict[str, Any] = (
        raw_fields_value if isinstance(raw_fields_value, dict) else {}
    )
    reviewed_fields = {
        key: item for key, item in raw_fields.items()
        if key in SAFE_EVENT_FIELDS
    }
    event: dict[str, Any] = {
        "schema_version": DIAGNOSTICS_SCHEMA_VERSION,
        "timestamp": sanitize_diagnostic_text(value["timestamp"], limit=80),
        "level": sanitize_diagnostic_text(value["level"], limit=16),
        "component": sanitize_diagnostic_text(value["component"], limit=64),
        "event": sanitize_diagnostic_text(value["event"], limit=96),
        "stage": sanitize_diagnostic_text(value["stage"], limit=64),
        "status": sanitize_diagnostic_text(value["status"], limit=32),
        "fields": safe_event_fields(reviewed_fields, _configured_secrets),
    }
    for key in ("run_id", "job_id", "request_id", "support_id"):
        if value.get(key):
            event[key] = sanitize_diagnostic_text(value[key], _configured_secrets, limit=80)
    return event


def _read_sanitized_events(log_dir: Path, base_name: str) -> list[dict[str, Any]]:
    with lease(log_dir):
        return _read_event_files(log_dir, base_name)


def _read_event_files(log_dir: Path, base_name: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for path in _event_log_candidates(log_dir, base_name):
        try:
            with path.open("r", encoding="utf-8-sig", errors="replace") as handle:
                for line in handle:
                    if len(line) > 20_000:
                        continue
                    try:
                        candidate = _sanitized_bundle_event(json.loads(line))
                    except (TypeError, ValueError, json.JSONDecodeError):
                        continue
                    if candidate is not None:
                        events.append(candidate)
        except OSError:
            continue
    return events[-MAX_BUNDLE_EVENTS:]


def _safe_job_summary(job: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not job:
        return None
    summary_value = job.get("summary")
    summary: dict[str, Any] = (
        summary_value if isinstance(summary_value, dict) else {}
    )
    usage_value = job.get("usage")
    usage: dict[str, Any] = usage_value if isinstance(usage_value, dict) else {}
    safe_usage = {
        key: value
        for key, value in usage.items()
        if key in {
            "request_count", "input_tokens", "output_tokens", "total_tokens",
            "estimated_cost", "retries", "network_attempt_count", "missing_usage_requests",
            "prompt_tokens", "completion_tokens", "cached_tokens", "cost", "retry_count",
            "validation_split_count", "protected_segment_fallback_count", "semantic_review_cue_count",
            "semantic_strict_retry_cue_count", "style_alignment_span_count", "output_guard_retry_cue_count",
            "same_size_retry_count", "elapsed_seconds",
        }
        and type(value) in (int, float) and 0 <= value < 2**53 and math.isfinite(value)
        and key not in (usage.get("incomplete_metrics") or [])
    }
    safe_events = []
    for item in (job.get("events") or [])[-100:]:
        if not isinstance(item, dict):
            continue
        safe_events.append({
            key: item.get(key)
            for key in ("sequence", "state", "progress_current", "progress_total")
            if isinstance(item.get(key), (str, int, float, bool)) or item.get(key) is None
        })
    return {
        "id": sanitize_diagnostic_text(job.get("id", ""), limit=80),
        "state": sanitize_diagnostic_text(job.get("state", ""), limit=40),
        "support_id": sanitize_diagnostic_text(job.get("support_id", ""), limit=80),
        "provider": sanitize_diagnostic_text(summary.get("provider", ""), limit=80),
        "model": sanitize_diagnostic_text(summary.get("model", ""), limit=160),
        "input_mode": sanitize_diagnostic_text(summary.get("input_mode", ""), limit=40),
        "target_count": len(summary.get("target_languages") or []),
        "usage": safe_usage,
        "events": safe_events,
    }


def _safe_readiness(readiness: Mapping[str, Any] | None) -> dict[str, Any]:
    source = readiness or {}
    requirements_value = source.get("requirements")
    requirements: dict[str, Any] = (
        requirements_value if isinstance(requirements_value, dict) else {}
    )
    safe_requirements = {
        sanitize_diagnostic_text(key, limit=60): bool(value)
        for key, value in requirements.items()
        if isinstance(value, bool)
    }
    safe_providers = []
    for provider in source.get("providers") or []:
        if not isinstance(provider, dict):
            continue
        safe_providers.append({
            key: sanitize_diagnostic_text(provider.get(key, ""), limit=160)
            for key in ("slug", "provider", "model", "readiness", "certification")
            if provider.get(key) is not None
        })
    return {
        "requirements": safe_requirements,
        "providers": safe_providers[:100],
    }


def support_bundle_preview(
    log_dir: Path,
    *,
    job: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    application_events = _read_sanitized_events(log_dir, EVENT_LOG_NAME)
    installer_events = _read_sanitized_events(log_dir, "nyx-installer-events.jsonl")
    return {
        "schema_version": SUPPORT_BUNDLE_SCHEMA_VERSION,
        "application_events": len(application_events),
        "installer_events": len(installer_events),
        "selected_job_included": bool(job),
        "included": [
            "bounded structured application events",
            "bounded structured installer events",
            "SubNyx/Python/operating-system versions",
            "boolean dependency readiness",
            "provider route/model/readiness labels",
            "selected job states/counts/usage without content" if job else "no selected job",
            "privacy manifest and SHA-256 file manifest",
        ],
        "excluded": [
            "API keys, tokens, passwords, and configuration values",
            "subtitle dialogue and translations",
            "prompts and provider response bodies",
            "full input/output paths and media filenames",
            "SQLite databases, checkpoints, glossaries, and translation memory",
            "usernames, emails, hostnames, IP addresses, and browser/session data",
        ],
    }


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def export_support_bundle(
    destination: Path,
    *,
    log_dir: Path,
    app_version: str,
    readiness: Mapping[str, Any] | None = None,
    job: Mapping[str, Any] | None = None,
) -> Path:
    destination = destination.expanduser().absolute()
    publication.explicit(destination)
    if destination.suffix.casefold() != ".zip":
        raise ValueError("support bundle path must end in .zip")
    destination.parent.mkdir(parents=True, exist_ok=True)
    application_events = _read_sanitized_events(log_dir, EVENT_LOG_NAME)
    installer_events = _read_sanitized_events(log_dir, "nyx-installer-events.jsonl")
    entries: dict[str, bytes] = {
        "README.txt": (
            "SubNyx privacy-safe support bundle\n\n"
            "This archive contains structured metadata only. It intentionally "
            "excludes subtitle dialogue, translations, prompts, provider response "
            "bodies, credentials, configuration values, databases, and full paths.\n"
        ).encode("utf-8"),
        "system.json": _json_bytes({
            "schema_version": SUPPORT_BUNDLE_SCHEMA_VERSION,
            "nyx_version": sanitize_diagnostic_text(app_version, limit=40),
            "python_version": platform.python_version(),
            "implementation": platform.python_implementation(),
            "operating_system": platform.system(),
            "operating_system_release": sanitize_diagnostic_text(platform.release(), limit=80),
            "architecture": sanitize_diagnostic_text(platform.machine(), limit=40),
            "executable_kind": "frozen" if getattr(sys, "frozen", False) else "python",
        }),
        "readiness.json": _json_bytes(_safe_readiness(readiness)),
        "privacy.json": _json_bytes({
            **support_bundle_preview(log_dir, job=job),
            "credentials_included": False,
            "subtitle_text_included": False,
            "translations_included": False,
            "prompts_or_responses_included": False,
            "full_paths_included": False,
            "databases_included": False,
        }),
    }
    if application_events:
        entries["events/application.jsonl"] = (
            "\n".join(
                json.dumps(item, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
                for item in application_events
            ) + "\n"
        ).encode("utf-8")
    if installer_events:
        entries["events/installer.jsonl"] = (
            "\n".join(
                json.dumps(item, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
                for item in installer_events
            ) + "\n"
        ).encode("utf-8")
    safe_job = _safe_job_summary(job)
    if safe_job is not None:
        entries["selected-job.json"] = _json_bytes(safe_job)
    manifest = {
        "schema_version": SUPPORT_BUNDLE_SCHEMA_VERSION,
        "files": [
            {
                "name": name,
                "size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
            for name, content in sorted(entries.items())
        ],
    }
    entries["manifest.json"] = _json_bytes(manifest)
    archive_bytes = io.BytesIO()
    with zipfile.ZipFile(
        archive_bytes, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for name, content in sorted(entries.items()):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, content)
    publication.publish(archive_bytes.getvalue(), [destination])
    record_event(
        "diagnostics",
        "support.bundle.exported",
        stage="support",
        status="completed",
        output_count=1,
    )
    return destination


__all__ = [
    "DEFAULT_BACKUP_COUNT",
    "DEFAULT_MAX_BYTES",
    "DIAGNOSTICS_SCHEMA_VERSION",
    "DiagnosticContext",
    "DiagnosticPaths",
    "EVENT_LOG_NAME",
    "HUMAN_LOG_NAME",
    "SAFE_EVENT_FIELDS",
    "SUPPORT_BUNDLE_SCHEMA_VERSION",
    "activate_diagnostic_context",
    "classify_exception",
    "close_diagnostics",
    "configure_diagnostics",
    "configured_paths",
    "configuration_error",
    "current_context",
    "default_log_directory",
    "diagnostic_context",
    "diagnostic_paths",
    "export_support_bundle",
    "flush_diagnostics",
    "new_run_id",
    "new_support_id",
    "record_event",
    "record_exception",
    "safe_event_fields",
    "sanitize_diagnostic_text",
    "support_bundle_preview",
]
