"""Creation evidence for OCR storage. Nothing here adopts an existing directory."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
import hashlib
import os
from pathlib import Path
import secrets
import sys
from typing import Any, BinaryIO, Iterator
from contextvars import ContextVar

from nyx_ai_translator.storage import ownership, publication, removal
from nyx_ai_translator.storage.leases import Lease, state_directory, state_root
from .config import MANAGED_NAMESPACE, default_component_dir


def _key(path: Path) -> str:
    return sha256(os.fsencode(os.path.normcase(str(path.absolute())))).hexdigest()


def _records() -> Path:
    root = state_directory() / "ocr-v1"
    root.mkdir(mode=0o700, exist_ok=True)
    ownership.binding(root)
    return root


@contextmanager
def serialize(path: Path, domain: str) -> Iterator[None]:
    # Bound the number of permanent rendezvous files. Different domains may nest.
    lock = _records() / f"{domain}-{_key(path)[:2]}.lock"
    held = Lease(lock, exclusive=True, create=True, queue_writer=True)
    try:
        yield
    finally:
        held.close()


@contextmanager
def pinned(folder: Path, *, entries: dict[Path, ownership.Stamp] | None = None) -> Iterator[None]:
    """Hold the directory chain and deny writes/deletes on selected Windows files."""
    plan = ownership.Plan.at(folder)
    with ExitStack() as stack:
        _, root = removal._pinned_root(stack, plan, False)
        handles = {folder: root}
        for path, expected in sorted((entries or {}).items(), key=lambda item: len(item[0].parts)):
            handles[path] = removal._open(stack, path, expected, handles[path.parent], False)
        if ownership.binding(folder) != plan.parents:
            raise ValueError("OCR directory changed")
        yield


def _record(path: Path) -> Path:
    return _records() / (_key(path) + ".proof")


def _read(path: Path) -> tuple[dict[str, object], publication.Stage]:
    record = _record(path)
    info = record.lstat()
    identity = ownership.stamp(info)
    if identity.directory or identity.size > 32768:
        raise ValueError("Invalid OCR registration")
    header, _, progress = record.read_bytes().partition(b"\n")
    data = json.loads(header)
    if (not isinstance(data, dict) or data.get("version") != 1 or data.get("key") != _key(path)
            or data.get("record") != [info.st_dev, info.st_ino]
            or not isinstance(data.get("id"), str)
            or ownership.stamp(record.lstat()) != identity):
        raise ValueError("OCR registration changed")
    data["progress"] = progress.splitlines()
    return data, publication.Stage(record, info, record.parent.stat())


def forget(path: Path) -> None:
    """Retire only our own record for a name which is no longer present."""
    if not os.path.lexists(path):
        try:
            _, stage = _read(path)
            stage.retire()
        except (OSError, ValueError, RecursionError):
            pass


def _register(path: Path, identity: ownership.Stamp, role: str, *, sibling: str = '') -> None:
    record = _record(path)
    held = Lease(record, exclusive=True, fresh=True)
    try:
        info = os.fstat(held.fd)
        data = dict(version=1, id=secrets.token_hex(16), key=_key(path), role=role,
                    record=[info.st_dev, info.st_ino], parents=ownership.binding(path.parent),
                    identity=identity, sibling=sibling)
        raw = json.dumps(data).encode("ascii")
        if os.write(held.fd, raw) != len(raw):
            raise OSError("Incomplete OCR registration")
        os.fsync(held.fd)
        held.check()
    finally:
        held.close()


def authorize_write(stage: publication.Stage, size: int, digest: str) -> None:
    """Persist the intended prefix before writing it. Never trust a later in-place edit."""
    data, proof = _read(stage.path)
    if data["role"] != "partial" or data["identity"] != list(ownership.stamp(stage.identity)):
        raise ValueError("OCR stage registration changed")
    with proof.path.open("r+b") as stream:
        if not os.path.samestat(proof.identity, os.fstat(stream.fileno())):
            raise ValueError("OCR stage registration replaced")
        # Keep the preceding and next chunk boundaries even with small reads.
        header = stream.readline().rstrip(b"\n")
        stream.seek(len(header))
        progress = data["progress"]
        if isinstance(progress, list) and progress:
            stream.write(b"\n" + progress[-1])
        stream.write(f"\n{size} {digest}".encode("ascii"))
        stream.truncate()
        stream.flush()
        os.fsync(stream.fileno())


def recorded(path: Path) -> bool:
    return os.path.lexists(_record(path))


def proven(path: Path, identity: ownership.Stamp, role: str, *, verify_bytes: bool = False) -> bool:
    try:
        data, _ = _read(path)
        recorded = data.get("identity")
        if (data.get("role") != role or not isinstance(recorded, list)
                or data.get("parents") != [list(p) for p in ownership.binding(path.parent)]):
            return False
        if role == "partial":
            if identity.directory or recorded[:3] != list(identity[:3]):
                return False
            progress = data["progress"]
            if not isinstance(progress, list):
                return False
            if not identity.size:
                return True
            prefix = f"{identity.size} ".encode("ascii")
            if not any(line.startswith(prefix) for line in progress):
                return False
            if verify_bytes:
                with path.open("rb") as stream:
                    if ownership.stamp(os.fstat(stream.fileno())) != identity:
                        return False
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                return prefix + digest.encode("ascii") in progress
            return True
        return recorded == list(identity)
    except (OSError, ValueError, RecursionError):
        return False


_blocked = ContextVar("ocr_enrollment_blocked", default=False)


def settings(values: dict[str, Any], cfg: dict[str, Any], config: Path) -> dict[str, Any]:
    """Carry only a denial into the worker, never a user's other settings."""
    # A job can explicitly enable OCR over a disabled profile. Never let it
    # use the in-memory replacements for damaged settings in that profile.
    for key in (cfg.get("_runtime") or {}).get("settings_warning_keys", ()):
        if key in {"ocr.components_dir", "ocr.confidence_threshold", "ocr.cue_timeout_seconds", "ocr.max_workers"}:
            raise ValueError(f"Invalid {key}. Review the saved OCR settings.")
    root = Path(values.get("components_dir") or default_component_dir()).expanduser()
    if root == default_component_dir():
        return values
    general = cfg.get("general") or {}
    protected = [config, *((cfg.get("projects") or {}).get("recent") or []),
                 *(general.get(key) for key in ("project_path", "glossary", "translation_memory",
                                                "cast_file", "context_file", "default_artifact_directory"))]
    for value in protected:
        if value:
            path = Path(value).expanduser().resolve()
            if root.is_relative_to(path) or path.is_relative_to(root):
                return {**values, "_block_enrollment": True}
    return values


