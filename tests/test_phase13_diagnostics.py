from __future__ import annotations

import json
import logging
import threading
import urllib.error
import zipfile
import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.providers import http as provider_http
from nyx_ai_translator.diagnostics import (
    DEFAULT_BACKUP_COUNT,
    DEFAULT_MAX_BYTES,
    DIAGNOSTICS_SCHEMA_VERSION,
    classify_exception,
    close_diagnostics,
    configure_diagnostics,
    configuration_error,
    diagnostic_context,
    export_support_bundle,
    flush_diagnostics,
    new_support_id,
    record_event,
    record_exception,
    safe_event_fields,
    sanitize_diagnostic_text,
    support_bundle_preview,
)


@pytest.fixture(autouse=True)
def _close_shared_logger():
    close_diagnostics()
    yield
    close_diagnostics()


def test_gate0_version_and_support_id_contract() -> None:
    assert core.VERSION == "0.22.0"
    identifier = new_support_id()
    assert identifier.startswith("NYX-")
    assert len(identifier.split("-")) == 3
    assert len(identifier.rsplit("-", 1)[1]) == 8


def test_gate1_configures_bounded_human_and_structured_logs(tmp_path: Path) -> None:
    paths = configure_diagnostics(tmp_path, {"providers": {"x": {"api_key": "SECRET-API-1234"}}})
    logger = logging.getLogger("nyx")
    assert len(logger.handlers) == 2
    for handler in logger.handlers:
        assert handler.maxBytes == DEFAULT_MAX_BYTES
        assert handler.backupCount == DEFAULT_BACKUP_COUNT

    with diagnostic_context(run_id="run-test", job_id="job-test", request_id="req-test"):
        payload = record_event(
            "provider",
            "provider.request.completed",
            stage="translation",
            status="completed",
            provider="openrouter",
            model="example/model",
            request_count=1,
            duration_ms=125,
        )
    flush_diagnostics()

    assert paths.human_log.is_file()
    assert paths.event_log.is_file()
    event = json.loads(paths.event_log.read_text(encoding="utf-8").splitlines()[-1])
    assert event == payload
    assert event["schema_version"] == DIAGNOSTICS_SCHEMA_VERSION
    assert event["run_id"] == "run-test"
    assert event["job_id"] == "job-test"
    assert event["request_id"] == "req-test"
    assert "dialogue" not in event


def test_gate1_redacts_credentials_paths_urls_emails_and_ips(tmp_path: Path) -> None:
    secret = "SECRET-API-1234"
    configure_diagnostics(tmp_path, {"providers": {"x": {"api_key": secret}}})
    legacy = logging.getLogger("nyx")
    legacy.warning(
        "key=%s path=C:\\Users\\Private\\movie.srt email=person@example.com "
        "host=192.0.2.42 url=https://example.test/path?token=abc",
        secret,
    )
    flush_diagnostics()
    combined = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (tmp_path / "nyx.log", tmp_path / "nyx-events.jsonl")
    )
    assert secret not in combined
    assert "Private" not in combined
    assert "person@example.com" not in combined
    assert "192.0.2.42" not in combined
    assert "token=abc" not in combined
    assert "[REDACTED]" in combined
    assert "[PATH]" in combined
    assert "[EMAIL]" in combined
    assert "[IP]" in combined
    assert "[URL]" in combined


def test_gate1_rejects_unreviewed_event_fields() -> None:
    with pytest.raises(ValueError, match="unsupported diagnostic field"):
        safe_event_fields({"subtitle_text": "private dialogue"})
    with pytest.raises(ValueError, match="unsupported diagnostic field"):
        safe_event_fields({"api_key": "secret"})
    with pytest.raises(ValueError, match="unsupported diagnostic field"):
        safe_event_fields({"input_path": "C:\\private\\movie.srt"})


