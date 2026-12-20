from __future__ import annotations

import hashlib
import io
import json
import platform
import shutil
import subprocess
import urllib.error
import zipfile
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from nyx_ai_translator import core
from nyx_ai_translator.diagnostics import (
    close_diagnostics,
    configure_diagnostics,
    export_support_bundle,
    flush_diagnostics,
    record_exception,
)
from nyx_ai_translator.media.extract import extract_embedded_subtitle
from nyx_ai_translator.media.probe import ffprobe_subtitle_tracks
from nyx_ai_translator.models import ProviderError, SubtitleTrack
from nyx_ai_translator.ocr.components import (
    ComponentSpec,
    InstalledComponent,
    OcrComponentConsentRequired,
    TesseractRuntime,
    download_component,
)
from nyx_ai_translator.ocr.languages import OcrLanguage
from nyx_ai_translator.ocr.models import OcrRequest, OcrResult
from nyx_ai_translator.ocr.tesseract import OcrRecognitionError, run_tesseract_tsv
from nyx_ai_translator.pipeline.checkpoint import load_checkpoint
from nyx_ai_translator.providers import http as provider_http


@pytest.fixture(autouse=True)
def _close_shared_logger():
    close_diagnostics()
    yield
    close_diagnostics()


class _Response:
    def __init__(self, body: bytes, status: int = 200):
        self.body = body
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return self.body


def _events(log_dir: Path) -> list[dict[str, Any]]:
    flush_diagnostics()
    return [
        json.loads(line)
        for line in (log_dir / "nyx-events.jsonl").read_text(
            encoding="utf-8-sig"
        ).splitlines()
    ]


@pytest.mark.parametrize(
    ("status", "provider_category", "diagnostic_category"),
    [
        (401, "authentication", "authentication"),
        (403, "authentication", "authentication"),
        (404, "provider-http", "not_found"),
        (500, "provider-unavailable", "provider_unavailable"),
        (503, "provider-unavailable", "provider_unavailable"),
    ],
)
def test_gate5_provider_http_statuses_are_classified_without_private_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    provider_category: str,
    diagnostic_category: str,
) -> None:
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    private_url = "https://user:pass@example.test/private?token=PRIVATE-TOKEN"

    def fail(*_args, **_kwargs):
        raise urllib.error.HTTPError(
            private_url,
            status,
            "PRIVATE-PROVIDER-BODY",
            {},
            None,
        )

    monkeypatch.setattr("nyx_ai_translator.providers.http.open_provider_request", fail)
    with pytest.raises(ProviderError) as caught:
        provider_http.json_http(
            private_url,
            {"text": "PRIVATE-SUBTITLE-CANARY"},
            max_retries=0,
        )
    assert caught.value.category == provider_category
    events = _events(log_dir)
    failure = events[-1]
    assert failure["event"] == "provider.http.post.failed"
    assert failure["fields"]["http_status"] == status
    assert failure["fields"]["error_category"] == diagnostic_category
    assert failure["support_id"].startswith("NYX-")
    raw = (log_dir / "nyx-events.jsonl").read_text(encoding="utf-8")
    for canary in (
        private_url,
        "PRIVATE-TOKEN",
        "PRIVATE-PROVIDER-BODY",
        "PRIVATE-SUBTITLE-CANARY",
    ):
        assert canary not in raw


def test_gate5_rate_limit_retries_then_fails_with_one_support_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    calls = 0

    def fail(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise urllib.error.HTTPError(
            "https://example.test",
            429,
            "PRIVATE-RATE-LIMIT-BODY",
            {"Retry-After": "0"},
            None,
        )

    monkeypatch.setattr("nyx_ai_translator.providers.http.open_provider_request", fail)
    delays: list[float] = []
    with pytest.raises(ProviderError, match="rate limit") as caught:
        provider_http.json_http(
            "https://example.test",
            {"text": "PRIVATE-PROMPT"},
            max_retries=1,
            sleeper=delays.append,
        )
    assert caught.value.category == "rate-limit"
    assert calls == 2
    assert delays == [0.0]
    events = _events(log_dir)
    assert [item["event"] for item in events] == [
        "provider.http.post.started",
        "provider.http.post.retrying",
        "provider.http.post.started",
        "provider.http.post.failed",
    ]
    assert events[-1]["fields"]["error_category"] == "rate_limit"


@pytest.mark.parametrize(
    ("failure", "expected_category"),
    [
        (TimeoutError("PRIVATE-TIMEOUT-CANARY"), "delivery-uncertain"),
        (urllib.error.URLError(TimeoutError("PRIVATE-CONNECT-CANARY")), "network"),
        (
            urllib.error.URLError("PRIVATE-NETWORK-CANARY"),
            "network",
        ),
    ],
)
def test_gate5_provider_network_failures_are_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
    expected_category: str,
) -> None:
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    monkeypatch.setattr(
        "nyx_ai_translator.providers.http.open_provider_request",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(failure),
    )
    with pytest.raises(ProviderError) as caught:
        provider_http.json_http(
            "https://example.test",
            {"text": "PRIVATE-PROMPT"},
            max_retries=0,
        )
    assert caught.value.category == expected_category
    events = _events(log_dir)
    assert events[-1]["fields"]["error_category"] == expected_category.replace("-", "_")
    assert "PRIVATE-" not in (
        log_dir / "nyx-events.jsonl"
    ).read_text(encoding="utf-8")


