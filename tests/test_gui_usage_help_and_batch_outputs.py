from __future__ import annotations

import re
import time
from pathlib import Path

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService
from nyx_ai_translator.gui.native_picker import PICKER_KINDS
from nyx_ai_translator.gui.providers import ROUTES_BY_VALUE


SRT = """1
00:00:01,000 --> 00:00:02,000
Hello, Luffy.

2
00:00:03,000 --> 00:00:04,000
Set sail for the Grand Line!
"""


def _config() -> dict:
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(enabled=True, api_key="test-key", model="test-model")
    return cfg


def _wait(service: GuiJobService, job_id: str) -> dict:
    for _ in range(300):
        job = service.get(job_id)
        if job and job.state.value in {"completed", "completed-with-warnings", "failed"}:
            return job.public()
        time.sleep(0.01)
    raise AssertionError("job did not finish")


def test_token_first_estimator_works_without_current_provider_prices(tmp_path):
    source = tmp_path / "one-piece.en.srt"
    source.write_text(SRT, encoding="utf-8")
    app = create_app(session_token="estimate", config_loader=_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        response = client.post("/api/estimate", json={
            "input_path": str(source),
            "target_languages": ["ar", "fr"],
            "provider": "openrouter",
            "batch_tokens": 900,
            "context_token_budget": 800,
            "context": "One Piece; Luffy is the captain.",
            "glossary_analysis": "ai",
            "quality": "refined",
        })
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "estimated"
    assert data["target_count"] == 2
    assert data["estimated_input_tokens"] > 0
    assert data["estimated_output_tokens"] > 0
    assert data["estimated_total_tokens"] == data["estimated_input_tokens"] + data["estimated_output_tokens"]
    assert data["components"]["ai_glossary_requests"] == 2
    assert data["estimated_provider_fee"] is None
    assert "price not entered" in data["price_basis"]


def test_free_estimate_reports_zero_provider_fee_and_image_waits_for_ocr(tmp_path):
    source = tmp_path / "one-piece.en.srt"
    source.write_text(SRT, encoding="utf-8")
    image = tmp_path / "one-piece.sup"
    image.write_bytes(b"PG")
    app = create_app(session_token="estimate", config_loader=_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        free = client.post("/api/estimate", json={"input_path": str(source), "provider": "google_free"}).json()
        pending = client.post("/api/estimate", json={"input_path": str(image), "provider": "google_free"}).json()
    assert free["estimated_provider_fee"] == 0.0
    assert pending["status"] == "pending-extraction"
    assert "OCR" in pending["message"]


def test_embedded_estimate_extracts_locally_and_caps_workers_to_real_batches(tmp_path, monkeypatch):
    media = tmp_path / "one-piece.mkv"
    media.write_bytes(b"local-media-placeholder")
    extracted = tmp_path / "one-piece.embedded.en.srt"
    extracted.write_text(SRT, encoding="utf-8")
    calls = []

    from contextlib import contextmanager

    @contextmanager
    def fake_prepare(path, cfg, **kwargs):
        calls.append((path, cfg, kwargs))
        yield core.PreparedEstimateInput(extracted, "embedded", "utf-8-sig", tmp_path)

    monkeypatch.setattr(core, "prepare_estimate_input", fake_prepare)
    app = create_app(session_token="estimate", config_loader=_config)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        response = client.post("/api/estimate", json={
            "input_path": str(media),
            "provider": "openrouter",
            "prepare_embedded": True,
            "track": "0",
            "target_languages": ["ar"],
            "parallel": 4,
            "batch_tokens": 900,
            "context_memory": "none",
        })

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "estimated"
    assert data["extracted_locally"] is True
    assert data["cues"] == 2
    assert data["maximum_parallel_workers"] == data["translation_batches_per_target"] == 1
    assert data["selected_parallel_workers"] == 1
    assert data["estimated_parallel_waves_per_target"] == 1
    assert len(calls) == 1
    assert calls[0][0] == media.resolve()
    assert calls[0][2]["track_choice"] == "0"


def test_every_translation_advanced_expert_and_review_field_has_help_and_review_has_browse():
    root = Path(__file__).parents[1]
    html = (root / "nyx_ai_translator/gui/static/index.html").read_text(encoding="utf-8")
    script = (root / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")
    soup = BeautifulSoup(html, "html.parser")
    controls = soup.select(
        "#translationSetup input, #translationSetup select, "
        "#advancedControls input, #advancedControls select, #advancedControls textarea, "
        "#expertControls input, #expertControls select, #expertControls textarea, "
        "#reviewView input, #reviewView select"
    )
    assert controls
    missing = [control["id"] for control in controls if not re.search(rf"^\s*{re.escape(control['id'])}\s*:", script, re.MULTILINE)]
    assert missing == []
    for field in ("reviewSource", "reviewOutput", "reviewCsvPath", "reviewMemoryPath"):
        assert soup.select_one(f'[data-picker-target="{field}"]') is not None
    assert {"review-csv", "memory", "context", "glossary", "checkpoint"} <= PICKER_KINDS


def test_help_explanations_are_visible_hints_linked_to_their_field():
    # Phase 26: help is a visible line under each field (no hover-only "i" tooltip).
    root = Path(__file__).parents[1]
    script = (root / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")
    assert 'hint.className = "field-hint"' in script
    assert 'hint.dataset.helpFor = control.id' in script
    assert 'control.setAttribute("aria-describedby"' in script
    assert 'label.querySelector(":scope > small")' in script  # a field's own hint is never duplicated
    assert 'role", "tooltip"' not in script
    assert 'button.textContent = "i"' not in script


def test_stale_gui_session_error_explains_how_to_reconnect():
    root = Path(__file__).parents[1]
    script = (root / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")
    assert 'payload.error === "invalid GUI session"' in script
    assert "SubNyx was restarted after this page opened" in script
    assert "Reload the page to reconnect" in script


def test_image_subtitles_auto_enable_ocr_and_missing_runtime_is_blocked_before_submit():
    root = Path(__file__).parents[1]
    html = (root / "nyx_ai_translator/gui/static/index.html").read_text(encoding="utf-8")
    script = (root / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")
    soup = BeautifulSoup(html, "html.parser")
    assert soup.select_one("#ocrRuntimeStatus") is not None
    assert 'showOcr(result.suffix === ".sup", {autoEnable: true})' in script
    assert 'showOcr(track?.kind === "image", {autoEnable: track?.kind === "image"})' in script
    assert 'option.dataset.embeddedMetadata = "true"' in script
    assert 'function clearEmbeddedOcrLanguage()' in script
    assert '$("#ocrLanguage").value = "auto"' in script
    assert 'if (autoEnable) $("#ocrEnabled").checked = true;' in script
    assert '!ocrRuntimeReady && !permissions.install_runtime' in script
    assert "The OCR runtime is missing." in script
    assert "Choose the language visible in the image subtitles." in script
    assert "metadata can be wrong: verify it visually and override it" in script
    assert "One OCR language model is used per run" in script
    assert "function selectedMediaTrack()" in script
    assert "Number(item.subtitle_ordinal) === Number(recommendedTrackOrdinal)" in script
    assert "unresolvedMediaImage" in script


def test_ollama_reports_partial_input_coverage_with_model_quality_caveat():
    route = ROUTES_BY_VALUE["ollama"]
    assert route.certification == "partial"
    assert "9/10" in route.certification_note and "ASS" in route.certification_note
    assert "pipeline" in route.certification_note.casefold()
    assert "quality" in route.certification_note.casefold()


def test_folder_job_exposes_each_translated_output_not_only_run_metadata(tmp_path, monkeypatch):
    source = tmp_path / "one-piece.en.srt"
    source.write_text(SRT, encoding="utf-8")

    def fake_translate(path, _source, target, _provider, _cfg, **_kwargs):
        output = core.make_output_path(path, target, path.suffix, overwrite=False)
        output.write_text(SRT.replace("Hello, Luffy.", "Bonjour, Luffy."), encoding="utf-8-sig")
        return output

    monkeypatch.setattr(core, "translate_input_file", fake_translate)
    service = GuiJobService(_config, folder_translator=core.translate_folder)
    try:
        job = service.submit(GuiJobSpec(
            input_mode="folder", input_path=str(tmp_path), provider="openrouter",
            target_languages=("fr",), selected_inputs=(str(source),), report_json=True,
        ))
        result = _wait(service, job.id)
    finally:
        service.shutdown()
    assert result["state"] == "completed"
    assert Path(result["output_path"]).name == "one-piece.fr.srt"
    assert Path(result["artifacts"]["translated-output-1"]).is_file()
    assert "saved 1 translated subtitle" in result["message"].casefold()
    assert ".nyx-runs" not in result["output_path"]


def test_folder_records_failed_subtitle_artifact_and_does_not_claim_success(tmp_path, monkeypatch):
    source = tmp_path / "one-piece.en.srt"
    source.write_text(SRT, encoding="utf-8")
    failed = tmp_path / "one-piece.ar.failed.srt"

    def invalid_translate(*_args, **_kwargs):
        failed.write_text(SRT, encoding="utf-8-sig")
        raise core.publication.ValidationFailure("Validation failed: target script missing", failed)

    monkeypatch.setattr(core, "translate_input_file", invalid_translate)
    service = GuiJobService(_config, folder_translator=core.translate_folder)
    try:
        job = service.submit(GuiJobSpec(
            input_mode="folder", input_path=str(tmp_path), provider="openrouter",
            target_languages=("ar",), selected_inputs=(str(source),), report_json=True,
        ))
        result = _wait(service, job.id)
    finally:
        service.shutdown()
    assert result["state"] == "failed"
    assert result["output_path"] is None
    assert Path(result["artifacts"]["failed-output-1"]) == failed.resolve()
    assert result["batch_results"][0]["output_path"] == str(failed.resolve())
    assert "no subtitle that passed QA" in result["error"]


def test_folder_surfaces_per_file_qa_warnings_without_hiding_valid_output(tmp_path, monkeypatch):
    source = tmp_path / "one-piece.en.srt"
    source.write_text(SRT, encoding="utf-8")

    def warning_translate(path, _source, target, _provider, _cfg, **kwargs):
        output = core.make_output_path(path, target, path.suffix, overwrite=False)
        output.write_text(SRT.replace("Hello, Luffy.", "Bonjour, Luffy."), encoding="utf-8-sig")
        kwargs["trace"]["multilingual_qa"] = {
            "status": "warning", "warnings": ["cue 1 contains source-language leakage"],
        }
        return output

    monkeypatch.setattr(core, "translate_input_file", warning_translate)
    service = GuiJobService(_config, folder_translator=core.translate_folder)
    try:
        job = service.submit(GuiJobSpec(
            input_mode="folder", input_path=str(tmp_path), provider="openrouter",
            target_languages=("fr",), selected_inputs=(str(source),), report_json=True,
        ))
        result = _wait(service, job.id)
    finally:
        service.shutdown()
    assert result["state"] == "completed-with-warnings"
    assert Path(result["output_path"]).is_file()
    assert result["batch_results"][0]["status"] == "completed-with-warnings"
    assert "source-language leakage" in result["batch_results"][0]["detail"]
    assert Path(result["artifacts"]["translated-output-1"]).is_file()
