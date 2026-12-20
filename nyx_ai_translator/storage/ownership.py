"""Filesystem evidence for private disposable directories and their known entries."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import secrets
import stat
import sys
import threading
import time
from typing import Callable, Iterator, NamedTuple

from .leases import Lease, state_directory

LIMIT = 20_000
MAX_RECORD_BYTES = 8 * 1024 * 1024
Hook = Callable[[str, Path], None]


def noop(event: str, path: Path) -> None:
    pass


class Stamp(NamedTuple):
    device: int
    inode: int
    directory: bool
    size: int
    modified_ns: int


def stamp(info: os.stat_result) -> Stamp:
    directory = stat.S_ISDIR(info.st_mode)
    if (not info.st_ino or (getattr(info, "st_file_attributes", 0) or 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))):
        raise ValueError("Unsafe filesystem entry")
    return Stamp(info.st_dev, info.st_ino, directory, 0 if directory else info.st_size,
                 0 if directory else info.st_mtime_ns)


def chain(root: Path) -> tuple[Path, ...]:
    if not root.is_absolute() or root == root.parent or ".." in root.parts:
        raise ValueError("Unsafe directory boundary")
    return (*reversed(root.parents), root)


def binding(root: Path) -> tuple[Stamp, ...]:
    identities = tuple(stamp(part.lstat()) for part in chain(root))
    if not all(info.directory for info in identities):
        raise ValueError("Expected plain directory")
    return identities


@dataclass
class Plan:
    root: Path
    parents: tuple[Stamp, ...]
    entries: dict[Path, Stamp] = field(default_factory=dict)

    @classmethod
    def at(cls, root: Path) -> Plan:
        return cls(root, binding(root))

    def add(self, path: Path, identity: Stamp) -> None:
        relative = path.relative_to(self.root)
        if not relative.parts or ".." in relative.parts or len(self.entries) >= LIMIT:
            raise ValueError("Unsafe or excessive entry")
        if path.parent != self.root and (path.parent not in self.entries or not self.entries[path.parent].directory):
            raise ValueError("Unknown parent")
        if identity.device != self.parents[-1].device:
            raise ValueError("Unexpected volume")
        if self.entries.setdefault(path, identity) != identity:
            raise ValueError("Entry replaced")


def scan(root: Path, limit: int = LIMIT, *, hook: Hook = noop,
         check: Callable[[Path, os.stat_result], None] | None = None) -> Plan:
    """Take a bounded snapshot. Callers must separately establish authority."""
    plan = Plan.at(root)
    pending = [root]
    while pending:
        folder = pending.pop()
        expected = plan.parents[-1] if folder == root else plan.entries[folder]
        if stamp(folder.lstat()) != expected:
            raise ValueError("Directory replaced")
        with os.scandir(folder) as children:
            for child in children:
                if len(plan.entries) >= min(limit, LIMIT):
                    raise ScanLimit
                path = Path(child.path)
                identity = stamp(path.lstat())
                hook("enumerated", path)
                info = path.lstat()
                if identity != stamp(info) or (identity.directory and os.path.ismount(path)):
                    raise ValueError("Entry changed")
                if check:
                    check(path, info)
                plan.add(path, identity)
                if identity.directory:
                    pending.append(path)
    return plan


class ScanLimit(ValueError):
    pass


def record_path(resource_id: str) -> Path:
    if len(resource_id) != 32 or any(c not in "0123456789abcdef" for c in resource_id):
        raise ValueError("Invalid resource identifier")
    return state_directory() / (resource_id + ".resource")


def _header(plan: Plan, category: str, resource_id: str, operation: str, created: int,
            held: Lease) -> dict[str, object]:
    record = os.fstat(held.fd)
    return dict(version=1, category=category, resource_id=resource_id, operation=operation,
                created_ns=created, state="registered", lease=resource_id,
                record=[record.st_dev, record.st_ino], root=str(plan.root),
                parents=[list(s) for s in plan.parents])


class Workspace:
    """Create, never adopt. The private append-only record doubles as a lease."""

    def __init__(self, root: Path, category: str, operation: str):
        parent = binding(root.parent)
        root.mkdir(mode=0o700)
        self.plan = Plan.at(root)
        if self.plan.parents[:-1] != parent:
            raise ValueError("Workspace parent changed")
        self.category, self.operation = category, operation
        self.id = secrets.token_hex(16)
        self.lock = threading.RLock()
        self.lease = Lease(record_path(self.id), exclusive=False, fresh=True)
        try:
            self._append(_header(self.plan, category, self.id, operation, time.time_ns(), self.lease))
        except BaseException:
            self.close()
            raise

    def _append(self, item: object) -> None:
        self.lease.check()
        data = (json.dumps(item, separators=(",", ":")) + "\n").encode("ascii")
        if os.fstat(self.lease.fd).st_size + len(data) > MAX_RECORD_BYTES:
            raise ScanLimit
        if os.write(self.lease.fd, data) != len(data):
            raise OSError("Incomplete resource record")

    def folder(self, path: Path) -> Path:
        """Create each missing subdirectory ourselves. Never adopt an existing one."""
        relative = path.relative_to(self.plan.root)
        if ".." in relative.parts or binding(self.plan.root) != self.plan.parents:
            raise ValueError("Invalid workspace directory")
        current = self.plan.root
        for name in relative.parts:
            current /= name
            if current not in self.plan.entries:
                try:
                    current.mkdir(mode=0o700)
                except FileExistsError as exc:
                    raise ValueError("Unexpected workspace directory") from exc
                self.remember(current)
            identity = self.plan.entries[current]
            if not identity.directory or stamp(current.lstat()) != identity:
                raise ValueError("Workspace directory changed")
        return current

    def remember(self, path: Path, info: os.stat_result | None = None) -> None:
        """Only the producer can register its own just-created entries."""
        current = stamp(path.lstat())
        if info is not None and stamp(info) != current:
            raise ValueError("Generated entry changed")
        if path in self.plan.entries:
            if self.plan.entries[path] != current:
                raise ValueError("Generated entry replaced")
            return
        self.plan.add(path, current)
        self._append([str(path.relative_to(self.plan.root)), list(current)])

    @contextmanager
    def producing(self, path: Path) -> Iterator[os.stat_result]:
        """Reserve the producer's object and register it before any external write."""
        with self.lock:
            self.folder(path.parent)
            with path.open("xb") as stream:
                initial = os.fstat(stream.fileno())
                if stamp(initial) != stamp(path.lstat()):
                    raise ValueError("Producer output changed")
                self._append({"creating": str(path.relative_to(self.plan.root)),
                              "identity": list(stamp(initial))})
        try:
            yield initial
        finally:
            failed = sys.exc_info()[0] is not None
            try:
                with self.lock:
                    current = path.lstat()
                    if not os.path.samestat(initial, current):
                        raise ValueError("Producer output changed")
                    self.remember(path, current)
            except (OSError, ValueError):
                if not failed:
                    raise

    def close(self) -> None:
        self.lease.close()


