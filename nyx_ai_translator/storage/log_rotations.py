"""Machine-local evidence for bounded log rotation, separate from the log folder."""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import time
from typing import Iterator

from .leases import Busy, Lease, state_directory
from .ownership import Stamp, stamp

# Position 0 is the active file. Other positions hold the latest backups in
# order, each with its actual numeric suffix (foreign names may occupy slots).
Book = dict[str, list[int]]
_LIMIT = 16384


@lru_cache(maxsize=64)
def _initialization_deadline(identity: Stamp) -> float:
    # Share one bounded grace period per empty file, including after a crash.
    # The cache grants no authority. A nonempty record is always verified.
    return time.monotonic() + 0.5


@contextmanager
def evidence(base: Path, *, update: bool = False) -> Iterator[Book]:
    # A recreated log directory has no claim on the previous directory's
    # receipts. It also must not be blocked by those obsolete records.
    parent = stamp(base.parent.lstat())[:2]
    key = sha256(os.fsencode(os.path.normcase(str(base))) + repr(parent).encode("ascii")).hexdigest()
    path = state_directory() / (key + ".rotations")
    deadline = time.monotonic() + 0.5
    while True:
        fresh = update and not os.path.lexists(path)
        try:
            if not fresh:
                current = stamp(path.lstat())
                if not current.directory and current.size == 0:
                    # O_EXCL creates the file before its creator can lock it.
                    # Never take that first lock away or adopt an empty record.
                    if not update or time.monotonic() >= min(deadline, _initialization_deadline(current)):
                        raise ValueError("Unverified rotation record")
                    time.sleep(0.005)
                    continue
            held = Lease(path, exclusive=update, fresh=fresh, wait=False)
            break
        except (Busy, FileExistsError):
            if not update or time.monotonic() >= deadline:
                raise
            time.sleep(0.005)
    try:
        info = os.fstat(held.fd)
        # Keep the identity header immutable. A torn payload loses authority
        # over the affected rotations, but will not disable future logging.
        header = json.dumps([1, key, info.st_dev, info.st_ino, *parent]).encode("ascii") + b"\n"
        if fresh and os.write(held.fd, header) != len(header):
            raise OSError("Incomplete rotation header")
        os.lseek(held.fd, 0, os.SEEK_SET)
        if os.read(held.fd, len(header)) != header or info.st_size > _LIMIT:
            raise ValueError("Unverified rotation record")
        raw = os.read(held.fd, _LIMIT)
        book: Book = {}
        if raw:
            try:
                data = json.loads(raw)
                if (isinstance(data, dict)
                        and all(position.isdecimal() and isinstance(row, list) and len(row) == 5
                                and all(type(i) is int for i in row) and 0 <= row[0] < 2**63
                                and (position == "0") == (row[0] == 0)
                                for position, row in data.items())):
                    book = data
            except (ValueError, RecursionError):
                pass
        yield book
        if update:
            held.check()
            encoded = json.dumps(book, separators=(",", ":")).encode("ascii")
            if encoded != raw:
                os.lseek(held.fd, len(header), os.SEEK_SET)
                if len(header) + len(encoded) > _LIMIT or os.write(held.fd, encoded) != len(encoded):
                    raise OSError("Incomplete rotation record")
                os.ftruncate(held.fd, len(header) + len(encoded))
    finally:
        held.close()


def entry(suffix: int, info: os.stat_result) -> list[int]:
    identity = stamp(info)
    if identity.directory:
        raise ValueError("Expected a regular log")
    return [suffix, identity.device, identity.inode, identity.size, identity.modified_ns]


def verified(base: Path, book: Book, count: int) -> dict[int, tuple[Path, os.stat_result]]:
    known = {}
    for index in range(1, count + 1):
        row = book.get(str(index))
        if row:
            path = Path(f"{base}.{row[0]}")
            try:
                current = path.lstat()
                if row == entry(row[0], current):
                    known[index] = path, current
            except (OSError, ValueError):
                continue
    return known


def slots(base: Path, known: dict[int, tuple[Path, os.stat_result]], count: int) -> list[Path]:
    """Reserve positions conceptually. The actual moves always refuse a collision."""
    result = []
    for index in range(1, count + 1):
        if index in known:
            path, _ = known[index]
        else:
            path = Path(f"{base}.{index}")
            if os.path.lexists(path):
                # Keep the foreign name untouched. Reuse the alternate slot on
                # subsequent rotations only while its creation proof matches.
                path = Path(f"{base}.{count + 1 + secrets.randbits(48)}")
        result.append(path)
    return result