def test_gate5_malformed_provider_json_is_typed_and_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    monkeypatch.setattr(
        "nyx_ai_translator.providers.http.open_provider_request",
        lambda *_args, **_kwargs: _Response(b"{PRIVATE-MALFORMED"),
    )
    with pytest.raises(ProviderError) as caught:
        provider_http.json_http(
            "https://example.test",
            {"text": "PRIVATE-PROMPT"},
            max_retries=2,
        )
    assert caught.value.category == "malformed-response"
    events = _events(log_dir)
    assert [event["event"] for event in events] == [
        "provider.http.post.started",
        "provider.http.post.failed",
    ]
    assert events[-1]["fields"]["error_category"] == "provider_response"
    assert "PRIVATE-" not in (
        log_dir / "nyx-events.jsonl"
    ).read_text(encoding="utf-8")


def test_gate5_missing_provider_key_has_actionable_configuration_category() -> None:
    support_id, summary = record_exception(
        "provider",
        "provider.configuration.failed",
        RuntimeError("OpenRouter API key is required"),
        stage="provider-configuration",
    )
    assert support_id.startswith("NYX-")
    assert summary == "A provider credential must be configured"


def test_gate5_ocr_consent_and_corrupt_download_are_logged_and_cleaned(
    tmp_path: Path,
) -> None:
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    content = b"good"
    spec = ComponentSpec(
        "test-model",
        "1",
        "https://example.test/test-model",
        len(content),
        hashlib.sha256(content).hexdigest(),
    )
    destination = tmp_path / "components" / "test-model"
    with pytest.raises(OcrComponentConsentRequired):
        download_component(spec, destination, allow_download=False)
    with pytest.raises(Exception, match="verification"):
        download_component(
            spec,
            destination,
            allow_download=True,
            open_url=lambda _url: io.BytesIO(b"evil"),
        )
    assert not destination.exists()
    assert not destination.with_name(destination.name + ".part").exists()
    events = _events(log_dir)
    assert [event["event"] for event in events] == [
        "ocr.component.blocked",
        "ocr.component.download_started",
        "ocr.component.download_failed",
    ]
    assert all(event.get("support_id", "").startswith("NYX-") for event in (events[0], events[2]))


def test_gate5_tesseract_timeout_is_typed_and_content_free(
    tmp_path: Path,
) -> None:
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    runtime = TesseractRuntime(tmp_path / "tesseract", "test", True)
    spec = ComponentSpec("eng.traineddata", "test", "https://example.test", 0, "")
    model = InstalledComponent(spec, tmp_path / "eng.traineddata", "")
    language = OcrLanguage("en", "eng", "English")

    def timeout(command, **_kwargs):
        raise subprocess.TimeoutExpired(command, 0.01, output=b"PRIVATE-OCR")

    with pytest.raises(OcrRecognitionError, match="timed out"):
        run_tesseract_tsv(
            Image.new("RGB", (10, 10), "black"),
            runtime,
            model,
            language,
            page_segmentation_mode=6,
            timeout_seconds=0.01,
            runner=timeout,
        )
    events = _events(log_dir)
    assert [event["event"] for event in events] == [
        "ocr.tesseract.started",
        "ocr.tesseract.failed",
    ]
    assert events[-1]["fields"]["error_category"] == "ocr"
    assert "PRIVATE-OCR" not in (
        log_dir / "nyx-events.jsonl"
    ).read_text(encoding="utf-8")


