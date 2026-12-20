from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pytest

from nyx_ai_translator.ocr import components
from nyx_ai_translator.ocr.components import (
    ComponentSpec,
    OcrComponentConsentRequired,
    OcrComponentError,
    TesseractRuntime,
    download_component,
    find_system_language_model,
    model_spec,
    resolve_language_model,
    validate_model_manifest,
    verify_component,
)
from nyx_ai_translator.ocr.languages import supported_ocr_languages


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def spec_for(data: bytes, *, git_blob: bool = False) -> ComponentSpec:
    if git_blob:
        digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        kind = "git-sha1"
    else:
        digest = hashlib.sha256(data).hexdigest()
        kind = "sha256"
    return ComponentSpec("fixture.bin", "1", "https://example.test/fixture", len(data), digest, kind)


def test_pinned_model_manifest_covers_every_supported_ocr_language():
    validate_model_manifest()
    for language in supported_ocr_languages():
        spec = model_spec(language.tesseract_code)
        assert spec.version == components.TESSDATA_BEST_COMMIT
        assert spec.url.endswith(f"/{language.tesseract_code}.traineddata")
        assert spec.digest_kind == "git-sha1"


def test_component_downloader_rejects_non_https_and_unpinned_hosts():
    with pytest.raises(components.OcrComponentError, match="pinned HTTPS hosts"):
        components._open_url("file:///tmp/fake-traineddata")
    with pytest.raises(components.OcrComponentError, match="pinned HTTPS hosts"):
        components._open_url("https://example.test/fake-traineddata")


def test_native_package_language_model_is_reused_without_download(tmp_path, monkeypatch):
    tessdata = tmp_path / "native-tessdata"
    tessdata.mkdir()
    native_model = tessdata / "eng.traineddata"
    native_model.write_bytes(b"native package model")
    monkeypatch.setenv("TESSDATA_PREFIX", str(tessdata))
    language = next(item for item in supported_ocr_languages() if item.tesseract_code == "eng")
    runtime = TesseractRuntime(tmp_path / "bin" / "tesseract", "5.5", False)

    found = find_system_language_model(language, runtime)
    assert found is not None and found.path == native_model.resolve()
    monkeypatch.setattr(components, "ensure_language_model", lambda *_a, **_k: pytest.fail("download should not run"))
    assert resolve_language_model(language, tmp_path / "managed", runtime, allow_download=True).path == native_model.resolve()


@pytest.mark.parametrize("git_blob", [False, True])
def test_download_is_atomic_and_verifies_pinned_digest(tmp_path, git_blob):
    data = b"verified component bytes"
    spec = spec_for(data, git_blob=git_blob)
    destination = tmp_path / "component" / spec.name
    installed = download_component(
        spec, destination, allow_download=True,
        open_url=lambda _url: Response(data),
    )
    assert installed.path.read_bytes() == data
    assert installed.sha256 == hashlib.sha256(data).hexdigest()
    assert not destination.with_name(destination.name + ".part").exists()
    assert destination.with_name(destination.name + ".component.json").is_file()


def test_missing_component_requires_download_consent(tmp_path):
    with pytest.raises(OcrComponentConsentRequired, match="downloads are disabled"):
        download_component(spec_for(b"data"), tmp_path / "missing.bin", allow_download=False)


def test_corrupt_existing_component_is_rejected_without_overwrite(tmp_path):
    destination = tmp_path / "component.bin"
    destination.write_bytes(b"wrong")
    with pytest.raises(OcrComponentError, match="size"):
        download_component(spec_for(b"expected"), destination, allow_download=True)
    assert destination.read_bytes() == b"wrong"


def test_failed_download_removes_partial_file(tmp_path):
    destination = tmp_path / "component.bin"
    with pytest.raises(OcrComponentError, match="size"):
        download_component(
            spec_for(b"complete"), destination, allow_download=True,
            open_url=lambda _url: Response(b"short"),
        )
    assert not destination.exists()
    assert not destination.with_name(destination.name + ".part").exists()