def test_gate1_exception_records_static_classification_not_raw_message(tmp_path: Path) -> None:
    configure_diagnostics(tmp_path)
    canary = "PRIVATE-SUBTITLE-CANARY"
    support_id, summary = record_exception(
        "pipeline",
        "translation.failed",
        ValueError(canary),
        stage="validation",
    )
    flush_diagnostics()
    logs = (tmp_path / "nyx.log").read_text(encoding="utf-8")
    events = (tmp_path / "nyx-events.jsonl").read_text(encoding="utf-8")
    assert support_id in logs
    assert canary not in logs + events
    assert summary == "The supplied input could not be validated"
    event = json.loads(events.splitlines()[-1])
    assert event["fields"]["error_category"] == "invalid_input"
    assert event["fields"]["error_class"] == "ValueError"


@pytest.mark.parametrize(
    ("exc", "category"),
    [
        (RuntimeError("provider HTTP 401"), "authentication"),
        (RuntimeError("provider HTTP 429"), "rate_limit"),
        (TimeoutError("timed out"), "timeout"),
        (PermissionError("private details"), "permission"),
        (FileNotFoundError("private details"), "missing_file"),
        (RuntimeError("needs-ocr: private details"), "ocr"),
    ],
)
def test_gate1_exception_classification(exc: BaseException, category: str) -> None:
    assert classify_exception(exc)[0] == category


def test_gate1_context_is_thread_isolated_and_unicode_safe(tmp_path: Path) -> None:
    configure_diagnostics(tmp_path)
    failures: list[Exception] = []

    def worker(number: int) -> None:
        try:
            with diagnostic_context(run_id=f"run-{number}", job_id=f"job-{number}"):
                record_event(
                    "worker",
                    "worker.completed",
                    stage="test",
                    status="completed",
                    language="العربية",
                    cue_count=number,
                )
        except Exception as exc:  # pragma: no cover - asserted below
            failures.append(exc)

    threads = [threading.Thread(target=worker, args=(number,)) for number in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    flush_diagnostics()
    assert failures == []
    events = [
        json.loads(line)
        for line in (tmp_path / "nyx-events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    observed = {(item["run_id"], item["job_id"]) for item in events}
    assert observed == {(f"run-{number}", f"job-{number}") for number in range(20)}


def test_gate1_sanitizer_is_bounded() -> None:
    result = sanitize_diagnostic_text("x" * 900, limit=100)
    assert len(result) == 100
    assert result.endswith("…")


def test_gate1_unavailable_log_directory_never_blocks_translation(tmp_path: Path) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("occupied", encoding="utf-8")
    paths = configure_diagnostics(blocked)
    assert paths.directory == blocked.resolve()
    assert configuration_error() in {"FileExistsError", "NotADirectoryError"}
    # The event is safely discarded through a NullHandler.
    record_event(
        "pipeline",
        "translation.started",
        stage="translation",
        status="started",
        cue_count=10,
    )


def test_gate2_pipeline_events_never_include_path_or_dialogue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_diagnostics(tmp_path / "logs")
    source = tmp_path / "PRIVATE-MOVIE-TITLE.srt"
    source.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nPRIVATE-DIALOGUE-CANARY\n",
        encoding="utf-8",
    )
    output = tmp_path / "translated.srt"

    def translate(*_args, **_kwargs):
        output.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nمرحبا\n",
            encoding="utf-8-sig",
        )
        return output

    monkeypatch.setattr(core, "translate_subtitle_file", translate)
    assert core.translate_input_file(
        source, "auto", "ar", "free:auto", core.default_config()
    ) == output
    flush_diagnostics()
    raw = (tmp_path / "logs" / "nyx-events.jsonl").read_text(encoding="utf-8")
    events = [json.loads(line) for line in raw.splitlines()]
    assert [event["event"] for event in events] == [
        "translation.started",
        "translation.completed",
    ]
    assert "PRIVATE-MOVIE-TITLE" not in raw
    assert "PRIVATE-DIALOGUE-CANARY" not in raw
    assert "مرحبا" not in raw


def test_gate2_gui_failed_job_persists_support_id_without_raw_error(
    tmp_path: Path,
) -> None:
    configure_diagnostics(tmp_path / "logs")
    source = tmp_path / "private.srt"
    source.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nPRIVATE-CUE\n",
        encoding="utf-8",
    )
    secret_error = "provider HTTP 401 PRIVATE-PROVIDER-BODY"

    def fail(*_args, **_kwargs):
        raise RuntimeError(secret_error)

    database = tmp_path / "jobs.sqlite3"
    service = GuiJobService(
        core.default_config,
        fail,
        db_path=database,
    )
    spec = GuiJobSpec.from_mapping({
        "input_path": str(source),
        "input_mode": "subtitle",
        "provider": "free:auto",
        "source_language": "auto",
        "target_languages": ["ar"],
    })
    queued = service.submit(spec, enqueue=False)
    completed = service.run_pending(queued.id)
    assert completed.state.value == "failed"
    assert completed.support_id.startswith("NYX-")
    assert completed.public()["support_id"] == completed.support_id
    service.shutdown()

    reopened = GuiJobService(
        core.default_config,
        fail,
        db_path=database,
        recover_interrupted=False,
    )
    restored = reopened.get(queued.id)
    assert restored is not None
    assert restored.support_id == completed.support_id
    flush_diagnostics()
    raw = (tmp_path / "logs" / "nyx-events.jsonl").read_text(encoding="utf-8")
    assert completed.support_id in raw
    assert "PRIVATE-PROVIDER-BODY" not in raw
    assert "PRIVATE-CUE" not in raw
    reopened.shutdown()