def test_gate5_low_confidence_ocr_completion_records_only_warning_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nyx_ai_translator.ocr import pipeline

    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    source = tmp_path / "source.sup"
    source.write_bytes(b"not-read-by-test")
    result = OcrResult(
        OcrRequest(source, "eng"),
        [],
        "tesseract",
        warnings=["PRIVATE-LOW-CONFIDENCE-DETAIL"],
    )
    monkeypatch.setattr(
        pipeline,
        "_run_native_pgs_ocr_impl",
        lambda *_args, **_kwargs: result,
    )
    assert pipeline.run_native_pgs_ocr(
        source,
        tmp_path / "movie.mkv",
        SubtitleTrack(2, 0, None, "hdmv_pgs_subtitle", "eng"),
        {"language": "English"},
    ) is result
    events = _events(log_dir)
    assert [event["event"] for event in events] == [
        "ocr.pipeline.started",
        "ocr.pipeline.completed",
    ]
    assert events[-1]["fields"]["warning_count"] == 1
    assert "PRIVATE-LOW-CONFIDENCE-DETAIL" not in (
        log_dir / "nyx-events.jsonl"
    ).read_text(encoding="utf-8")


def test_gate5_media_probe_and_extraction_failures_are_actionable(
    tmp_path: Path,
) -> None:
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    video = tmp_path / "PRIVATE-MOVIE-CANARY.mkv"
    video.write_bytes(b"not-media")
    with pytest.raises(RuntimeError, match="ffprobe not found"):
        ffprobe_subtitle_tracks(
            video,
            find_executable_func=lambda _tool: None,
        )
    invalid_json = subprocess.CompletedProcess(
        args=["ffprobe"],
        returncode=0,
        stdout="{PRIVATE-FFPROBE-CANARY",
        stderr="",
    )
    with pytest.raises(RuntimeError, match="invalid JSON"):
        ffprobe_subtitle_tracks(
            video,
            find_executable_func=lambda _tool: "ffprobe",
            run_command_func=lambda *_args, **_kwargs: invalid_json,
        )
    track = SubtitleTrack(2, 0, None, "subrip", "eng")
    with pytest.raises(RuntimeError, match="executable not found"):
        extract_embedded_subtitle(
            video,
            track,
            tmp_path / "extract",
            find_executable_func=lambda _tool: None,
        )
    events = _events(log_dir)
    failures = [event for event in events if event["status"] == "failed"]
    assert len(failures) == 3
    assert all(event.get("support_id", "").startswith("NYX-") for event in failures)
    raw = (log_dir / "nyx-events.jsonl").read_text(encoding="utf-8")
    assert "PRIVATE-MOVIE-CANARY" not in raw
    assert "PRIVATE-FFPROBE-CANARY" not in raw


def test_gate5_corrupt_pgs_extraction_never_creates_a_false_output(
    tmp_path: Path,
) -> None:
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    video = tmp_path / "movie.mkv"
    video.write_bytes(b"media")
    track = SubtitleTrack(2, 0, None, "hdmv_pgs_subtitle", "eng")

    def corrupt_output(command, **_kwargs):
        Path(command[-1]).write_bytes(b"PRIVATE-CORRUPT-PGS")
        return subprocess.CompletedProcess(command, 0, "", "")

    with pytest.raises(RuntimeError, match="extracted PGS subtitle"):
        extract_embedded_subtitle(
            video,
            track,
            tmp_path / "extract",
            find_executable_func=lambda tool: "ffmpeg" if tool == "ffmpeg" else None,
            run_command_func=corrupt_output,
        )
    events = _events(log_dir)
    assert events[-1]["event"] == "media.extraction.failed"
    assert events[-1]["support_id"].startswith("NYX-")
    assert "PRIVATE-CORRUPT-PGS" not in (
        log_dir / "nyx-events.jsonl"
    ).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("empty.srt", b""),
        ("invalid-time.srt", b"1\n99:99:99,000 --> 00:00:01,000\nHello\n"),
        ("no-events.ass", b"[Script Info]\nTitle: malformed\n"),
        (
            "bad-encoding.srt",
            # 0xe1 is valid Windows-1252 and is intentionally supported by
            # Phase 14; 0x81 has no safe supported interpretation.
            b"1\n00:00:00,000 --> 00:00:01,000\nOl\x81\n",
        ),
    ],
)
def test_gate5_malformed_subtitles_fail_before_provider_or_output(
    tmp_path: Path,
    name: str,
    payload: bytes,
) -> None:
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    source = tmp_path / name
    source.write_bytes(payload)
    with pytest.raises(ValueError):
        core.translate_input_file(
            source,
            "auto",
            "ar",
            "free:auto",
            core.default_config(),
        )
    assert not list(tmp_path.glob("*.ar.*"))
    events = _events(log_dir)
    assert [event["event"] for event in events] == [
        "translation.started",
        "translation.failed",
    ]
    assert events[-1]["fields"]["error_category"] == "invalid_input"
    assert events[-1]["support_id"].startswith("NYX-")


