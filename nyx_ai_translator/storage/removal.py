"""Remove only enumerated objects whose original identity is still verifiable."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import errno
import hashlib
import os
from pathlib import Path
import shutil
import sys
from typing import Callable

from . import windows
from .leases import Busy, Lease
from .ownership import Hook, Plan, Stamp, binding, chain, noop, read_record, record_path, stamp


@dataclass
class Outcome:
    status: str = "ok"
    files: int = 0
    size: int = 0
    directories: int = 0

    def failed(self, exc: Exception) -> Outcome:
        if self.files or self.directories:
            self.status = "partial"
        elif (isinstance(exc, NotImplementedError) or getattr(exc, "winerror", None) in (1, 50, 120)
              or isinstance(exc, OSError) and exc.errno in {errno.ENOTSUP, errno.ENOSYS}):
            self.status = "unsupported"
        elif isinstance(exc, Busy) or getattr(exc, "winerror", None) in (32, 33):
            self.status = "busy"
        else:
            self.status = "blocked"
        return self


def posix_supported() -> bool:
    return (os.name == "posix" and shutil.rmtree.avoids_symlink_attacks
            and all(hasattr(os, attr) for attr in ("O_DIRECTORY", "O_NOFOLLOW"))
            and all(fn in os.supports_dir_fd for fn in (os.open, os.stat, os.unlink, os.rmdir))
            and os.stat in os.supports_follow_symlinks)


def supported() -> bool:
    return sys.platform == "win32" or posix_supported()


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("Managed resource changed")


def _open(stack: ExitStack, path: Path, expected: Stamp, parent: int | None, deleting: bool) -> int:
    if sys.platform == "win32":
        handle = windows.pin(path, deleting=deleting, directory=expected.directory)
        stack.callback(windows.close, handle)
        _require(windows.inspect(handle) == expected)
        return handle
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if expected.directory:
        flags |= os.O_DIRECTORY
    fd = os.open(path if parent is None else path.name, flags, dir_fd=parent)
    stack.callback(os.close, fd)
    _require(stamp(os.fstat(fd)) == expected)
    return fd


def _dispose(path: Path, expected: Stamp, handle: int, parent: int) -> None:
    if sys.platform == "win32":
        _require(windows.inspect(handle) == expected)
        windows.dispose(handle)  # Directly on the verified handle. Never retry by name.
    else:
        _require(stamp(os.fstat(handle)) == expected)
        _require(stamp(os.stat(path.name, dir_fd=parent, follow_symlinks=False)) == expected)
        if expected.directory:
            os.rmdir(path.name, dir_fd=parent)
        else:
            os.unlink(path.name, dir_fd=parent)


def _pinned_root(stack: ExitStack, plan: Plan, deleting: bool) -> tuple[int, int]:
    parts = chain(plan.root)
    # The Windows account profile is a system boundary. A restricted user
    # can traverse it without permission to list the profile itself. Pin all
    # descendants, always including the immediate parent and managed root.
    start = 0
    if sys.platform == "win32":
        # A domain home drive can point to a share unrelated to the
        # profile. Prefer USERPROFILE. A redirected test or service profile
        # may still use the original account's local temporary directory.
        for home in (Path.home(), Path(os.getenv("HOMEDRIVE", "") + os.getenv("HOMEPATH", ""))):
            if home.is_absolute() and home in parts:
                start = min(parts.index(home) + 1, len(parts) - 2)
                break
    parent: int | None = None
    handle: int | None = None
    for path, identity in zip(parts[start:], plan.parents[start:], strict=True):
        parent = handle
        handle = _open(stack, path, identity, parent, deleting and path == plan.root)
    if parent is None or handle is None:
        raise ValueError("Missing directory binding")
    return parent, handle


def remove(plan: Plan, *, delete_root: bool, verify: Callable[[], None],
           hook: Hook = noop, empty_root: bool = False,
           keep: frozenset[Path] = frozenset()) -> Outcome:
    """The caller holds the exclusive lease and supplies its revalidation."""
    result = Outcome()
    try:
        if not supported():
            raise NotImplementedError
        _require(binding(plan.root) == plan.parents)
        verify()
        hook("before_pin", plan.root)
        with ExitStack() as root_stack:
            outer, root = _pinned_root(root_stack, plan, delete_root)
            _require(binding(plan.root) == plan.parents)
            # No recursion and no unbounded handle fanout. Each child is
            # opened beneath pinned directories, deepest entries first.
            ordered = sorted(plan.entries, key=lambda p: (plan.entries[p].directory, -len(p.parts)))
            for path in ordered:
                _require(path.is_relative_to(plan.root) and path != plan.root and ".." not in path.parts)
                _require(stamp(path.lstat()) == plan.entries[path])
            hook("pinned", plan.root)
            for path in ordered:
                if path in keep:
                    continue
                expected = plan.entries[path]
                with ExitStack() as stack:
                    parent = root
                    for folder in reversed(path.parents):
                        if folder != plan.root and folder.is_relative_to(plan.root):
                            parent = _open(stack, folder, plan.entries[folder], parent, False)
                    hook("before_pin", path)
                    handle = _open(stack, path, expected, parent, True)
                    hook("pinned", path)
                    verify()
                    _require(stamp(path.lstat()) == expected)
                    if expected.directory:
                        with os.scandir(path) as children:
                            _require(next(children, None) is None)
                    _dispose(path, expected, handle, parent)
                _require(not os.path.lexists(path))
                if expected.directory:
                    result.directories += 1
                else:
                    result.files += 1
                    result.size += expected.size
                hook("after_child", path)
            if delete_root or empty_root:
                with os.scandir(plan.root) as entries:
                    _require(next(entries, None) is None)
            if delete_root:
                verify()
                _require(binding(plan.root) == plan.parents)
                _dispose(plan.root, plan.parents[-1], root, outer)
        if delete_root:
            _require(not os.path.lexists(plan.root))
            result.directories += 1
    except (OSError, ValueError, KeyError, NotImplementedError) as exc:
        return result.failed(exc)
    return result


def collect(resource_id: str, root: Path, category: str, operation: str,
            *, hook: Hook = noop, preserve: frozenset[Path] = frozenset(),
            revision: str | None = None) -> Outcome:
    """Collect one registered directory. No prefix discovery or PID tests."""
    result = Outcome()
    held: Lease | None = None
    try:
        path = record_path(resource_id)
        held = Lease(path, exclusive=True)
        identity = stamp(os.fstat(held.fd))
        plan = read_record(held, root, category, resource_id, operation)
        if revision is not None:
            _require(hashlib.sha256(path.read_bytes()).hexdigest() == revision)
        for item in list(plan.entries):
            # An earlier bounded attempt may have already removed some entries.
            if item in preserve or not os.path.lexists(item):
                plan.entries.pop(item)
        hook("inventory", root)

        def verify() -> None:
            _require(stamp(path.lstat()) == identity)

        result = remove(plan, delete_root=True, verify=verify, hook=hook)
        if result.status == "ok":
            # The registered root is gone. Never remove a substituted record.
            held.close()
            cleanup = Plan.at(path.parent)
            cleanup.add(path, identity)
            retired = remove(cleanup, delete_root=False, verify=verify)
            if retired.status != "ok":
                result.status = "partial"
        return result
    except (OSError, ValueError, TypeError, KeyError, RecursionError, NotImplementedError) as exc:
        return result.failed(exc)
    finally:
        if held is not None:
            held.close()
