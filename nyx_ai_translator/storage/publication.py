"""Completed sibling stages and publication policies shared by local writers."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import errno
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import threading
import warnings as runtime_warnings

from nyx_ai_translator.pipeline import control
from nyx_ai_translator.models import SubtitleDocument
from . import windows

_events: ContextVar[Path | None] = ContextVar("publication_events", default=None)


@contextmanager
def event_stream(path: Path | None) -> Iterator[None]:
    token = _events.set(path)
    try:
        yield
    finally:
        _events.reset(token)


def current_event() -> Path | None:
    return _events.get()


class FolderNames:
    """One set of case-insensitive claims for the batch, including companions.

    Keep names reserved even if a file disappears. Other batches and external
    writers are fenced separately by the exclusive filesystem operation.
    """

    def __init__(self, reserved: Iterable[Path]):
        self._taken = {os.path.abspath(path).casefold() for path in reserved}
        self._lock = threading.Lock()

    def claim(self, path: Path) -> bool:
        key = os.path.abspath(path).casefold()
        with self._lock:
            if key in self._taken:
                return False
            self._taken.add(key)
            return True


@dataclass
class Result:
    """Private per-target or per-run evidence. Never infer a path from a log."""
    generated_review: Path | None = None
    paths: dict[str, Path] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    run_id: str | None = None
    on_saved: Callable[[str, Path, str], None] | None = None
    folder_names: FolderNames | None = None

    def saved(self, kind: str, path: Path, data: bytes) -> None:
        self.paths[kind] = path
        self.hashes[kind] = hashlib.sha256(data).hexdigest()
        if self.on_saved:
            self.on_saved(kind, path, self.hashes[kind])

    def warn(self, message: str, progress: Callable[[str], None] | None) -> None:
        self.warnings.append(message)
        if progress:
            progress("Warning: " + message)
        else:
            runtime_warnings.warn(message, RuntimeWarning, stacklevel=3)


_results: ContextVar[Result | None] = ContextVar("publication_result", default=None)


@contextmanager
def collect(generated_review: Path | None = None) -> Iterator[Result]:
    result = Result(generated_review)
    token = _results.set(result)
    try:
        yield result
    finally:
        _results.reset(token)


def result() -> Result:
    return _results.get() or Result()


def explicit(path: Path, protected: Iterable[Path] = ()) -> None:
    if os.path.lexists(path) or protected_path(path, protected):
        raise ValueError("Choose a new, separate destination for this export.")


def target_key(language: str, used: set[str]) -> str:
    """Keep ordinary language keys and disambiguate unsafe or colliding labels."""
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", language).strip("-.")[:56] or "target"
    name = base
    number = 1
    while name.casefold() in used:
        number += 1
        name = f"{base}-{number}"
    used.add(name.casefold())
    return name


def numbered_names(path: Path) -> Iterator[Path]:
    yield path
    for number in range(2, 10001):
        yield path.with_name(f"{path.stem}.{number}{path.suffix}")


def artifact(kind: str, requested: Path, data: bytes, *, generated: bool = True,
             protected: tuple[Path, ...] = ()) -> Path:
    names = numbered_names(requested) if generated else iter([requested])
    actual = publish(data, names, protected=protected, numbered=generated)
    result().saved(kind, actual, data)
    return actual


def json_artifact(kind: str, requested: Path, value: object, *, generated: bool = True) -> Path:
    import json
    return artifact(kind, requested, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"),
                    generated=generated)


class ValidationFailure(RuntimeError):
    def __init__(self, message: str, output: Path):
        super().__init__(f"{message}. Saved failed output: {output}")
        self.output = output


def aliases(path: Path, protected: Iterable[Path]) -> bool:
    for other in protected:
        if path.absolute() == other.absolute() or path.resolve() == other.resolve():
            return True
        try:
            if path.samefile(other):
                return True
        except FileNotFoundError:
            continue
    return False


def protected_path(path: Path, protected: Iterable[Path] = ()) -> bool:
    stream = _events.get()
    return aliases(path, protected) or (stream is not None and aliases(path, (stream,)))


def _plain(info: os.stat_result) -> bool:
    return bool(stat.S_ISREG(info.st_mode) and info.st_ino
                and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _matches(path: Path, identity: os.stat_result) -> bool:
    current = path.lstat()
    return _plain(current) and os.path.samestat(current, identity)


@dataclass(frozen=True)
class Destination:
    """Bind explicit replacement to the object seen before the expensive work."""
    path: Path
    parent: os.stat_result
    identity: os.stat_result | None
    digest: bytes | None

    @classmethod
    def capture(cls, path: Path) -> Destination:
        parent = path.parent.stat()
        try:
            info = path.lstat()
        except FileNotFoundError:
            return cls(path, parent, None, None)
        if not _plain(info) or info.st_nlink != 1:
            raise ValueError("Unsafe replacement destination")
        with path.open("rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise OSError("Publication destination changed")
            digest = hashlib.file_digest(stream, "sha256").digest()
        return cls(path, parent, info, digest)

    def verify(self, path: Path) -> None:
        if path != self.path or not os.path.samestat(path.parent.stat(), self.parent):
            raise OSError("Publication directory changed")
        if self.identity is not None:
            current = Destination.capture(path)
            if (current.identity is None or not os.path.samestat(current.identity, self.identity)
                    or current.identity.st_mtime_ns != self.identity.st_mtime_ns
                    or current.digest != self.digest or not _matches(path, self.identity)):
                raise OSError("Publication destination changed")


def exclusive_move(source: Path, destination: Path) -> None:
    """Use the native no-replace rename; unsupported platforms must fail closed."""
    import ctypes as ct

    if os.name != "posix" or sys.platform not in {"linux", "darwin"}:
        raise OSError(errno.ENOTSUP, "No exclusive rename")
    libc = ct.CDLL(None, use_errno=True)
    args = os.fsencode(source), os.fsencode(destination)
    if sys.platform == "linux" and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, args[0], -100, args[1], 1)  # AT_FDCWD, RENAME_NOREPLACE
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(*args, 4)  # RENAME_EXCL
    else:
        raise OSError(errno.ENOSYS, "No exclusive rename")
    if result:
        code = ct.get_errno()
        raise OSError(code, os.strerror(code))


def _publish_no_clobber(temporary: Path, destination: Path) -> bool | None:
    """Never copy into a visible final path. Return True only for a successful link."""
    if sys.platform != "win32":
        try:
            exclusive_move(temporary, destination)
            return None
        except OSError as exc:
            if exc.errno not in {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}:
                raise
    try:
        os.link(temporary, destination)
    except OSError as exc:
        if sys.platform != "win32" or not (
            getattr(exc, "winerror", None) in {1, 5, 50, 120}
            or exc.errno in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}
        ):
            raise
        # Windows rename is a no-replace move within this directory.
        os.rename(temporary, destination)
        return None
    return True


def _hook(event: str, path: Path) -> None:
    """Deterministic interruption boundary for filesystem tests."""


@dataclass
class Stage:
    path: Path
    identity: os.stat_result
    parent: os.stat_result
    published: os.stat_result | None = None
    _linked_to: Path | None = field(default=None, init=False)

    @classmethod
    def write(cls, path: Path, data: bytes, *,
              register: Callable[[Stage], None] | None = None) -> Stage:
        parent = path.parent.stat()
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
        try:
            stage = cls(path, os.fstat(fd), parent)
        except BaseException:
            os.close(fd)
            raise
        try:
            try:
                stream = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)
                raise
            with stream:
                if register:
                    register(stage)
                _hook("opened", path)
                if stream.write(data) != len(data):
                    raise OSError("Incomplete stage write")
                stream.flush()
                os.fsync(stream.fileno())
            stage.verify(data)
            return stage
        except BaseException:
            stage.retire()
            raise

    def commit(self, destination: Path, operation: Callable[[Path, Path], bool | None]) -> None:
        if not _matches(self.path, self.identity):
            raise OSError("Publication stage changed")
        if os.name == "nt":
            linked = False

            def publish(source: Path, target: Path) -> None:
                nonlocal linked
                linked = operation(source, target) is True

            self.published = windows.track_publication(
                self.path, destination, (self.identity.st_dev, self.identity.st_ino), publish,
            )
            self._linked_to = None
            if linked:
                # Unlike a move, a hard link must keep the original file ID.
                if not os.path.samestat(self.published, self.identity):
                    raise OSError("Publication destination changed")
                self._linked_to = destination
        else:
            operation(self.path, destination)

    def verify(self, data: bytes, published: Path | None = None) -> None:
        path = published or self.path
        expected = self.published if published is not None and self.published is not None else self.identity
        if (not os.path.samestat(path.parent.stat(), self.parent)
                or not _matches(path, expected)
                or (published is None and path.lstat().st_nlink != 1)
                or path.read_bytes() != data or not _matches(path, expected)):
            raise OSError("Publication file changed")

    def player_permissions(self, published: Path) -> None:
        """Apply the parent default and umask only to the proven player file."""
        if sys.platform == "win32" or os.name != "posix":
            return
        try:
            # Never change process umask in a concurrent translator. An empty
            # exclusive sibling measures inherited permissions without content.
            probe = published.parent / f".nyx-{secrets.token_hex(16)}.mode"
            parent = published.parent.stat()
            with probe.open("xb") as stream:
                identity = os.fstat(stream.fileno())
            Stage(probe, identity, parent).retire()
            if published.lstat().st_nlink == 2:
                self.retire()  # a successful POSIX link fallback still owns the staged name
            with published.open("rb") as player:
                current = os.fstat(player.fileno())
                if os.path.samestat(current, self.identity) and current.st_nlink == 1:
                    os.fchmod(player.fileno(), identity.st_mode & 0o666)
        except OSError:
            pass  # A read-only destination keeps the private mode.

    def retire(self) -> None:
        """Best effort. Never fall back to removing an unverified pathname."""
        if self.published is not None and self.published.st_nlink == 1 and self._linked_to is None:
            return  # A Windows move consumed this name. Never revisit a reused path.
        try:
            if not os.path.samestat(self.path.parent.stat(), self.parent):
                return
            if os.name == "nt":
                handle = windows.pin(self.path, deleting=True, directory=False)
                try:
                    info = windows.inspect(handle, stage=True)
                    # Some SMB shares report one link even for a successful
                    # hard link. Recheck the other name before disposal.
                    if self._linked_to is not None and not _matches(self._linked_to, self.identity):
                        return
                    if (info.device, info.inode) == (self.identity.st_dev, self.identity.st_ino):
                        windows.dispose(handle)
                finally:
                    windows.close(handle)
            elif os.name == "posix" and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW"):
                directory = os.open(self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY") | getattr(os, "O_NOFOLLOW"))
                try:
                    info_posix = os.stat(self.path.name, dir_fd=directory, follow_symlinks=False)
                    if (os.path.samestat(os.fstat(directory), self.parent) and _plain(info_posix)
                            and os.path.samestat(info_posix, self.identity)):
                        os.unlink(self.path.name, dir_fd=directory)
                finally:
                    os.close(directory)
        except (OSError, ValueError, NotImplementedError):
            pass


def sibling(directory: Path, data: bytes) -> Stage:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return Stage.write(directory.resolve(strict=True) / f".nyx-{secrets.token_hex(16)}.tmp", data)


def promote(stage: Stage, data: bytes, candidates: Iterable[Path], *,
            replacement: Destination | None = None, protected: tuple[Path, ...] = (),
            validate: Callable[[Path], None] | None = None,
            recheck: Callable[[], None] | None = None, numbered: bool = False) -> Path:
    if validate:
        validate(stage.path)
    claims = result().folder_names if numbered and replacement is None else None
    for path in candidates:
        if claims is not None and not claims.claim(path):
            continue
        _hook("before_publish", path)
        if recheck:
            recheck()
        if protected_path(path, protected):
            if numbered and replacement is None:
                continue
            raise ValueError("Cannot replace a protected file")
        stage.verify(data)
        if not os.path.samestat(path.parent.stat(), stage.parent):
            raise OSError("Publication directory changed")
        actual = stage.path.with_name(path.name)
        if replacement:
            replacement.verify(path)
        control.before_publish()
        if replacement and replacement.identity is not None:
            stage.commit(actual, os.replace)
        else:
            try:
                stage.commit(actual, _publish_no_clobber)
            except FileExistsError:
                if numbered and replacement is None:
                    continue
                raise
        _hook("published", path)
        stage.verify(data, path)
        if path.suffix.lower() in {".srt", ".ass", ".ssa", ".webvtt", ".vtt"} and (
            validate is not None or stage.path.suffix == ".pending"
        ):
            stage.player_permissions(path)
        return path
    raise FileExistsError("No free publication name")


def publish(data: bytes, candidates: Iterable[Path], *, replacement: Destination | None = None,
            protected: tuple[Path, ...] = (), validate: Callable[[Path], None] | None = None,
            recheck: Callable[[], None] | None = None, numbered: bool = False) -> Path:
    from itertools import chain
    names = iter(candidates)
    first = next(names)
    stage = sibling(first.parent, data)
    try:
        return promote(stage, data, chain((first,), names), replacement=replacement,
                       protected=protected, validate=validate, recheck=recheck, numbered=numbered)
    finally:
        stage.retire()


def _record_srt(digest: str, kind: str, evidence: Result, progress=None) -> None:
    from nyx_ai_translator.subtitles.credits import remember

    try:
        remember(digest, kind)
    except Exception:
        evidence.warn("Subtitle saved. Could not record local SRT evidence. Future nyx-only runs "
                      "may not recognize this file.", progress)


def translated(path: Path, data: bytes, extension: str, general: dict, progress) -> None:
    from nyx_ai_translator.subtitles.credits import export_credit, portable_label

    evidence = result()
    evidence.saved("failed-output" if extension.startswith(".failed.") else "translated-output", path, data)
    if extension == ".srt":
        _, note = export_credit(general)
        note = note.strip()
        if not portable_label(note):
            _record_srt(evidence.hashes["translated-output"], "custom" if note else "off", evidence, progress)


def review_names(base: Path) -> Iterator[Path]:
    stem = re.sub(r"\.reviewed(?:-\d+)?$", "", base.stem, flags=re.IGNORECASE)
    for number in range(1, 10001):
        part = "reviewed" if number == 1 else f"reviewed-{number}"
        yield base.with_name(f"{stem}.{part}{base.suffix}")


def reviewed(doc: SubtitleDocument, text: str, candidates: Iterable[Path], *,
             protected: tuple[Path, ...], recheck: Callable[[], None],
             replacement: Destination | None = None, numbered: bool = False,
             expected: dict[str, str], preserve_markup: bool = False) -> tuple[Path, SubtitleDocument]:
    """Validate the actual staged player bytes. Never reopen a final path for cleanup."""
    from nyx_ai_translator.subtitles import parse_subtitle_text

    from nyx_ai_translator.subtitles import credits

    credit_id = credits.authored_credit_id(doc)
    if credit_id and credit_id in expected:
        raise ValueError("Review cannot edit the generated translator credit")

    reference = doc
    if doc.format == "srt":
        text = credits.without_marker(text)
        original = "\n".join(doc.original_lines)
        clean = credits.without_marker(original)
        if clean != original:
            reference = parse_subtitle_text(clean, doc.input_ext)
    data = doc.serialize(text).encode("utf-8-sig")
    parsed: list[SubtitleDocument] = []

    def validate(stage: Path) -> None:
        from nyx_ai_translator.subtitles.integrity import structure_errors
        actual = parse_subtitle_text(stage.read_bytes().decode("utf-8-sig"), doc.input_ext)
        errors = structure_errors(reference, actual, expected, preserve_markup=preserve_markup)
        if errors:
            raise ValueError("reviewed subtitle validation: " + "; ".join(errors))
        parsed.append(actual)

    path = publish(data, candidates, replacement=replacement, protected=protected,
                   validate=validate, recheck=recheck, numbered=numbered)
    verified = parsed[0]
    verified.source_sha256 = hashlib.sha256(data).hexdigest()
    if doc.format == "srt":
        kind = credits.provenance(doc)
        if kind and not credits.portable_label(credits.srt_label(verified)):
            label = credits.srt_label(doc)
            custom = kind in {"custom", "marker"} and label and label.strip() and label == credits.srt_label(verified)
            _record_srt(verified.source_sha256, "custom" if custom else "off", result())
    return path, verified