@pytest.mark.parametrize(
    ("failure", "category"),
    [
        (PermissionError("PRIVATE-PERMISSION-PATH"), "permission"),
        (OSError("PRIVATE-DISK-WRITE-FAILURE"), "operating_system"),
    ],
)
def test_gate5_output_write_failures_have_no_false_output_or_temporary_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: OSError,
    category: str,
) -> None:
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    source = tmp_path / "source.srt"
    source.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nHello\n",
        encoding="utf-8",
    )

    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(core, "translate_subtitle_file", fail)
    with pytest.raises(type(failure)):
        core.translate_input_file(
            source,
            "en",
            "ar",
            "free:auto",
            core.default_config(),
        )
    assert not (tmp_path / "source.ar.srt").exists()
    assert not list(tmp_path.glob("*.tmp"))
    events = _events(log_dir)
    assert events[-1]["fields"]["error_category"] == category
    assert "PRIVATE-" not in (log_dir / "nyx-events.jsonl").read_text(
        encoding="utf-8"
    )


def test_gate5_output_collision_uses_a_new_name_without_overwriting(
    tmp_path: Path,
) -> None:
    source = tmp_path / "episode.en.srt"
    source.write_text("source", encoding="utf-8")
    first = tmp_path / "episode.ar.srt"
    first.write_text("KEEP-ME", encoding="utf-8")
    chosen = core.make_output_path(source, "ar", ".srt", overwrite=False)
    assert chosen == tmp_path / "episode.ar.2.srt"
    assert first.read_text(encoding="utf-8") == "KEEP-ME"


def test_gate5_corrupt_checkpoint_is_ignored_and_support_bundle_remains_safe(
    tmp_path: Path,
) -> None:
    log_dir = tmp_path / "logs"
    configure_diagnostics(log_dir)
    checkpoint = tmp_path / "PRIVATE-CHECKPOINT-CANARY.json"
    checkpoint.write_text("{PRIVATE-CORRUPT-CHECKPOINT", encoding="utf-8")
    assert load_checkpoint(checkpoint) == {}
    events = _events(log_dir)
    assert events[-1]["event"] == "checkpoint.ignored"
    assert events[-1]["fields"]["state"] == "corrupt"
    assert events[-1]["support_id"].startswith("NYX-")
    destination = export_support_bundle(
        tmp_path / "support.zip",
        log_dir=log_dir,
        app_version="0.12.0",
    )
    with zipfile.ZipFile(destination) as archive:
        combined = b"\n".join(archive.read(name) for name in archive.namelist())
    assert b"PRIVATE-CHECKPOINT-CANARY" not in combined
    assert b"PRIVATE-CORRUPT-CHECKPOINT" not in combined


@pytest.mark.skipif(platform.system() != "Windows", reason="Windows installer contract")
def test_gate5_windows_installer_failure_event_is_structured(
    tmp_path: Path,
) -> None:
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell is unavailable")
    common = Path(__file__).parents[1] / "windows-install-common.ps1"
    appdata = tmp_path / "appdata"
    quoted_common = str(common).replace("'", "''")
    quoted_appdata = str(appdata).replace("'", "''")
    command = (
        f"$env:APPDATA='{quoted_appdata}'; "
        f". '{quoted_common}'; "
        "Initialize-NyxInstallerDiagnostics; "
        "Write-NyxInstallerEvent -Event 'installer.failed' "
        "-Stage 'installation' -Status 'failed' "
        "-SupportId 'NYX-20260725-ABCDEF12' "
        "-Fields @{ state='failed'; ignored='PRIVATE-INSTALLER-CANARY' }"
    )
    completed = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    path = appdata / "Nyx-AI-Translator" / "logs" / "nyx-installer-events.jsonl"
    event = json.loads(path.read_text(encoding="utf-8-sig").splitlines()[-1])
    assert event["event"] == "installer.failed"
    assert event["support_id"] == "NYX-20260725-ABCDEF12"
    assert event["fields"] == {"state": "failed"}
    assert "PRIVATE-INSTALLER-CANARY" not in path.read_text(encoding="utf-8-sig")


def test_gate5_windows_first_install_reprobes_direct_python_location() -> None:
    root = Path(__file__).parents[1]
    common = (root / "windows-install-common.ps1").read_text(encoding="utf-8-sig")
    installer = (root / "install-windows-full.ps1").read_text(encoding="utf-8-sig")
    assert 'Programs\\Python\\Python312\\python.exe' in common
    assert '"running the official repair mode..."' in common
    assert '-ArgumentList (@("/repair") + $InstallArguments)' in common
    assert "foreach ($Attempt in 1..15)" in installer
    assert "Start-Sleep -Milliseconds 500" in installer
