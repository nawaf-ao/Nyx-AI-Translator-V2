"""Thread-safe pause, resume, and stop controls for long translation jobs."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import threading


_Check = Callable[[], None]
_boundary: ContextVar[tuple[_Check, _Check] | None] = ContextVar("job_boundary", default=None)


_progress: ContextVar[Callable[[str], None] | None] = ContextVar("request_progress", default=None)


@contextmanager
def request_progress(progress: Callable[[str], None] | None, job: JobControl | None) -> Iterator[None]:
    token = _progress.set(progress)
    try:
        if isinstance(job, JobControl):
            parent = _boundary.get()

            def check() -> None:
                if parent:
                    parent[0]()
                job.checkpoint()

            with controlled(check):
                yield
        else:
            yield
    finally:
        _progress.reset(token)


def rate_limit_notice(seconds: float) -> None:
    if progress := _progress.get():
        progress(f"Provider rate limit. Waiting {seconds:g} seconds before retrying.")


def retry_wait(delay: float, sleeper: Callable[[float], None]) -> None:
    if not _boundary.get():
        sleeper(delay)
        return
    while delay > 0:
        checkpoint()
        step = min(delay, 1.0)
        sleeper(step)
        delay -= step
    checkpoint()


@contextmanager
def controlled(check: _Check, *, publish: _Check | None = None) -> Iterator[None]:
    token = _boundary.set((check, publish or check))
    try:
        yield
    finally:
        _boundary.reset(token)


def checkpoint() -> None:
    if checks := _boundary.get():
        checks[0]()


def before_publish() -> None:
    """Check authority to finish a local save, without starting more work."""
    if checks := _boundary.get():
        checks[1]()


class JobStopped(RuntimeError):
    before_send = False


class IsolationExhausted(JobStopped):
    """Local stop for this isolation branch, never a reason to try a backup."""


class IsolationBudget:
    def __init__(self) -> None:
        self.remaining = 6
        self.blocked_ids: set[str] = set()
        self._lock = threading.Lock()

    def blocked(self, ids) -> None:
        with self._lock:
            self.blocked_ids.update(ids)

    def claim(self) -> None:
        with self._lock:
            if not self.remaining:
                raise IsolationExhausted()
            self.remaining -= 1


isolation: ContextVar[IsolationBudget | None] = ContextVar("isolation", default=None)


class JobControl:
    def __init__(self) -> None:
        self._running = threading.Event()
        self._running.set()
        self._stopped = threading.Event()

    @property
    def state(self) -> str:
        if self._stopped.is_set():
            return "stopped"
        return "running" if self._running.is_set() else "paused"

    def pause(self) -> None:
        self._running.clear()

    def resume(self) -> None:
        if not self._stopped.is_set():
            self._running.set()

    def stop(self) -> None:
        self._stopped.set()
        self._running.set()

    def checkpoint(self) -> None:
        self._running.wait()
        if self._stopped.is_set():
            raise JobStopped("translation job stopped by user")
