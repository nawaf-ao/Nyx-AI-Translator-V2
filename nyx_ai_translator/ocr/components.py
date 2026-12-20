"""Consent-based, checksum-verified native OCR component management."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from collections.abc import Iterator
import hashlib
import json
import os
import platform
import shutil
import ssl
import sys
import subprocess
import tempfile
import time
import urllib.request
from urllib.parse import urlparse
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, TypeVar

from nyx_ai_translator.storage.leases import lease
from nyx_ai_translator.storage import ownership, publication, removal, windows
from . import managed
from .languages import OcrLanguage, supported_ocr_languages
from nyx_ai_translator.diagnostics import record_event, record_exception


TESSDATA_BEST_COMMIT = "e12c65a915945e4c28e237a9b52bc4a8f39a0cec"
DEFAULT_WINDOWS_OCR_LANGUAGE_CODE = "eng"

_WINDOWS_TRANSIENT_FILE_ERRORS = frozenset({5, 32, 33})
_WINDOWS_FILE_RETRY_ATTEMPTS = 20
_WINDOWS_FILE_RETRY_DELAY = 0.5
_T = TypeVar("_T")
_ALLOWED_COMPONENT_HOSTS = frozenset({"github.com", "raw.githubusercontent.com", "www.7-zip.org"})


class OcrComponentError(RuntimeError):
    """Base error for missing, corrupt, or failed OCR components."""


class OcrComponentConsentRequired(OcrComponentError):
    """Raised when a required network/install action has not been approved."""


@dataclass(frozen=True)
class ComponentSpec:
    name: str
    version: str
    url: str
    size: int
    digest: str
    digest_kind: str = "sha256"


@dataclass(frozen=True)
class InstalledComponent:
    spec: ComponentSpec
    path: Path
    sha256: str


@dataclass(frozen=True)
class TesseractRuntime:
    executable: Path
    version: str
    managed: bool


WINDOWS_TESSERACT = ComponentSpec(
    name="tesseract-windows-x64-installer",
    version="5.5.0.20241111",
    url=(
        "https://github.com/tesseract-ocr/tesseract/releases/download/5.5.0/"
        "tesseract-ocr-w64-setup-5.5.0.20241111.exe"
    ),
    size=21_381_872,
    digest="f3fc4236425b690c8be756f35793f77394ee004be0a6460a440c754d892f68bc",
)

# Keep the upstream component version unchanged for provenance. The layout
# generation is separate so repair installs bypass legacy runtimes that may
# have inherited inaccessible temporary-extractor ACLs.
WINDOWS_TESSERACT_RUNTIME_LAYOUT = f"{WINDOWS_TESSERACT.version}-nyx2"

WINDOWS_7ZIP_X64 = ComponentSpec(
    name="7zip-windows-x64-installer",
    version="25.01",
    url="https://www.7-zip.org/a/7z2501-x64.exe",
    size=1_643_509,
    digest="78afa2a1c773caf3cf7edf62f857d2a8a5da55fb0fff5da416074c0d28b2b55f",
)

# Extracted locally from the SHA-256 verified WINDOWS_7ZIP_X64 package.
_HELPER_SHA256 = {
    "7z.exe": "4cd7d776c686427226a151789d2d61f0b2ed2c392148cc4e69c0238362fafecf",
    "7z.dll": "5bd20fb38499d95c39594f41d4781b6181b3304b7f1f4d06b0182f514e7eaa74",
}

_MODEL_BLOBS: dict[str, tuple[int, str]] = {
    "ara": (12_603_724, "4b687c7d54c86cf6219aebe781b47284fd5d41f0"),
    "chi_sim": (13_077_423, "da7fa49ded2895ebe974c6ea3a6cc1af8595f1af"),
    "chi_tra": (12_985_735, "c1dd109cd5bbec27381f578e9a425cef88466244"),
    "deu": (8_628_461, "6dd654880db617f3edfa00bc2ed9c9e3107b8fd0"),
    "eng": (15_400_601, "176dc3220de7db34d3b3aecbfa42043a6038348b"),
    "fra": (3_972_885, "f73e7dec0669dbac6443d8f83054b8b2a3146729"),
    "ita": (8_863_635, "8a09dcab553d22307b8110af0848ed71e5560cc8"),
    "jpn": (14_330_109, "d2a8eab80ba3aba7654ac789b82f70b64d1cf051"),
    "kor": (12_528_128, "c82615b5228c9981c33a0985b32224d97b7fb43a"),
    "por": (8_159_939, "01743fdba931e706f79d86620ce18424036220f2"),
    "rus": (15_301_764, "702e3c43c863cf3325002c9d2cc38045e01314a9"),
    "spa": (13_570_187, "18ceb5679049d25f9e5486a1571359829530e7e0"),
    "tur": (7_456_265, "297ecddbccd5e597037d2be34043bb0a0c53f3be"),
}


def model_spec(tesseract_code: str) -> ComponentSpec:
    try:
        size, digest = _MODEL_BLOBS[tesseract_code]
    except KeyError as exc:
        raise OcrComponentError(f"No pinned OCR model is available for {tesseract_code!r}") from exc
    filename = f"{tesseract_code}.traineddata"
    return ComponentSpec(
        name=filename,
        version=TESSDATA_BEST_COMMIT,
        url=(
            "https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/"
            f"{TESSDATA_BEST_COMMIT}/{filename}"
        ),
        size=size,
        digest=digest,
        digest_kind="git-sha1",
    )


def _hash_file(path: Path, spec: ComponentSpec) -> tuple[str, str]:
    sha256 = hashlib.sha256()
    if spec.digest_kind == "git-sha1":
        primary = hashlib.sha1(
            f"blob {spec.size}\0".encode("ascii"), usedforsecurity=False,
        )
    elif spec.digest_kind == "sha256":
        primary = hashlib.sha256()
    else:
        raise OcrComponentError(f"Unsupported component digest kind: {spec.digest_kind}")
    size = 0
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            sha256.update(chunk)
            primary.update(chunk)
    if size != spec.size:
        raise OcrComponentError(f"{spec.name} has size {size}; expected {spec.size}")
    actual = primary.hexdigest().lower()
    if actual != spec.digest.lower():
        raise OcrComponentError(
            f"{spec.name} failed {spec.digest_kind} verification: {actual} != {spec.digest.lower()}"
        )
    return actual, sha256.hexdigest()


def verify_component(path: str | Path, spec: ComponentSpec) -> InstalledComponent:
    component_path = Path(path)
    if not component_path.is_file():
        raise OcrComponentError(f"OCR component is missing: {component_path}")
    _, sha256 = _hash_file(component_path, spec)
    return InstalledComponent(spec, component_path, sha256)


def _open_url(url: str) -> BinaryIO:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_COMPONENT_HOSTS:
        raise OcrComponentError("OCR components may only be downloaded from Nyx's pinned HTTPS hosts")
    request = urllib.request.Request(url, headers={"User-Agent": "Nyx-AI-Translator/0.4"})
    context = None
    try:
        import certifi

        context = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        context = ssl.create_default_context()
    return urllib.request.urlopen(request, timeout=60, context=context)  # type: ignore[return-value]  # nosec B310


def download_component(
    spec: ComponentSpec,
    destination: str | Path,
    *,
    allow_download: bool,
    open_url: Callable[[str], BinaryIO] = _open_url,
) -> InstalledComponent:
    destination = Path(destination).expanduser().absolute()
    if os.path.lexists(destination):
        try:
            installed = verify_component(destination, spec)
        except OcrComponentError as verification_error:
            raise OcrComponentError(
                f"{verification_error}. Move the invalid cached file {destination.name} out of the OCR components "
                "folder, then retry with downloads enabled or supply a verified copy."
            ) from verification_error
        record_event(
            "ocr",
            "ocr.component.ready",
            stage="ocr-components",
            status="completed",
            tool=spec.name,
            tool_version=spec.version,
            component_ready=True,
        )
        return installed
    if allow_download is not True:
        exc = OcrComponentConsentRequired(
            f"OCR component {spec.name} is missing and downloads are disabled. "
            "GUI: enable 'Allow Nyx-managed OCR components/language model download if missing'. "
            "CLI: rerun without --ocr-no-download after reviewing the requested component."
        )
        record_exception(
            "ocr",
            "ocr.component.blocked",
            exc,
            stage="ocr-components",
            tool=spec.name,
            tool_version=spec.version,
            component_ready=False,
        )
        raise exc
    record_event(
        "ocr",
        "ocr.component.download_started",
        stage="ocr-components",
        status="started",
        tool=spec.name,
        tool_version=spec.version,
        component_ready=False,
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    register = destination.parent.name == "downloads"
    try:
        with managed.writing(destination, register=register) as (stage, output):
            size = 0
            digest = hashlib.sha256()
            with open_url(spec.url) as response:
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > spec.size:
                        raise OcrComponentError(f"{spec.name} exceeds its pinned size")
                    if register:
                        digest.update(chunk)
                        managed.authorize_write(stage, size, digest.hexdigest())
                    if output.write(chunk) != len(chunk):
                        raise OSError("Short OCR download write")
            managed.finish(stage, output)
            before = ownership.stamp(stage.path.lstat())
            with managed.pinned(stage.path.parent, entries={stage.path: before}):
                installed = verify_component(stage.path, spec)
            if ownership.stamp(stage.path.lstat()) != before:
                raise OcrComponentError("OCR download changed after verification")
            managed.promote(stage, destination, register=register)
            installed = InstalledComponent(spec, destination, installed.sha256)
        metadata = {
            "name": spec.name,
            "version": spec.version,
            "source": spec.url,
            "size": spec.size,
            "verified_digest_kind": spec.digest_kind,
            "verified_digest": spec.digest,
            "sha256": installed.sha256,
        }
        metadata_path = destination.with_name(destination.name + ".component.json")
        if not os.path.lexists(metadata_path):
            data = (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode("utf-8")
            managed.publish(metadata_path, data, register=register)
        record_event(
            "ocr",
            "ocr.component.download_completed",
            stage="ocr-components",
            status="completed",
            tool=spec.name,
            tool_version=spec.version,
            component_ready=True,
        )
        return installed
    except Exception as exc:
        record_exception(
            "ocr",
            "ocr.component.download_failed",
            exc,
            stage="ocr-components",
            tool=spec.name,
            tool_version=spec.version,
            component_ready=False,
        )
        raise


def ensure_language_model(
    language: OcrLanguage,
    components_dir: str | Path,
    *,
    allow_download: bool,
) -> InstalledComponent:
    spec = model_spec(language.tesseract_code)
    destination = Path(components_dir) / "tessdata" / spec.name
    return download_component(spec, destination, allow_download=allow_download)


def find_language_model(
    language: OcrLanguage,
    components_dir: str | Path,
) -> InstalledComponent | None:
    """Return a verified installed language model without downloading it."""
    spec = model_spec(language.tesseract_code)
    destination = Path(components_dir) / "tessdata" / spec.name
    try:
        return verify_component(destination, spec)
    except (OcrComponentError, OSError):
        return None


def find_system_language_model(
    language: OcrLanguage,
    runtime: TesseractRuntime | None = None,
) -> InstalledComponent | None:
    """Find language data supplied by the native OS package manager."""
    filename = language.model_filename
    roots: list[Path] = []
    prefix = os.environ.get("TESSDATA_PREFIX")
    if prefix:
        roots.extend((Path(prefix), Path(prefix) / "tessdata"))
    if runtime is not None:
        executable_dir = runtime.executable.resolve().parent
        roots.extend((
            executable_dir / "tessdata",
            executable_dir.parent / "share" / "tessdata",
        ))
    if platform.system().casefold() == "darwin":
        roots.extend((Path("/opt/homebrew/share/tessdata"), Path("/usr/local/share/tessdata")))
    elif platform.system().casefold() == "linux":
        roots.extend((Path("/usr/share/tessdata"), Path("/usr/local/share/tessdata")))
        roots.extend(Path("/usr/share/tesseract-ocr").glob("*/tessdata"))
    elif platform.system().casefold() == "windows":
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        roots.append(program_files / "Tesseract-OCR" / "tessdata")
    seen: set[Path] = set()
    for root in roots:
        candidate = root.expanduser() / filename
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        sha256 = hashlib.sha256(resolved.read_bytes()).hexdigest()
        spec = ComponentSpec(filename, "system", resolved.as_uri(), resolved.stat().st_size, sha256)
        return InstalledComponent(spec, resolved, sha256)
    return None


def resolve_language_model(
    language: OcrLanguage,
    components_dir: str | Path,
    runtime: TesseractRuntime,
    *,
    allow_download: bool,
) -> InstalledComponent:
    """Prefer verified Nyx data, then native data, then an approved download."""
    return (
        find_language_model(language, components_dir)
        or find_system_language_model(language, runtime)
        or ensure_language_model(language, components_dir, allow_download=allow_download)
    )


def _is_retryable_windows_file_error(exc: OSError) -> bool:
    return os.name == "nt" and getattr(exc, "winerror", None) in _WINDOWS_TRANSIENT_FILE_ERRORS


def _retry_windows_file_action(
    action: Callable[[], _T],
    *,
    attempts: int = _WINDOWS_FILE_RETRY_ATTEMPTS,
    delay: float = _WINDOWS_FILE_RETRY_DELAY,
) -> _T:
    """Retry short-lived Windows executable-image and sharing locks."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    if delay < 0:
        raise ValueError("delay cannot be negative")
    for attempt in range(attempts):
        try:
            return action()
        except OSError as exc:
            if not _is_retryable_windows_file_error(exc) or attempt == attempts - 1:
                raise
            time.sleep(delay)
    raise AssertionError("unreachable retry state")