def test_gate2_provider_http_failure_has_status_without_url_or_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_diagnostics(tmp_path / "logs")
    private_url = "https://user:password@example.test/private?token=SECRET"

    def fail(*_args, **_kwargs):
        raise urllib.error.HTTPError(
            private_url, 429, "PRIVATE-RESPONSE-BODY", {}, None
        )

    monkeypatch.setattr("nyx_ai_translator.providers.http.open_provider_request", fail)
    with pytest.raises(core.ProviderError):
        provider_http.json_http(
            private_url,
            {"private": "PRIVATE-PROMPT"},
            max_retries=0,
        )
    flush_diagnostics()
    raw = (tmp_path / "logs" / "nyx-events.jsonl").read_text(encoding="utf-8")
    assert private_url not in raw
    assert "SECRET" not in raw
    assert "PRIVATE-RESPONSE-BODY" not in raw
    assert "PRIVATE-PROMPT" not in raw
    events = [json.loads(line) for line in raw.splitlines()]
    assert events[-1]["fields"]["error_category"] == "rate_limit"


def test_gate2_all_required_instrumentation_choke_points_are_present() -> None:
    root = Path(__file__).parents[1]
    expected = {
        "nyx_ai_translator/core.py": ("translation.started", "batch.completed"),
        "nyx_ai_translator/gui/jobs.py": ("gui.job.state", "gui.job.failed"),
        "nyx_ai_translator/providers/http.py": ("provider.http.post.started", "provider.http.post.retrying"),
        "nyx_ai_translator/media/probe.py": ("media.probe.started", "media.probe.completed"),
        "nyx_ai_translator/media/extract.py": ("media.extraction.started", "media.extraction.completed"),
        "nyx_ai_translator/ocr/components.py": ("ocr.component.download_started", "ocr.component.download_failed"),
        "nyx_ai_translator/ocr/tesseract.py": ("ocr.tesseract.started", "ocr.tesseract.completed"),
        "nyx_ai_translator/projects/store.py": ("project.created", "project.job.recorded"),
        "nyx_ai_translator/agent/service.py": ("agent.action.started", "agent.action.completed"),
        "install-windows-full.ps1": ("installer.started", "installer.completed"),
    }
    for relative, markers in expected.items():
        content = (root / relative).read_text(encoding="utf-8-sig")
        for marker in markers:
            assert marker in content, f"{relative} lacks {marker}"


