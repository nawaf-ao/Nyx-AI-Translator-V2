"""Confirmed collection of individually registered work, never temporary-name sweeps."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
from typing import Iterator

from . import ownership, publication, removal
from .leases import Lease, state_directory


@dataclass(frozen=True)
class Entry:
    identifier: str
    root: Path
    category: str
    operation: str
    revision: str


def _entry(path: Path, held: Lease) -> Entry:
    held.check()
    info = os.fstat(held.fd)
    if info.st_size > ownership.MAX_RECORD_BYTES:
        raise ValueError("Oversized registration")
    data = os.read(held.fd, info.st_size)
    if not data.endswith(b"\n"):
        raise ValueError("Incomplete registration")
    meta = json.loads(data.partition(b"\n")[0])
    if (not isinstance(meta, dict) or meta.get("version") != 1
            or meta.get("record") != [info.st_dev, info.st_ino]
            or meta.get("resource_id") != path.stem
            or not isinstance(meta.get("operation"), str)):
        raise ValueError("Invalid registration")
    root = Path(meta["root"])
    category = meta["category"]
    operation = meta["operation"]
    if category == "ocr-stage" and path.suffix == ".ocrstage":
        try:
            _stage(meta, root, path.stem)
        except FileNotFoundError:
            if meta["parents"] != [list(item) for item in ownership.binding(root)]:
                raise
            category = "orphan-stage"
    elif category in {"playback", "preparation"} and path.suffix == ".resource":
        os.lseek(held.fd, 0, os.SEEK_SET)
        try:
            plan = ownership.read_record(held, root, category, path.stem, operation)
        except FileNotFoundError:
            parents = meta["parents"]
            if (not isinstance(parents, list) or parents[:-1] != [list(i) for i in ownership.binding(root.parent)]
                    or os.path.lexists(root) or meta.get("state") != "registered" or meta.get("lease") != path.stem):
                raise
            return Entry(path.stem, root, "orphan-record", operation, hashlib.sha256(data).hexdigest())
        for child, expected in plan.entries.items():
            if os.path.lexists(child) and ownership.stamp(child.lstat()) != expected:
                raise ValueError("Workspace changed")
    else:
        raise ValueError("Unknown resource")
    return Entry(path.stem, root, category, operation, hashlib.sha256(data).hexdigest())


def _stage(meta: dict[str, object], root: Path, identifier: str) -> publication.Stage:
    if meta.get("parents") != [list(item) for item in ownership.binding(root)]:
        raise ValueError("OCR stage parent changed")
    path = root / f".nyx-ocr-{identifier}.srt.tmp"
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink not in (1, 2)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or meta.get("file") != [info.st_dev, info.st_ino]):
        raise ValueError("OCR stage changed")
    if info.st_size:
        with path.open("rb") as stream:
            if (not os.path.samestat(info, os.fstat(stream.fileno()))
                    or hashlib.file_digest(stream, "sha256").hexdigest() != meta.get("sha256")):
                raise ValueError("OCR contents changed")
    return publication.Stage(path, info, root.stat())


@contextmanager
def ocr_stage(directory: Path, data: bytes) -> Iterator[publication.Stage]:
    """Bind a single sibling file. Its media directory is never disposable."""
    identifier = secrets.token_hex(16)
    directory = directory.resolve(strict=True)
    parents = ownership.binding(directory)
    path = directory / f".nyx-ocr-{identifier}.srt.tmp"
    record = state_directory() / f"{identifier}.ocrstage"
    record_parent = record.parent.stat()
    held = Lease(record, exclusive=False, fresh=True)
    identity = os.fstat(held.fd)
    stage = None

    def register(opened: publication.Stage) -> None:
        if ownership.binding(directory) != parents:
            raise ValueError("OCR stage parent changed")
        item = dict(version=1, category="ocr-stage", resource_id=identifier, operation=identifier,
                    root=str(directory), parents=[list(item) for item in parents],
                    file=[opened.identity.st_dev, opened.identity.st_ino],
                    record=[identity.st_dev, identity.st_ino], sha256=hashlib.sha256(data).hexdigest())
        raw = (json.dumps(item) + "\n").encode("ascii")
        if os.write(held.fd, raw) != len(raw):
            raise OSError("Incomplete OCR stage record")
        os.fsync(held.fd)

    try:
        stage = publication.Stage.write(path, data, register=register)
        yield stage
    finally:
        if stage:
            stage.retire()
        held.close()
        if not os.path.lexists(path):
            publication.Stage(record, identity, record_parent).retire()


def available(*, strict: bool = False) -> list[Entry]:
    entries = []
    try:
        with os.scandir(state_directory()) as items:
            count = 0
            for item in items:
                if not re.fullmatch(r"[a-f0-9]{32}\.(resource|ocrstage)", item.name):
                    continue
                count += 1
                if count > ownership.LIMIT:
                    raise ownership.ScanLimit
                try:
                    path = Path(item.path)
                    held = Lease(path, exclusive=True)
                    try:
                        entries.append(_entry(path, held))
                    finally:
                        held.close()
                except (OSError, ValueError, TypeError, KeyError, RecursionError):
                    continue
    except ownership.ScanLimit:
        if strict:
            raise
        return []
    except (OSError, ValueError, NotImplementedError):
        return []
    return sorted(entries, key=lambda entry: entry.identifier)


def revision(items: list[Entry]) -> str:
    return hashlib.sha256("".join(item.revision for item in items).encode()).hexdigest()


def collect(entry: Entry) -> removal.Outcome:
    if entry.category in {"orphan-record", "orphan-stage"}:
        result = removal.Outcome()
        try:
            if not re.fullmatch("[0-9a-f]{32}", entry.identifier):
                raise ValueError("Invalid registration")
            suffix = ".resource" if entry.category == "orphan-record" else ".ocrstage"
            record = state_directory() / (entry.identifier + suffix)
            held = Lease(record, exclusive=True)
            try:
                if _entry(record, held) != entry:
                    raise ValueError("Registration changed")
                identity = os.fstat(held.fd)
            finally:
                held.close()
            publication.Stage(record, identity, record.parent.stat()).retire()
            if os.path.lexists(record):
                raise OSError("Registration in use")
            return result
        except (OSError, ValueError, KeyError, TypeError, NotImplementedError) as exc:
            return result.failed(exc)
    if entry.category != "ocr-stage":
        return removal.collect(entry.identifier, entry.root, entry.category, entry.operation,
                               revision=entry.revision)
    result = removal.Outcome()
    try:
        if not removal.supported():
            raise NotImplementedError
        if not re.fullmatch("[0-9a-f]{32}", entry.identifier):
            raise ValueError("Invalid registration")
        record = state_directory() / f"{entry.identifier}.ocrstage"
        held = Lease(record, exclusive=True)
        try:
            if _entry(record, held) != entry:
                raise ValueError("Registration changed")
            identity = os.fstat(held.fd)
            raw = record.read_bytes()
            if hashlib.sha256(raw).hexdigest() != entry.revision:
                raise ValueError("Registration changed")
            stage = _stage(json.loads(raw), entry.root, entry.identifier)
            held.check()
            stage.retire()
            if os.path.lexists(stage.path):
                raise OSError("OCR stage in use")
            result.files = 1
            result.size = stage.identity.st_size if stage.identity.st_nlink == 1 else 0
        finally:
            held.close()
        publication.Stage(record, identity, record.parent.stat()).retire()
        return result
    except (OSError, ValueError, KeyError, TypeError, NotImplementedError) as exc:
        return result.failed(exc)