_active: ContextVar[Workspace | None] = ContextVar("nyx_workspace", default=None)


@contextmanager
def producing_in(workspace: Workspace) -> Iterator[None]:
    token = _active.set(workspace)
    try:
        yield
    finally:
        _active.reset(token)


@contextmanager
def producer(path: Path) -> Iterator[None]:
    workspace = _active.get()
    if workspace is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        yield
    else:
        with workspace.producing(path):
            yield


def write_output(path: Path, data: bytes) -> None:
    """OCR and controlled producers write through their creation descriptor."""
    workspace = _active.get()
    if workspace is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
        return
    with workspace.lock:
        workspace.folder(path.parent)
        with path.open("xb") as stream:
            initial = os.fstat(stream.fileno())
            workspace._append({"creating": str(path.relative_to(workspace.plan.root)),
                               "identity": list(stamp(initial))})
            if stream.write(data) != len(data):
                raise OSError("Incomplete private output")
            stream.flush()
            final = os.fstat(stream.fileno())
        workspace.remember(path, final)


def read_record(held: Lease, root: Path, category: str, resource_id: str, operation: str) -> Plan:
    held.check()
    data = os.read(held.fd, MAX_RECORD_BYTES + 1)
    if len(data) > MAX_RECORD_BYTES or not data.endswith(b"\n"):
        raise ValueError("Invalid resource record")
    lines = data.splitlines()
    if not lines or len(lines) > 2 * LIMIT + 1:
        raise ScanLimit
    header = json.loads(lines[0])
    plan = Plan.at(root)
    if (not isinstance(header, dict) or type(header.get("created_ns")) is not int
            or header != _header(plan, category, resource_id, operation, header["created_ns"], held)):
        raise ValueError("Mismatched resource registration")
    pending: dict[Path, Stamp] = {}
    for line in lines[1:]:
        item = json.loads(line)
        if isinstance(item, dict):
            name, values = item["creating"], item["identity"]
        else:
            name, values = item
        if (not isinstance(name, str) or not name or Path(name).anchor or ".." in Path(name).parts
                or not isinstance(values, list) or len(values) != 5 or type(values[2]) is not bool
                or any(type(values[i]) is not int for i in (0, 1, 3, 4))):
            raise ValueError("Invalid resource entry")
        path = root / name
        expected = Stamp(*values)
        if isinstance(item, dict):
            if expected.directory or path in pending or path in plan.entries:
                raise ValueError("Invalid producer record")
            pending[path] = expected
        else:
            if path in pending and pending.pop(path)[:3] != expected[:3]:
                raise ValueError("Producer identity changed")
            plan.add(path, expected)
    for path, initial in pending.items():
        try:
            current = stamp(path.lstat())
        except FileNotFoundError:
            continue
        if current[:3] != initial[:3]:
            raise ValueError("Interrupted producer output changed")
        plan.add(path, current)
    return plan
