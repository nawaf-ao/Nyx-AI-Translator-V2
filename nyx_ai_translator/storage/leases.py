"""Cooperative shared use and exclusive collection, released by the OS on exit."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import errno
import time
from hashlib import sha256
import os
from pathlib import Path
import stat
import sys
from typing import Callable, Iterator


class Busy(OSError):
    """Another process holds a conflicting lease."""


WAIT_SECONDS = 30.0
_checkpoint: ContextVar[Callable[[], None] | None] = ContextVar("wait_checkpoint", default=None)


@contextmanager
def interruptible(check: Callable[[], None]) -> Iterator[None]:
    token = _checkpoint.set(check)
    try:
        yield
    finally:
        _checkpoint.reset(token)


def state_root(*, legacy: bool = False) -> Path:
    if sys.platform == "win32":
        variable, folder = ("APPDATA", "Roaming") if legacy else ("LOCALAPPDATA", "Local")
        prefix = Path(os.environ.get(variable) or Path.home() / "AppData" / folder)
        app = "Nyx-AI-Translator"
    else:
        prefix = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        app = "nyx-ai-translator"
    return prefix.expanduser().resolve() / app


def state_directory(*, legacy: bool = False) -> Path:
    root = state_root(legacy=legacy)
    directory, app = root.parent, root.name
    directory.mkdir(parents=True, exist_ok=True)
    for name in (app, "storage-v1"):
        directory /= name
        try:
            directory.mkdir(mode=0o700)
        except (FileExistsError, PermissionError):
            # Concurrent creation on DrivePool may report access denied.
            if not os.path.lexists(directory):
                raise
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (sys.platform != "win32" and info.st_uid != os.getuid())):
            raise ValueError("Unsafe storage state")
    return directory


def _lock(fd: int, exclusive: bool, wait: bool) -> None:
    try:
        if sys.platform == "win32":
            from . import windows
            windows.lock(fd, exclusive, wait)
        elif os.name == "posix":
            import fcntl
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            fcntl.flock(fd, mode if wait else mode | fcntl.LOCK_NB)
        else:
            raise NotImplementedError
    except OSError as exc:
        if (getattr(exc, "winerror", None) in (32, 33)
                or exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN)):
            raise Busy("Managed resource in use") from exc
        raise


def _regular(info: os.stat_result) -> bool:
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and bool(info.st_ino)
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


class Lease:
    """A private record can itself serve as the lease file."""

    def __init__(self, path: Path, *, exclusive: bool, create: bool = False,
                 fresh: bool = False, wait: bool = True, queue_writer: bool = False):
        self.path = path
        if os.path.lexists(path) and not _regular(path.lstat()):
            raise ValueError("Invalid lease file")
        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        if fresh or create:
            flags |= os.O_CREAT
        if fresh:
            flags |= os.O_EXCL
        self.fd = os.open(path, flags, 0o600)
        try:
            # Collectors never queue behind active work. Ordinary readers
            # wait for an already-running cleanup to release its OS lock.
            # Producer locks cover whole OCR/download/install operations.
            # A follower waits for their result, not a cleanup deadline.
            deadline = None if queue_writer else time.monotonic() + WAIT_SECONDS
            queue = wait and (not exclusive or queue_writer)
            while True:
                if queue and (check := _checkpoint.get()):
                    check()
                try:
                    _lock(self.fd, exclusive, False)
                    break
                except Busy:
                    if not queue:
                        raise
                    remaining = 0.05 if deadline is None else deadline - time.monotonic()
                    if remaining <= 0:
                        raise Busy("Storage is busy. Try again when the other operation finishes.") from None
                    time.sleep(min(0.05, remaining))
            self.check()
        except BaseException:
            self.close()
            raise

    def check(self) -> None:
        current = self.path.lstat()
        if not _regular(current) or not os.path.samestat(current, os.fstat(self.fd)):
            raise ValueError("Lease identity changed")

    def close(self) -> None:
        if self.fd >= 0:
            fd, self.fd = self.fd, -1
            os.close(fd)


@contextmanager
def lease(root: Path, *, exclusive: bool = False, wait: bool = True) -> Iterator[Lease]:
    # A stable per-root file lives outside the tree being removed. Never
    # unlink a common lock: doing so could split users between two locks.
    key = sha256(os.fsencode(os.path.normcase(str(root.resolve())))).hexdigest()
    local = state_directory()
    with ExitStack() as stack:
        # A running pre-migration process knows only the old rendezvous.
        # Hold both in a fixed order. No resource metadata goes into Roaming.
        if sys.platform == "win32":
            legacy = state_directory(legacy=True)
            if legacy != local:
                bridge = Lease(legacy / (key + ".lock"), exclusive=exclusive, create=True, wait=wait)
                stack.callback(bridge.close)
        held = Lease(local / (key + ".lock"), exclusive=exclusive, create=True, wait=wait)
        stack.callback(held.close)
        yield held