def test_verify_component_returns_sha256_audit_hash(tmp_path):
    data = b"audit me"
    path = tmp_path / "fixture.bin"
    path.write_bytes(data)
    installed = verify_component(path, spec_for(data, git_blob=True))
    assert installed.sha256 == hashlib.sha256(data).hexdigest()


def test_missing_runtime_requires_explicit_install_decision(tmp_path, monkeypatch):
    monkeypatch.setattr(components, "find_tesseract_runtime", lambda _root: None)
    with pytest.raises(OcrComponentConsentRequired, match="explicit confirmation"):
        components.ensure_tesseract_runtime(
            tmp_path, allow_download=True, allow_install=False,
            platform_name="Windows",
        )


@pytest.mark.parametrize("machine_name", ["AMD64", "ARM64"])
def test_runtime_installer_contract_uses_verified_download_and_checks_result(
    tmp_path, monkeypatch, machine_name,
):
    from dataclasses import replace
    for symbol, payload in (("WINDOWS_TESSERACT", b"verified"), ("WINDOWS_7ZIP_X64", b"extractor")):
        monkeypatch.setattr(components, symbol, replace(
            getattr(components, symbol), size=len(payload), digest=hashlib.sha256(payload).hexdigest()))
    installer = tmp_path / "downloads" / "setup.exe"
    installer.parent.mkdir()
    installer.write_bytes(b"verified")
    fake_component = components.InstalledComponent(
        components.WINDOWS_TESSERACT, installer, hashlib.sha256(b"verified").hexdigest(),
    )
    extractor = tmp_path / "downloads" / "7zip.exe"
    extractor.write_bytes(b"extractor")
    fake_extractor = components.InstalledComponent(
        components.WINDOWS_7ZIP_X64, extractor,
        hashlib.sha256(b"extractor").hexdigest(),
    )
    monkeypatch.setattr(components, "find_tesseract_runtime", lambda _root: None)
    monkeypatch.setattr(components, "download_windows_runtime_installer", lambda *a, **k: fake_component)
    monkeypatch.setattr(components, "download_windows_extractor", lambda *a, **k: fake_extractor)
    monkeypatch.setattr(components, "_runtime_version", lambda path: "tesseract 5.5.0" if path.name == "tesseract.exe" else None)

    def runner(path: Path, extractor_path: Path, runtime_dir: Path) -> int:
        assert path != installer and path.read_bytes() == installer.read_bytes()
        assert extractor_path != extractor and extractor_path.read_bytes() == extractor.read_bytes()
        assert runtime_dir.name == components.WINDOWS_TESSERACT_RUNTIME_LAYOUT
        assert runtime_dir.is_dir() and not list(runtime_dir.iterdir())
        (runtime_dir / "tesseract.exe").write_bytes(b"runtime")
        return 0

    runtime = components.ensure_tesseract_runtime(
        tmp_path, allow_download=True, allow_install=True,
        installer_runner=runner, platform_name="Windows",
        machine_name=machine_name,
    )
    assert runtime.managed is True
    assert runtime.version == "tesseract 5.5.0"


@pytest.mark.parametrize("machine_name", ["AMD64", "ARM64", "aarch64"])
def test_windows_extractor_uses_verified_x64_bootstrap_on_supported_architectures(
    tmp_path, monkeypatch, machine_name,
):
    captured = {}

    def download(spec, destination, *, allow_download):
        captured.update(spec=spec, destination=destination, allow_download=allow_download)
        return components.InstalledComponent(spec, Path(destination), "verified")

    monkeypatch.setattr(components, "download_component", download)
    installed = components.download_windows_extractor(
        tmp_path, allow_download=True, machine_name=machine_name,
    )

    assert captured["spec"] is components.WINDOWS_7ZIP_X64
    assert Path(captured["destination"]).name == "7z2501-x64.exe"
    assert captured["allow_download"] is True
    assert installed.spec is components.WINDOWS_7ZIP_X64