@contextmanager
def policy(values: dict[str, Any]) -> Iterator[None]:
    token = _blocked.set(values.get("_block_enrollment") is True)
    try:
        yield
    finally:
        _blocked.reset(token)


def eligible(root: Path) -> bool:
    home = Path.home()
    broad = {home, Path.cwd(), *(home / n for n in ("Desktop", "Downloads", "Documents", "Videos"))}
    broad.update(Path(os.environ[v]) for v in ("APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "SystemRoot",
                                               "ProgramFiles", "XDG_DATA_HOME", "XDG_CONFIG_HOME") if os.getenv(v))
    if (_blocked.get() or not root.is_absolute() or ".." in root.parts or root.parent == root or root in broad
            or home.is_relative_to(root) or root.resolve() != root
            or MANAGED_NAMESPACE in root.parts):
        return False
    for protected in (state_root(), state_root(legacy=True), default_component_dir()):
        if root.is_relative_to(protected) or protected.is_relative_to(root):
            return False
    for part in (*reversed(root.parents), root):
        if os.path.lexists(part) and not ownership.stamp(part.lstat()).directory:
            return False
    return True


def _mkdir(path: Path, role: str, *, create: bool) -> None:
    if create and not os.path.lexists(path):
        forget(path)
        path.mkdir(mode=0o700)
        _register(path, ownership.stamp(path.lstat()), role)
    identity = ownership.stamp(path.lstat())
    if not identity.directory or not proven(path, identity, role):
        raise ValueError("Unregistered OCR directory")


def resource(root: Path, child: str) -> Path:
    root = root.expanduser()
    return (root if root == default_component_dir() else root / MANAGED_NAMESPACE) / child


def location(root: Path, child: str, *, create: bool = False) -> Path:
    """Only producer calls may enroll. Inventory never creates a target."""
    root = root.expanduser()
    if root == default_component_dir():
        return root / child
    if child not in {"cache", "downloads"} or not eligible(root):
        raise ValueError("Unmanaged OCR location")
    namespace = root / MANAGED_NAMESPACE
    with ExitStack() as stack:
        if create:
            stack.enter_context(serialize(root, "enroll"))
            root.mkdir(parents=True, exist_ok=True)
            stack.enter_context(pinned(root))
        _mkdir(namespace, "namespace", create=create)
        if create:
            stack.enter_context(pinned(namespace))
        _mkdir(namespace / child, child, create=create)
    return namespace / child