def _remove_tree_with_windows_retry(plan: ownership.Plan) -> None:
    """Only retire the entries from this private extraction, never a later listing."""
    def remove() -> None:
        for path in list(plan.entries):
            if not os.path.lexists(path):
                plan.entries.pop(path)
        outcome = removal.remove(plan, delete_root=True, verify=lambda: None)
        # A sharing violation after the first removal is reported as partial.
        # Retry only the surviving identities from the original manifest.
        if outcome.status == "busy" or (sys.platform == "win32" and outcome.status == "partial"):
            error = PermissionError("OCR helper in use")
            if sys.platform == "win32":
                error.winerror = 32
            raise error
    _retry_windows_file_action(remove)


def _best_effort_remove_locked_helper(plan: ownership.Plan) -> None:
    try:
        _remove_tree_with_windows_retry(plan)
    except OSError as exc:
        if not _is_retryable_windows_file_error(exc):
            raise


def _is_file_with_windows_retry(path: Path) -> bool:
    return _retry_windows_file_action(path.is_file)


def _runtime_version(executable: Path) -> str | None:
    try:
        completed = _retry_windows_file_action(
            lambda: subprocess.run(
                [str(executable), "--version"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=15, check=False,
            )
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    first = (completed.stdout or completed.stderr).splitlines()
    return first[0].strip() if first else None


def find_tesseract_runtime(components_dir: str | Path) -> TesseractRuntime | None:
    components_dir = Path(components_dir)
    managed = components_dir / "runtime" / WINDOWS_TESSERACT_RUNTIME_LAYOUT / "tesseract.exe"
    candidates: list[tuple[Path, bool]] = [(managed, True)]
    discovered = shutil.which("tesseract")
    if discovered:
        candidates.append((Path(discovered), False))
    if os.name == "nt":
        candidates.extend([
            (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR" / "tesseract.exe", False),
            (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Tesseract-OCR" / "tesseract.exe", False),
        ])
    seen: set[str] = set()
    for executable, is_managed in candidates:
        key = str(executable).casefold()
        if key in seen or not _is_file_with_windows_retry(executable):
            continue
        seen.add(key)
        version = _runtime_version(executable)
        if version:
            return TesseractRuntime(executable, version, is_managed)
    return None


def download_windows_runtime_installer(
    components_dir: str | Path,
    *,
    allow_download: bool,
) -> InstalledComponent:
    return _bootstrap(Path(components_dir), WINDOWS_TESSERACT,
                      "tesseract-ocr-w64-setup-5.5.0.20241111.exe", allow_download)


def _bootstrap(root: Path, spec: ComponentSpec, name: str, allow_download: bool) -> InstalledComponent:
    root = root.expanduser()
    target = managed.resource(root, "downloads")
    with lease(target), managed.serialize(target / name, "download"):
        legacy = root / "downloads" / name
        # A cached third-party location is read-only. Never enroll it by use.
        if os.path.lexists(legacy) and legacy.parent != target:
            return download_component(spec, legacy, allow_download=False)
        if allow_download is True or os.path.lexists(target):
            try:
                target = managed.location(root, "downloads", create=allow_download is True)
            except (OSError, ValueError) as exc:
                raise OcrComponentError("Use a dedicated, unredirected OCR components folder.") from exc
        managed.reconcile(target / name)
        managed.reconcile(target / (name + ".component.json"))
        return download_component(spec, target / name, allow_download=allow_download)


def download_windows_extractor(
    components_dir: str | Path,
    *,
    allow_download: bool,
    machine_name: str,
) -> InstalledComponent:
    # Use the x64 bootstrap on both Windows x64 and Windows 11 ARM64. Windows
    # 11 ARM64 supports x64 application emulation, while Windows bsdtar corrupts
    # files when it expands the upstream 25.01 ARM64 NSIS installer (CRC errors),
    # producing a 7z.exe that fails with WinError 193. The pinned x64 installer
    # expands cleanly and is then used only to unpack the Tesseract payload.
    del machine_name
    spec = WINDOWS_7ZIP_X64
    return _bootstrap(Path(components_dir), spec, Path(spec.url).name, allow_download)


@contextmanager
def _verified_input(source: Path, spec: ComponentSpec, directory: Path) -> Iterator[Path]:
    """Bind the actual executable input to the pin, independent of the download path."""
    source = source.absolute()
    with managed.pinned(source.parent, entries={source: ownership.stamp(source.lstat())}):
        with source.open("rb") as stream:
            data = stream.read(spec.size + 1)
    if spec.digest_kind != "sha256" or len(data) != spec.size or hashlib.sha256(data).hexdigest() != spec.digest.lower():
        raise OcrComponentError(f"{spec.name} failed pinned extraction verification")
    stage = publication.Stage.write(directory / ("setup.exe" if spec is WINDOWS_TESSERACT else "helper.exe"), data)
    try:
        expected = ownership.stamp(stage.path.lstat())
        with managed.pinned(directory, entries={stage.path: expected}):
            stage.verify(data)
            yield stage.path
    finally:
        stage.retire()


@contextmanager
def _scratch(parent: Path) -> Iterator[Path]:
    parent.mkdir(parents=True, exist_ok=True)
    with managed.pinned(parent):
        root = Path(tempfile.mkdtemp(prefix=".nyx-", dir=parent)).absolute()
        plan = ownership.Plan.at(root)
        try:
            with managed.pinned(root):
                yield root
        finally:
            # Unknown or redirected children deliberately prevent removal.
            removal.remove(plan, delete_root=True, verify=lambda: None)


@contextmanager
def _extraction_output(root: Path, cleanup: ExitStack) -> Iterator[ownership.Plan]:
    """Capture one producer's output before releasing its directory pin, even on failure."""
    root.mkdir(mode=0o700)
    plan = ownership.Plan.at(root)
    with managed.pinned(root):
        completed = False
        try:
            yield plan
            completed = True
        finally:
            try:
                snapshot = ownership.scan(root)
                if snapshot.parents != plan.parents:
                    raise OcrComponentError("OCR extraction directory changed")
            except (OSError, ValueError, OcrComponentError):
                # Never re-scan a rejected output later to obtain cleanup authority.
                if completed:
                    raise  # Otherwise preserve the original runner failure.
            else:
                plan.entries = snapshot.entries
                cleanup.callback(_best_effort_remove_locked_helper, plan)


def _extract_windows_runtime(
    installer: Path,
    extractor_installer: Path,
    runtime_dir: Path,
) -> int:
    """Keep both pins through the tools, including for direct bootstrap callers."""
    with ExitStack() as stack:
        for path, spec in ((installer, WINDOWS_TESSERACT), (extractor_installer, WINDOWS_7ZIP_X64)):
            path = path.absolute()
            stack.enter_context(managed.pinned(path.parent, entries={path: ownership.stamp(path.lstat())}))
            verify_component(path, spec)
        return _unpack_runtime(installer.absolute(), extractor_installer.absolute(), runtime_dir.absolute())


def _unpack_runtime(installer: Path, extractor_installer: Path, runtime_dir: Path) -> int:
    tar = shutil.which("tar.exe") or shutil.which("tar")
    if not tar:
        return 5
    with _scratch(runtime_dir.parent) as temporary, ExitStack() as cleanup:
        extractor_dir = temporary / "7zip"
        payload_dir = temporary / "runtime"
        with _extraction_output(extractor_dir, cleanup) as helper:
            unpack = subprocess.run(
                [tar, "-xf", str(extractor_installer), "-C", str(extractor_dir)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
            )
        if unpack.returncode != 0:
            return unpack.returncode
        seven_zip = extractor_dir / "7z.exe"
        with managed.pinned(extractor_dir, entries=helper.entries), _extraction_output(payload_dir, cleanup) as payload:
            for filename, expected in _HELPER_SHA256.items():
                binary = extractor_dir / filename
                if (binary not in helper.entries or helper.entries[binary].directory
                        or hashlib.sha256(binary.read_bytes()).hexdigest() != expected):
                    raise OcrComponentError("OCR extraction helper verification failed")
            unpack = subprocess.run(
                [str(seven_zip), "x", "-y", f"-o{payload_dir}", str(installer)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False,
            )
        if unpack.returncode not in {0, 1}:
            return unpack.returncode
        executable = payload_dir / "tesseract.exe"
        if executable not in payload.entries or payload.entries[executable].directory:
            return 3
        # Use fresh destination files so the runtime inherits the local ACLs.
        with managed.pinned(payload_dir, entries=payload.entries):
            runtime_dir.mkdir(mode=0o700, exist_ok=True)
            with managed.pinned(runtime_dir):
                if any(runtime_dir.iterdir()):
                    raise OcrComponentError("Expected empty OCR staging directory")
                for path, identity in payload.entries.items():
                    relative = path.relative_to(payload_dir)
                    if relative.parts[0].casefold() in {"$pluginsdir", "tesseract-uninstall.exe"}:
                        continue
                    target = runtime_dir / relative
                    if identity.directory:
                        target.mkdir()
                    else:
                        with path.open("rb") as source, target.open("xb") as output:
                            shutil.copyfileobj(source, output)
        return 0


def _require_free_runtime(destination: Path) -> None:
    if os.path.lexists(destination):
        raise OcrComponentError("An existing OCR runtime was preserved. Inspect the runtime folder before retrying.")


def _install_verified(
    installer: Path, extractor: Path, destination: Path,
    runner: Callable[[Path, Path, Path], int],
) -> TesseractRuntime:
    destination = destination.absolute()
    _require_free_runtime(destination)
    with _scratch(destination.parent) as work, ExitStack() as cleanup:
        staging = work / destination.name
        with _verified_input(installer, WINDOWS_TESSERACT, work) as setup, \
                _verified_input(extractor, WINDOWS_7ZIP_X64, work) as helper, \
                _extraction_output(staging, cleanup) as tree:
            code = runner(setup, helper, staging)
        if code != 0:
            raise OcrComponentError(f"Tesseract portable extraction exited with code {code}")
        executable = staging / "tesseract.exe"
        if executable not in tree.entries or tree.entries[executable].directory:
            raise OcrComponentError("Missing staged Tesseract runtime")
        with managed.pinned(staging, entries=tree.entries):
            version = _runtime_version(executable)
            if not version or ownership.scan(staging) != tree:
                raise OcrComponentError("Tesseract staged runtime validation failed")
            with executable.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").digest()

        def promote() -> ownership.Stamp:
            _require_free_runtime(destination)
            if ownership.scan(staging) != tree:
                raise OcrComponentError("Staged runtime changed")
            # The Windows rename never replaces an occupied directory.
            if sys.platform == "win32":
                moved = windows.track_publication(staging, destination, tree.parents[-1][:2],
                                                  os.rename, directory=True)
                return ownership.stamp(moved)
            os.rename(staging, destination)
            return tree.parents[-1]

        installed = _retry_windows_file_action(promote)
        cleanup.pop_all()  # The tree is installed. Never clean a re-used staging name.
        # Open child handles prevent a directory rename on Windows. If the
        # directory ID changed, verify its executable by content under pin.
        final = destination / executable.name
        current = ownership.stamp(final.lstat())
        with managed.pinned(destination, entries={final: current}):
            if (ownership.stamp(destination.lstat()) != installed
                    or (installed == tree.parents[-1] and current != tree.entries[executable])):
                raise OcrComponentError("Promoted runtime changed")
            with final.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").digest() != digest:
                    raise OcrComponentError("Promoted runtime changed")
        return TesseractRuntime(final, version, True)


def ensure_tesseract_runtime(
    components_dir: str | Path,
    *,
    allow_download: bool,
    allow_install: bool,
    installer_runner: Callable[[Path, Path, Path], int] = _extract_windows_runtime,
    platform_name: str | None = None,
    machine_name: str | None = None,
) -> TesseractRuntime:
    existing = find_tesseract_runtime(components_dir)
    if existing is not None:
        return existing
    current_platform = (platform_name or platform.system()).casefold()
    current_machine = (machine_name or platform.machine()).casefold()
    if current_platform != "windows" or current_machine not in {
        "amd64", "x86_64", "arm64", "aarch64",
    }:
        raise OcrComponentError(
            "No compatible Tesseract 5 runtime was found. Windows x64 and Windows "
            "11 ARM64 are supported; Linux/macOS require the native tesseract package."
        )
    if allow_install is not True:
        raise OcrComponentConsentRequired(
            "Tesseract 5 is missing. Windows runtime installation requires explicit confirmation. "
            "Save installation permission in Settings or use --ocr-install-runtime. "
            "Downloads are separate and only needed for missing components."
        )
    root = Path(components_dir).expanduser()
    runtime_dir = root / "runtime" / WINDOWS_TESSERACT_RUNTIME_LAYOUT
    # Check inside the install lock before acquiring either download. Keep
    # the final no-replace check too, since other programs do not take this lock.
    with managed.serialize(runtime_dir, "install"), lease(managed.resource(root, "downloads")):
        existing = find_tesseract_runtime(components_dir)
        if existing is not None:
            return existing
        _require_free_runtime(runtime_dir)
        installer = download_windows_runtime_installer(root, allow_download=allow_download)
        extractor = download_windows_extractor(
            root,
            allow_download=allow_download,
            machine_name=current_machine,
        )
        try:
            return _install_verified(installer.path, extractor.path, runtime_dir, installer_runner)
        except (OSError, ValueError) as exc:
            raise OcrComponentError("Cannot verify or promote OCR runtime safely.") from exc


def ensure_standard_windows_ocr(
    components_dir: str | Path,
    *,
    allow_download: bool,
    allow_install: bool,
) -> tuple[TesseractRuntime, InstalledComponent]:
    """Provision the Windows OCR runtime and Nyx's default English model."""
    runtime = ensure_tesseract_runtime(
        components_dir,
        allow_download=allow_download,
        allow_install=allow_install,
    )
    language = next(
        item for item in supported_ocr_languages()
        if item.tesseract_code == DEFAULT_WINDOWS_OCR_LANGUAGE_CODE
    )
    model = ensure_language_model(
        language,
        components_dir,
        allow_download=allow_download,
    )
    return runtime, model


def validate_model_manifest() -> None:
    missing = sorted({language.tesseract_code for language in supported_ocr_languages()} - set(_MODEL_BLOBS))
    if missing:
        raise OcrComponentError(f"Pinned OCR model manifest is missing: {', '.join(missing)}")