@pytest.fixture
def archives(tmp_path, monkeypatch):
    from dataclasses import replace
    monkeypatch.setattr(components, "_HELPER_SHA256", {
        "7z.exe": hashlib.sha256(b"7zip").hexdigest(),
        "7z.dll": hashlib.sha256(b"library").hexdigest(),
    })
    for name, symbol, data in (("setup.exe", "WINDOWS_TESSERACT", b"installer"),
                               ("7zip-installer.exe", "WINDOWS_7ZIP_X64", b"extractor")):
        (tmp_path / name).write_bytes(data)
        monkeypatch.setattr(components, symbol, replace(
            getattr(components, symbol), size=len(data), digest=hashlib.sha256(data).hexdigest()))


@pytest.mark.usefixtures("archives")
@pytest.mark.parametrize("extractor_returncode", [0, 1])
def test_windows_runtime_is_portably_extracted_without_system_install(
    tmp_path, monkeypatch, extractor_returncode,
):
    installer = tmp_path / "setup.exe"
    installer.write_bytes(b"installer")
    extractor = tmp_path / "7zip-installer.exe"
    extractor.write_bytes(b"extractor")
    managed_runtime = tmp_path / "components" / "runtime"

    def run(args, **_kwargs):
        returncode = 0
        if Path(args[0]).name in {"tar", "tar.exe"}:
            destination = Path(args[args.index("-C") + 1])
            (destination / "7z.exe").write_bytes(b"7zip")
            (destination / "7z.dll").write_bytes(b"library")
        elif Path(args[0]).name == "7z.exe":
            returncode = extractor_returncode
            destination = Path(next(item[2:] for item in args if item.startswith("-o")))
            (destination / "tesseract.exe").write_bytes(b"runtime")
            (destination / "required.dll").write_bytes(b"dll")
            (destination / "tesseract-uninstall.exe").write_bytes(b"uninstall")
            (destination / "$PLUGINSDIR").mkdir()
        return type("Result", (), {"returncode": returncode, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(components.subprocess, "run", run)
    monkeypatch.setattr(components.shutil, "which", lambda name: "tar.exe" if name == "tar.exe" else None)
    monkeypatch.setattr(
        components, "_runtime_version",
        lambda path: "tesseract 5.5.0" if path.name == "tesseract.exe" else None,
    )
    assert components._extract_windows_runtime(installer, extractor, managed_runtime) == 0
    assert (managed_runtime / "tesseract.exe").is_file()
    assert (managed_runtime / "required.dll").is_file()
    assert not (managed_runtime / "tesseract-uninstall.exe").exists()
    assert not (managed_runtime / "$PLUGINSDIR").exists()


@pytest.mark.usefixtures("archives")
def test_windows_runtime_rejects_bootstrap_warning_even_with_executable_shaped_payload(
    tmp_path, monkeypatch,
):
    result = type("Result", (), {"returncode": 1, "stdout": "CRC error", "stderr": ""})()

    def run(args, **_kwargs):
        destination = Path(args[args.index("-C") + 1])
        (destination / "7z.exe").write_bytes(b"corrupt executable")
        return result

    monkeypatch.setattr(components.subprocess, "run", run)
    monkeypatch.setattr(components.shutil, "which", lambda name: "tar.exe" if name == "tar.exe" else None)

    assert components._extract_windows_runtime(
        tmp_path / "setup.exe",
        tmp_path / "7zip-installer.exe",
        tmp_path / "runtime",
    ) == 1


@pytest.mark.usefixtures("archives")
def test_windows_runtime_rejects_extraction_warning_without_working_runtime(
    tmp_path, monkeypatch,
):
    class Result:
        returncode = 1
        stdout = "warning"
        stderr = ""

    def run(args, **_kwargs):
        if Path(args[0]).name in {"tar", "tar.exe"}:
            destination = Path(args[args.index("-C") + 1])
            (destination / "7z.exe").write_bytes(b"7zip")
            (destination / "7z.dll").write_bytes(b"library")
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        return Result()

    monkeypatch.setattr(components.subprocess, "run", run)
    monkeypatch.setattr(components.shutil, "which", lambda name: "tar.exe" if name == "tar.exe" else None)
    monkeypatch.setattr(components, "_runtime_version", lambda path: None)

    assert components._extract_windows_runtime(
        tmp_path / "setup.exe",
        tmp_path / "7zip-installer.exe",
        tmp_path / "runtime",
    ) == 3