def cache_folder(root: Path, key: str) -> Path:
    target = location(root, "cache", create=True)
    if root == default_component_dir():
        (target / "pgs" / key[:2]).mkdir(parents=True, exist_ok=True)
    else:
        with serialize(target, "folders"), pinned(target):
            _mkdir(target / "pgs", "cache-dir", create=True)
            _mkdir(target / "pgs" / key[:2], "cache-dir", create=True)
    return target / "pgs" / key[:2]


@contextmanager
def writing(destination: Path, *, register: bool = True) -> Iterator[tuple[publication.Stage, BinaryIO]]:
    """Reserve a unique sibling. The caller holds the category reader lease."""
    parent = destination.parent
    with pinned(parent):
        path = parent / f".nyx-{secrets.token_hex(16)}.part"
        with path.open("xb") as stream:
            stage = publication.Stage(path, os.fstat(stream.fileno()), parent.stat())
            try:
                if register:
                    _register(path, ownership.stamp(stage.identity), "partial")
                yield stage, stream
            finally:
                stream.close()
                stage.retire()
                if register:
                    forget(path)


def finish(stage: publication.Stage, stream: BinaryIO) -> None:
    stream.flush()
    os.fsync(stream.fileno())
    stream.close()
    if not os.path.samestat(stage.identity, stage.path.lstat()):
        raise OSError("OCR stage replaced")


def reconcile(destination: Path) -> None:
    """Under the producer lock, finish only a witnessed two-name link publication."""
    if os.name != "posix":
        return
    try:
        info = destination.lstat()
        if not publication._plain(info) or info.st_nlink != 2:
            return
        data, _ = _read(destination)
        name = data.get("sibling")
        if not isinstance(name, str) or Path(name).name != name or name in ("", ".", "..", destination.name):
            return
        stage = destination.with_name(name)
        partial, _ = _read(stage)
        identity = ownership.Stamp(info.st_dev, info.st_ino, False, info.st_size, info.st_mtime_ns)
        if (not proven(destination, identity, "completed") or not proven(stage, identity, "partial")
                or not os.path.samestat(stage.lstat(), info)):
            return
        with destination.open("rb") as stream:
            if not os.path.samestat(os.fstat(stream.fileno()), info):
                return
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            line = f"{info.st_size} {digest}".encode("ascii")
            progress = partial["progress"]
            if not isinstance(progress, list) or line not in progress:
                return
            current = destination.lstat()
            if current.st_nlink != 2 or not os.path.samestat(current, info):
                return
            publication.Stage(stage, info, destination.parent.stat()).retire()
        forget(stage)
    except (OSError, ValueError, KeyError, RecursionError):
        return


def promote(stage: publication.Stage, destination: Path, *, register: bool = True) -> None:
    info = stage.path.lstat()
    if (not os.path.samestat(info, stage.identity) or not os.path.samestat(stage.parent, destination.parent.stat())
            or stage.path.parent != destination.parent):
        raise OSError("OCR publication changed")
    expected = ownership.stamp(info)
    if os.path.lexists(destination):
        raise FileExistsError(str(destination))
    if register:
        forget(destination)
        _register(destination, expected, "completed", sibling=stage.path.name)
    if sys.platform == "win32":
        stage.commit(destination, os.rename)  # No replacement on Windows.
        if stage.published is not None:
            moved = ownership.stamp(stage.published)
            if moved != expected:
                # The original open handle witnessed the ID change. Never
                # adopt an arbitrary destination from a new directory listing.
                if register:
                    with pinned(destination.parent, entries={destination: moved}):
                        data, proof = _read(destination)
                        if data["role"] != "completed" or data["identity"] != list(expected):
                            raise OSError("OCR publication record changed")
                        proof.retire()
                        _register(destination, moved, "completed")
                expected = moved
    else:
        publication._publish_no_clobber(stage.path, destination)
        if os.path.lexists(stage.path):
            stage.retire()
    if ownership.stamp(destination.lstat()) != expected:
        raise OSError("OCR file changed after publication")


def publish(destination: Path, data: bytes, *, register: bool = True) -> None:
    with writing(destination, register=register) as (stage, stream):
        if register:
            authorize_write(stage, len(data), sha256(data).hexdigest())
        if stream.write(data) != len(data):
            raise OSError("Short OCR write")
        finish(stage, stream)
        stage.verify(data)
        promote(stage, destination, register=register)