def test_gate4_support_bundle_excludes_every_private_canary(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    configured_secret = "CONFIGURED-SECRET-CANARY"
    configure_diagnostics(
        log_dir,
        {"providers": {"example": {"api_key": configured_secret}}},
    )
    with diagnostic_context(
        run_id="run-safe", job_id="job-safe", request_id="request-safe"
    ):
        record_event(
            "pipeline",
            "translation.completed",
            stage="translation",
            status="completed",
            provider="free:auto",
            model="safe-model",
            cue_count=10,
            request_count=10,
        )
    # Legacy logs may receive arbitrary text, but raw human logs are never put
    # into a support bundle.
    logging.getLogger("nyx").warning(
        "PRIVATE-LEGACY-CANARY %s C:\\Users\\Private\\movie.srt",
        configured_secret,
    )
    flush_diagnostics()
    job = {
        "id": "job-safe",
        "state": "failed",
        "support_id": "NYX-20260725-ABCDEF12",
        "summary": {
            "input_path": "C:\\Users\\Private\\PRIVATE-FILENAME-CANARY.srt",
            "provider": "openrouter",
            "model": "safe-model",
            "input_mode": "subtitle",
            "target_languages": ["ar"],
        },
        "error": "PRIVATE-ERROR-CANARY",
        "events": [{
            "sequence": 1,
            "state": "failed",
            "message": "PRIVATE-DIALOGUE-CANARY",
            "progress_current": 1,
            "progress_total": 10,
        }],
        "usage": {
            "request_count": 1,
            "input_tokens": 100,
            "output_tokens": 50,
            "PRIVATE-USAGE-CANARY": "never-copy",
        },
        "artifacts": {"output": "C:\\PRIVATE-ARTIFACT-CANARY.srt"},
    }
    destination = tmp_path / "nyx-support.zip"
    exported = export_support_bundle(
        destination,
        log_dir=log_dir,
        app_version="0.12.0",
        readiness={
            "requirements": {"python": True, "ffmpeg": True},
            "providers": [{
                "slug": "openrouter",
                "provider": "openrouter",
                "model": "safe-model",
                "readiness": "ready",
                "certification": "tested",
                "api_key": configured_secret,
                "endpoint": "https://private.example/token",
            }],
            "PRIVATE-READINESS-CANARY": "never-copy",
        },
        job=job,
    )
    assert exported == destination.resolve()
    with zipfile.ZipFile(exported) as archive:
        names = set(archive.namelist())
        assert {
            "README.txt",
            "system.json",
            "readiness.json",
            "privacy.json",
            "events/application.jsonl",
            "selected-job.json",
            "manifest.json",
        }.issubset(names)
        combined = b"\n".join(archive.read(name) for name in names)
        for canary in (
            configured_secret,
            "PRIVATE-LEGACY-CANARY",
            "PRIVATE-FILENAME-CANARY",
            "PRIVATE-ERROR-CANARY",
            "PRIVATE-DIALOGUE-CANARY",
            "PRIVATE-USAGE-CANARY",
            "PRIVATE-ARTIFACT-CANARY",
            "PRIVATE-READINESS-CANARY",
            "private.example",
        ):
            assert canary.encode() not in combined
        manifest = json.loads(archive.read("manifest.json"))
        for entry in manifest["files"]:
            content = archive.read(entry["name"])
            assert len(content) == entry["size"]
            assert hashlib.sha256(content).hexdigest() == entry["sha256"]


def test_gate4_support_preview_is_explicit_about_inclusions_and_exclusions(
    tmp_path: Path,
) -> None:
    configure_diagnostics(tmp_path)
    record_event(
        "cli", "cli.started", stage="startup", status="started", version="0.12.0"
    )
    flush_diagnostics()
    preview = support_bundle_preview(tmp_path)
    assert preview["application_events"] == 1
    assert preview["selected_job_included"] is False
    assert any("subtitle dialogue" in item for item in preview["excluded"])
    assert any("structured application events" in item for item in preview["included"])


def test_gate3_cli_diagnostics_and_bundle_export(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    close_diagnostics()
    log_dir = tmp_path / "cli-logs"
    assert core.main([
        "--log-dir", str(log_dir),
        "--diagnostics",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["version"] == core.VERSION
    assert payload["logging_available"] is True
    assert Path(payload["log_directory"]) == log_dir.resolve()

    destination = tmp_path / "cli-support.zip"
    assert core.main([
        "--log-dir", str(log_dir),
        "--export-support-bundle", str(destination),
    ]) == 0
    assert Path(capsys.readouterr().out.strip()) == destination.resolve()
    with zipfile.ZipFile(destination) as archive:
        assert "privacy.json" in archive.namelist()


def test_gate3_gui_exposes_logs_open_preview_and_export(
    tmp_path: Path,
) -> None:
    log_dir = tmp_path / "gui-logs"
    configure_diagnostics(log_dir)
    opened: list[Path] = []
    app = create_app(
        session_token="phase13",
        config_loader=core.default_config,
        job_db_path=tmp_path / "gui.sqlite3",
        folder_opener=lambda path: opened.append(path),
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/").status_code == 200
        status = client.get("/api/diagnostics").json()
        assert status["logging"]["available"] is True
        assert Path(status["logging"]["directory"]) == log_dir.resolve()
        assert status["logging"]["max_bytes_per_file"] == DEFAULT_MAX_BYTES
        assert status["logging"]["backup_count_per_log"] == DEFAULT_BACKUP_COUNT
        assert status["logging"]["last_write_unix"] is not None

        response = client.post("/api/diagnostics/open-logs", json={})
        assert response.status_code == 200
        assert opened == [log_dir.resolve()]

        preview = client.get("/api/diagnostics/support-preview").json()
        assert preview["selected_job_included"] is False
        destination = tmp_path / "gui-support.zip"
        exported = client.post(
            "/api/diagnostics/export",
            json={"export_path": str(destination)},
        )
        assert exported.status_code == 200
        assert Path(exported.json()["path"]) == destination.resolve()
        assert destination.is_file()


def test_gate4_bundle_skips_corrupt_oversized_and_unreviewed_log_records(
    tmp_path: Path,
) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    configured_secret = "BUNDLE-SECRET-CANARY"
    configure_diagnostics(
        log_dir,
        {"providers": {"example": {"api_key": configured_secret}}},
    )
    close_diagnostics()
    event_log = log_dir / "nyx-events.jsonl"
    valid = {
        "timestamp": "2026-07-25T00:00:00Z",
        "level": "INFO",
        "component": "pipeline",
        "event": "translation.completed",
        "stage": "translation",
        "status": "completed",
        "fields": {
            "provider": "free:auto",
            "cue_count": 10,
            "api_key": configured_secret,
            "subtitle_text": "PRIVATE-DIALOGUE-CANARY",
        },
    }
    event_log.write_text(
        "{not-json}\n"
        + json.dumps({"fields": {"model": "PRIVATE-INCOMPLETE-CANARY"}})
        + "\n"
        + ("x" * 20_001)
        + "\n"
        + json.dumps(valid)
        + "\n",
        encoding="utf-8",
    )
    destination = export_support_bundle(
        tmp_path / "corrupt-log-support.zip",
        log_dir=log_dir,
        app_version="0.12.0",
    )
    with zipfile.ZipFile(destination) as archive:
        combined = b"\n".join(archive.read(name) for name in archive.namelist())
        events = archive.read("events/application.jsonl").splitlines()
    assert len(events) == 1
    assert b"free:auto" in events[0]
    for canary in (
        configured_secret,
        "PRIVATE-DIALOGUE-CANARY",
        "PRIVATE-INCOMPLETE-CANARY",
    ):
        assert canary.encode() not in combined


def test_gate3_gui_support_controls_are_accessible_and_wired() -> None:
    root = Path(__file__).parents[1]
    html = (root / "nyx_ai_translator/gui/static/index.html").read_text(encoding="utf-8")
    script = (root / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")
    for identifier in (
        "openLogsFolder",
        "exportSupportBundle",
        "supportBundlePath",
        "supportBundlePrivacy",
        "jobSupportActions",
        "copyJobSupportId",
        "exportJobSupportBundle",
    ):
        assert f'id="{identifier}"' in html
        assert f'$("#{identifier}")' in script
    assert 'data-picker-kind="support-export"' in html
    assert "/api/diagnostics/export" in script
    assert "navigator.clipboard.writeText" in script
