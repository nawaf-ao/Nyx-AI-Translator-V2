"""Recovery for completed subtitle bytes. No directory sweeps or automatic expiry."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
from typing import Any, NamedTuple

from nyx_ai_translator.pipeline import control
from nyx_ai_translator.security import collect_secret_values, redact_text
from nyx_ai_translator.subtitle_encoding import MAX_SUBTITLE_BYTES
from . import ownership
from . import publication as pub
from .leases import Busy, Lease, interruptible


_OPERATION = re.compile(r"[0-9a-f]{32}")
_EXTENSIONS = (".srt", ".ass", ".ssa", ".vtt", ".webvtt")
_MANUAL = ("No verified completed subtitle for this source and operation. "
           "Keep any .pending or .recovery files and inspect a separate copy manually.")
UNCERTAIN = ("SubNyx could not verify whether a complete copy was saved. "
             "Keep any recovery files and check local recovery before translating again.")


def _component(value: str) -> str:
    return re.sub(r"[^\w.-]", "_", value).strip(".-")[:50] or "subtitle"


def _private_directory(config_dir: Callable[[], Path]) -> Path:
    root = config_dir()
    for directory in (root, root / "recovery"):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise OSError("Unsafe recovery directory")
    return root / "recovery"


def _record(directory: Path, operation: str, metadata: dict[str, Any]) -> pub.Stage:
    return pub.Stage.write(directory / f"{operation}.json",
                           json.dumps(metadata, ensure_ascii=True).encode("ascii"))


def _complete(stage: pub.Stage, data: bytes) -> bool:
    try:
        stage.verify(data)
        return True
    except (OSError, ValueError):
        return False


def _retain(stage: pub.Stage, name: str, data: bytes) -> Path:
    destination = stage.path.with_name(name + ".recovery")
    try:
        stage.verify(data)
        if os.name == "nt":
            stage.commit(destination, os.rename)
        else:
            pub._publish_no_clobber(stage.path, destination)
        stage.verify(data, destination)
        stage.retire()
        return destination
    except (OSError, ValueError):
        # A disconnected share or linkless volume may not support a second
        # name. The synchronized stage itself is an independently usable file.
        stage.verify(data)
        return stage.path


def _failure(exc: Exception, step: str, passed: bool, operation: str | None, detail: str,
             *, uncertain: bool = False) -> OSError:
    # Never interpolate an OS message, traceback, filename or arbitrary exception payload.
    error = PermissionError if isinstance(exc, PermissionError) else OSError
    winerror = getattr(exc, "winerror", None)
    number = getattr(exc, "errno", None)
    code = (f", WinError {winerror}" if type(winerror) is int else
            f", errno {number}" if type(number) is int else "")
    identifier = f" Recovery operation {operation}." if operation else ""
    validation = "passed" if passed else "failed"
    result = error(f"Translation publication failed ({step}{code}). Validation {validation}. "
                   f"{detail}{identifier}")
    result.__dict__.update(recovery_operation=operation, validation_passed=passed, source_verified=False,
                           recovery_uncertain=uncertain)
    return result


@contextmanager
def completed(base: Path, target: str, extension: str, data: bytes,
              cfg: dict[str, Any], config_dir: Callable[[], Path],
              parent: os.stat_result | None = None) -> Iterator[pub.Stage]:
    operation = secrets.token_hex(16)
    credentials = collect_secret_values(cfg)
    source = redact_text(base, credentials)
    label = _component(redact_text(base.stem, credentials))
    language = _component(redact_text(target, credentials))
    name = f"{label}.{language}.{operation}{extension}"
    passed = extension in _EXTENSIONS
    stage: pub.Stage | None = None
    record: pub.Stage | None = None
    step = "check output directory"
    try:
        directory = base.parent.resolve(strict=True)
        path = directory / f".nyx-{operation}.pending"
        try:
            record = _record(_private_directory(config_dir), operation, {
                "version": 1, "operation": operation, "source": source,
                "stage": redact_text(path, credentials), "target": language,
                "extension": extension, "validation": "passed" if passed else "failed",
                "expected_size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "instructions": "Verify size and SHA-256 before using interrupted work. Keep ambiguous files.",
            })
        except Exception:
            # Never depend on an unindexed neutral stage.
            path = directory / f"nyx-{name}.pending"
        if parent is not None and not os.path.samestat(parent, directory.stat()):
            raise OSError("Output directory changed since preflight")
        step = "lease recovery record"
        with interruptible(control.before_publish):
            held = Lease(record.path, exclusive=False) if record else None
        try:
            step = "write subtitle stage"
            stage = pub.Stage.write(path, data)
            step = "publish subtitle"
            pub._hook("synchronized", stage.path)
            yield stage
        finally:
            if held:
                held.close()
    except Exception as exc:
        retained = None
        if stage is not None and _complete(stage, data):
            try:
                retained = _retain(stage, name, data)
            except (OSError, ValueError):
                pass  # The verified destination volume disappeared or changed.
        fallback: pub.Stage | None = None
        try:
            if retained is None:
                directory = _private_directory(config_dir)
                fallback = pub.Stage.write(directory / f"nyx-{name}.pending", data)
                retained = _retain(fallback, name, data)
        except Exception:
            # A synchronized stage may have moved before verification failed.
            # The ID lets Jobs recheck this record, never authorizes a save.
            if stage is not None or fallback is not None:
                raise _failure(exc, step, passed, operation if passed and record is not None else None,
                               UNCERTAIN, uncertain=True) from None
            raise _failure(
                exc, step, passed, None,
                "Translation finished, but publication and recovery both failed. "
                "No complete copy could be saved. Check free space and write permissions before retrying."
            ) from None
        if record is not None and not passed and retained.suffix == ".recovery":
            record.retire()
        indexed = False
        if passed and record is not None:
            try:
                with _verified(base, operation, record.path.parent.absolute()) as candidate:
                    indexed = candidate.stage == retained.absolute() and candidate.data == data
            except (OSError, ValueError):
                pass  # An unavailable or invalid index must not conceal the original failure.
        guidance = ("Use save-only recovery to make a separate copy. No new translation is needed. "
                    "The original source is unverified."
                    if indexed else _MANUAL)
        raise _failure(
            exc, step, passed, operation if indexed else None,
            f"Completed text saved for recovery at {redact_text(retained, credentials)}. {guidance}"
        ) from None
    else:
        stage.retire()
        if record is not None and not os.path.lexists(stage.path):
            record.retire()


def _parents(path: Path) -> tuple[ownership.Stamp, ...]:
    path = path.absolute()
    if (not path.name or ".." in path.parts or any(ord(c) < 32 for c in str(path))
            or os.name == "nt" and (str(path).startswith(("\\\\?\\", "\\\\.\\"))
                                    or ":" in str(path)[len(path.drive):] or path.is_reserved()
                                    or any(part.endswith((" ", ".")) for part in path.parts))):
        raise ValueError("Unsafe recovery path")
    return ownership.binding(path.parent)


def _private(path: Path) -> None:
    if sys.platform != "win32":
        info = path.lstat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("Untrusted recovery index")


def _read_file(path: Path, size: int) -> bytes | None:
    """Only read a single-link, ordinary file of the expected size."""
    before = ownership.stamp(path.lstat())
    if before.directory:
        raise ValueError("Expected a regular subtitle file")
    if before.size != size:
        return None
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if ownership.stamp(os.fstat(stream.fileno())) != before:
            raise ValueError("Recovery file changed")
        data = stream.read(size + 1)
        if len(data) != size or ownership.stamp(path.lstat()) != before:
            raise ValueError("Recovery file changed")
        return data


def _record_bytes(held: Lease) -> bytes:
    held.check()
    _private(held.path)
    size = os.fstat(held.fd).st_size
    if not 0 < size <= 65536:
        raise ValueError(_MANUAL)
    os.lseek(held.fd, 0, os.SEEK_SET)
    data = os.read(held.fd, 65537)
    if len(data) != size:
        raise ValueError(_MANUAL)
    return data


def _unique_fields(items: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError(_MANUAL)
    return fields


def _candidate(source: Path, operation: str, directory: Path, raw: bytes) -> tuple[dict[str, Any], Path, bytes]:
    # The v1 stage field describes the original pending name, even after
    # retention or local fallback. Never open a path taken from the JSON.
    pending = source.parent.resolve(strict=True) / f".nyx-{operation}.pending"
    meta = json.loads(raw, object_pairs_hook=_unique_fields)
    if (not isinstance(meta, dict) or type(meta.get("version")) is not int or meta["version"] != 1
            or meta.get("operation") != operation or meta.get("validation") != "passed"
            or meta.get("source") not in (str(source), str(source.absolute()))
            or meta.get("stage") != str(pending) or meta.get("extension") not in _EXTENSIONS):
        raise ValueError(_MANUAL)
    target, size = meta.get("target"), meta.get("expected_size")
    if (not isinstance(target, str) or target != _component(target) or target != redact_text(target)
            or type(size) is not int or not 0 < size <= MAX_SUBTITLE_BYTES):
        raise ValueError(_MANUAL)
    name = f"{_component(source.stem)}.{target}.{operation}{meta['extension']}"
    retained = name + ".recovery"
    # A failed sibling write may have left incomplete or substituted data.
    # Prefer private retention when it exists.
    for path in (directory / retained, directory / f"nyx-{name}.pending",
                 pending.with_name(retained), pending):
        try:
            data = _read_file(path, size)
        except FileNotFoundError:
            continue
        if data is None or hashlib.sha256(data).hexdigest() != meta.get("sha256"):
            raise ValueError(_MANUAL)
        return (dict(operation=operation, target=target, extension=meta["extension"],
                     expected_size=size, source_verified=False), path, data)
    raise ValueError(_MANUAL)


class _Verified(NamedTuple):
    row: dict[str, Any]
    stage: Path
    data: bytes
    recheck: Callable[[], None]


@contextmanager
def _verified(source: Path, operation: str, directory: Path) -> Iterator[_Verified]:
    held: Lease | None = None
    try:
        try:
            if not isinstance(operation, str) or not _OPERATION.fullmatch(operation):
                raise ValueError(_MANUAL)
            record = directory / f"{operation}.json"
            index_parents = _parents(record)
            _private(directory)
            source_parents = _parents(source)
            original = ownership.stamp(source.lstat())
            if original.directory:
                raise ValueError(_MANUAL)
            held = Lease(record, exclusive=True)
            raw = _record_bytes(held)
            row, stage, data = _candidate(source, operation, directory, raw)

            def recheck() -> None:
                assert held is not None
                _private(directory)
                if (_parents(record) != index_parents or _parents(source) != source_parents
                        or ownership.stamp(source.lstat()) != original or _record_bytes(held) != raw
                        or _read_file(stage, len(data)) != data):
                    raise ValueError(_MANUAL)

            recheck()
        except Busy:
            raise
        except (OSError, ValueError, RecursionError):
            raise ValueError(_MANUAL) from None
        yield _Verified(row, stage, data, recheck)
    finally:
        if held is not None:
            held.close()


def list_completed(source: Path, config_dir: Callable[[], Path]) -> list[dict[str, Any]]:
    """Return verified output candidates for one source. V1 never verified the input bytes."""
    rows = []
    directory = config_dir().absolute() / "recovery"
    try:
        ownership.binding(directory)
        _private(directory)
        with os.scandir(directory) as entries:
            for index, entry in enumerate(entries):
                if index >= ownership.LIMIT:
                    break
                match = re.fullmatch(r"([a-f0-9]{32})\.json", entry.name)
                if match:
                    try:
                        with _verified(source, match[1], directory) as candidate:
                            rows.append(candidate.row)
                    except (OSError, ValueError):
                        continue
    except (OSError, ValueError):
        return []
    return sorted(rows, key=lambda row: row["operation"])


def save_copy(source: Path, operation: str, destination: Path, config_dir: Callable[[], Path],
              *, expected_target: str | None = None) -> tuple[Path, bool]:
    """Save verified output only. Return the existing path and False on an identical retry."""
    directory = config_dir().absolute() / "recovery"
    with _verified(source, operation, directory) as (row, stage, data, verify):
        if expected_target is not None and _component(expected_target) != row["target"]:
            raise ValueError(_MANUAL)
        parents = _parents(destination)
        if (destination.suffix.lower() != row["extension"] or ".failed." in destination.name.casefold()
                or ownership.stamp(directory.lstat()) in parents):
            raise ValueError("Choose a separate subtitle destination with the original extension.")
        protected = (source, stage, directory / f"{operation}.json")

        def recheck() -> None:
            if _parents(destination) != parents:
                raise ValueError("Recovery destination directory changed")
            verify()

        for candidate in pub.numbered_names(destination):
            # Do not resolve a user-supplied symlink, including a dangling link.
            if os.path.lexists(candidate):
                ownership.stamp(candidate.lstat())
            if pub.protected_path(candidate, protected):
                raise ValueError("Choose a destination separate from the source and recovery files.")
            try:
                existing = _read_file(candidate, len(data))
            except FileNotFoundError:
                try:
                    actual = pub.publish(data, [candidate], protected=protected, recheck=recheck)
                    return actual, True
                except FileExistsError:
                    # A competing writer won the name. Compare its bytes before numbering.
                    existing = _read_file(candidate, len(data))
            if existing == data:
                recheck()
                return candidate, False
    raise FileExistsError("No free recovery destination name")


LINKED_OUTPUT = "Output has extra links. Close other SubNyx jobs and retry, or turn off overwrite to save a numbered copy."


def reconcile(output: Path, base: Path, target: str, extension: str, config_dir: Callable[[], Path]) -> None:
    """Only retire the verified second name of this completed publication."""
    try:
        final = output.lstat()
    except FileNotFoundError:
        return
    if final.st_nlink <= 1 or not stat.S_ISREG(final.st_mode):
        return
    try:
        directory = _private_directory(config_dir)
        parent = output.parent.resolve(strict=True)
        with os.scandir(directory) as entries:
            for index, entry in enumerate(entries):
                if index >= 20_000:
                    break
                match = re.fullmatch(r"([a-f0-9]{32})\.json", entry.name)
                if not match:
                    continue
                record = Path(entry.path)
                pending = parent / f".nyx-{match[1]}.pending"
                try:
                    info = pending.lstat()
                    if (final.st_nlink != 2 or not os.path.samestat(final, info)
                            or not stat.S_ISREG(info.st_mode) or pending.is_symlink()):
                        continue
                    held = Lease(record, exclusive=True)
                    try:
                        identity = os.fstat(held.fd)
                        if identity.st_size > 65536:
                            continue
                        raw = os.read(held.fd, 65536)
                        meta = json.loads(raw)
                        if (not isinstance(meta, dict) or meta.get("version") != 1
                                or meta.get("operation") != match[1] or meta.get("source") != str(base)
                                or meta.get("target") != _component(target) or meta.get("extension") != extension
                                or meta.get("stage") != str(pending) or meta.get("expected_size") != info.st_size):
                            continue
                        with output.open("rb") as stream:
                            if (not os.path.samestat(os.fstat(stream.fileno()), info)
                                    or hashlib.file_digest(stream, "sha256").hexdigest() != meta.get("sha256")):
                                continue
                        held.check()
                        if (record.read_bytes() != raw or not os.path.samestat(output.lstat(), info)
                                or pending.lstat().st_nlink != 2):
                            continue
                        pub.Stage(pending, info, parent.stat()).retire()
                    finally:
                        held.close()
                    if not os.path.lexists(pending) and output.lstat().st_nlink == 1:
                        pub.Stage(record, identity, directory.stat()).retire()
                        return
                except (OSError, ValueError, RecursionError):
                    continue
    except (OSError, ValueError):
        pass
    raise ValueError(LINKED_OUTPUT)
