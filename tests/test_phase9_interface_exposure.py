from __future__ import annotations

import inspect
import copy
import json
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import CLI_GUI_PARITY, GuiJobSpec
from nyx_ai_translator.gui.exposure import (
    CONFIG_EXPOSURE,
    CONFIG_EXPOSURE_PREFIXES,
    FEATURE_EXPOSURES,
    all_registered_cli_flags,
)
from nyx_ai_translator.gui.settings import GuiDefaults
from nyx_ai_translator.gui.jobs import GuiJobService


ROOT = Path(__file__).parents[1]


def _flatten(mapping: dict, prefix: str = "") -> set[str]:
    result: set[str] = set()
    for key, value in mapping.items():
        full = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            result.update(_flatten(value, full))
        else:
            result.add(full)
    return result


def test_every_public_cli_flag_has_one_authoritative_feature() -> None:
    source = inspect.getsource(core.main)
    actual = set(re.findall(r"parser\.add_argument\(\s*[\"'](--[a-z0-9-]+)", source))
    actual.update(core._RECOVERY_OPTIONS)
    registered = all_registered_cli_flags()
    assert len(registered) == len(set(registered)), "a CLI flag appears in more than one feature"
    assert set(registered) == actual


def test_every_behavioral_config_key_is_explicitly_classified() -> None:
    actual = _flatten(core.default_config())
    unclassified = {
        key for key in actual
        if key not in CONFIG_EXPOSURE
        and not any(key.startswith(prefix) for prefix in CONFIG_EXPOSURE_PREFIXES)
    }
    stale = {
        key for key in CONFIG_EXPOSURE
        if key not in actual
    }
    assert not unclassified
    assert not stale


def test_registry_surfaces_and_gui_controls_are_real() -> None:
    static = "\n".join([
        (ROOT / "nyx_ai_translator/gui/static/index.html").read_text(encoding="utf-8"),
        (ROOT / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8"),
    ])
    assert len({feature.id for feature in FEATURE_EXPOSURES}) == len(FEATURE_EXPOSURES)
    for feature in FEATURE_EXPOSURES:
        assert feature.surfaces
        for selector in feature.gui_controls:
            needle = selector.removeprefix("#").strip("[]").split("=")[0]
            assert needle in static, (feature.id, selector)


def test_old_parity_contract_no_longer_claims_installation_is_in_gui() -> None:
    assert CLI_GUI_PARITY["--install-deps"]["exposure"] == "cli-only"
    assert CLI_GUI_PARITY["--install-optional-deps"]["exposure"] == "cli-only"
    assert CLI_GUI_PARITY["--yes"]["exposure"] == "not-applicable"
    assert CLI_GUI_PARITY["--review-port"]["exposure"] == "not-applicable"


def test_credit_exposure_keeps_opt_out_exclusive_to_the_cli() -> None:
    flags = {flag: feature for feature in FEATURE_EXPOSURES for flag in feature.cli_flags}
    assert flags["--translator-note"].surfaces == ("direct-cli",)
    assert CLI_GUI_PARITY["--translator-note"]["exposure"] == "cli-only"
    assert CLI_GUI_PARITY["--translator-note-text"]["exposure"] == "gui"
    assert flags["--translator-note-text"].gui_controls == ("#contributorOptIn", "#translatorNoteText")
    for key in ("general.add_translator_note", "general.translator_note_text"):
        assert CONFIG_EXPOSURE[key] == "legacy-compatibility"


class ConfigStore:
    def __init__(self) -> None:
        self.value = core.default_config()
        self.value["providers"]["openrouter"].update(
            enabled=True, api_key="phase9-secret", model="old-model",
        )

    def load(self) -> dict:
        return copy.deepcopy(self.value)

    def save(self, value: dict) -> None:
        self.value = copy.deepcopy(value)


def test_gui_defaults_round_trip_without_credentials(tmp_path: Path) -> None:
    store = ConfigStore()
    app = create_app(
        session_token="phase9-settings", config_loader=store.load,
        config_saver=store.save, job_db_path=tmp_path / "jobs.sqlite3",
    )
    payload = GuiDefaults(
        default_provider="openrouter", default_model="new-model",
        source_language="en", target_language="fr", quality="refined",
        overwrite=True,
        review_csv=True, review_html=True, report_json=True,
        parallel=3, request_interval=0.5, batch_mode="fixed", batch_tokens=700,
        scene_gap_seconds=4.0, artifact_directory=str(tmp_path / "reports"),
        ocr_language="Japanese", ocr_engine="tesseract",
        ocr_allow_download=False, ocr_install_runtime=True,
        ocr_keep_intermediate=False,
    ).as_dict()
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        saved = client.post("/api/settings", json=payload)
        loaded = client.get("/api/settings")
    assert saved.status_code == loaded.status_code == 200
    assert loaded.json() == saved.json() == payload
    assert "phase9-secret" not in saved.text
    assert store.value["providers"]["openrouter"]["api_key"] == "phase9-secret"
    assert store.value["providers"]["openrouter"]["model"] == "new-model"
    assert store.value["general"]["default_target_language"] == "fr"
    assert store.value["general"]["default_review_csv"] is True
    assert store.value["general"]["scene_hard_gap_seconds"] == 4.0
    assert store.value["general"]["default_artifact_directory"] == str(tmp_path / "reports")


def test_gui_defaults_reject_secret_unknown_and_invalid_values(tmp_path: Path) -> None:
    store = ConfigStore()
    app = create_app(
        session_token="phase9-settings-invalid", config_loader=store.load,
        config_saver=store.save, job_db_path=tmp_path / "jobs.sqlite3",
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        secret = client.post("/api/settings", json={"api_key": "bad"})
        invalid = client.post("/api/settings", json={**GuiDefaults().as_dict(), "parallel": 0})
        unknown_provider = client.post("/api/settings", json={
            **GuiDefaults().as_dict(), "default_provider": "imaginary",
        })
    assert secret.status_code == invalid.status_code == unknown_provider.status_code == 400
    assert "phase9-secret" not in secret.text + invalid.text + unknown_provider.text


def test_settings_view_has_real_controls_and_workspace_application() -> None:
    html = (ROOT / "nyx_ai_translator/gui/static/index.html").read_text(encoding="utf-8")
    script = (ROOT / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")
    for control in (
        "settingsProvider", "settingsModel", "settingsSourceLanguage",
        "settingsTargetLanguage", "settingsQuality", "settingsOverwrite",
        "settingsReviewCsv", "settingsReviewHtml",
        "settingsReportJson", "settingsParallel", "settingsRequestInterval",
        "settingsBatchMode", "settingsBatchTokens", "settingsOcrLanguage",
        "settingsSceneGapSeconds", "settingsArtifactDirectory",
        "settingsOcrEngine", "settingsOcrDownload", "settingsOcrRuntime",
        "settingsOcrIntermediate",
    ):
        assert f'id="{control}"' in html
        assert f'$("#{control}")' in script
    assert 'data-section="settings"' in html
    assert 'jsonRequest("/api/settings"' in script
    assert 'jsonRequest("/api/settings", {method:"POST"' in script


def _wait_for_job(service: GuiJobService, job_id: str) -> dict:
    deadline = time.time() + 3
    while time.time() < deadline:
        job = service.get(job_id)
        if job and job.state.value in {"completed", "completed-with-warnings", "failed"}:
            return job.public()
        time.sleep(0.01)
    raise AssertionError("Phase 9 job did not finish")


def test_gate2_scene_gap_and_artifact_directory_reach_pipeline(tmp_path: Path) -> None:
    source = tmp_path / "scene.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello.\n", encoding="utf-8")
    artifacts = tmp_path / "artifacts"
    observed: dict = {}

    def translator(path, _source, target, _provider, cfg, **kwargs):
        observed["gap"] = cfg["general"]["scene_hard_gap_seconds"]
        review = kwargs["review_csv"]
        assert isinstance(review, Path)
        core.publication.artifact("review", review, b"cue_id,status\n1,ok\n")
        output = path.with_name(f"scene.{target}.srt")
        output.write_text("\ufeff1\n00:00:01,000 --> 00:00:02,000\nمرحبا.\n", encoding="utf-8")
        return output

    service = GuiJobService(core.default_config, translator)
    try:
        result = _wait_for_job(service, service.submit(GuiJobSpec(
            input_path=str(source), provider="free", source_language="en",
            scene_gap_seconds=4.0, artifact_directory=str(artifacts),
            review_csv=True, report_json=True,
        )).id)
    finally:
        service.shutdown()
    assert result["state"] == "completed"
    assert observed["gap"] == 4.0
    assert Path(result["output_path"]).parent == tmp_path
    assert Path(result["report_path"]).parent == artifacts
    assert Path(result["artifacts"]["review-ar"]).parent == artifacts


def test_gate2_invalid_scene_gap_and_artifact_file_fail_before_provider(tmp_path: Path) -> None:
    source = tmp_path / "scene.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello.\n", encoding="utf-8")
    artifact_file = tmp_path / "not-a-folder"
    artifact_file.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="scene boundary gap"):
        GuiJobSpec(input_path=str(source), scene_gap_seconds=0)
    service = GuiJobService(core.default_config, lambda *args, **kwargs: None)
    try:
        with pytest.raises(ValueError, match="must be a directory"):
            service.submit(GuiJobSpec(input_path=str(source), artifact_directory=str(artifact_file)))
    finally:
        service.shutdown()


def test_gate2_setup_returns_honest_platform_repair_guidance(tmp_path: Path) -> None:
    app = create_app(session_token="phase9-repair", job_db_path=tmp_path / "jobs.sqlite3")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        response = client.get("/api/repair-guidance")
    assert response.status_code == 200
    payload = response.json()
    assert payload["automatic_install"] is False
    assert payload["steps"] and all(step["command"] for step in payload["steps"])
    assert "silently" not in response.text.casefold()


def test_gate2_web_controls_and_payload_are_real() -> None:
    html = (ROOT / "nyx_ai_translator/gui/static/index.html").read_text(encoding="utf-8")
    script = (ROOT / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")
    for control in (
        "sceneGapPreset", "sceneGapSeconds", "artifactDirectory",
        "loadRepairGuidance", "repairSteps",
    ):
        assert f'id="{control}"' in html
    assert "scene_gap_seconds: selectedSceneGapSeconds()" in script
    assert 'artifact_directory: $("#artifactDirectory").value.trim() || null' in script
    assert 'jsonRequest("/api/repair-guidance")' in script


def test_gate3_features_api_is_generated_from_registry(tmp_path: Path) -> None:
    app = create_app(session_token="phase9-features", job_db_path=tmp_path / "jobs.sqlite3")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        response = client.get("/api/features")
    assert response.status_code == 200
    payload = response.json()
    assert payload["features"] == json.loads(json.dumps([feature.public() for feature in FEATURE_EXPOSURES]))
    assert payload["surface_counts"]["web-gui"] > payload["surface_counts"]["terminal-menu"]
    assert payload["surface_counts"]["automatic"] >= 3
    assert "api_key" not in response.text.casefold()


def test_gate3_feature_page_search_filter_and_badges_are_real() -> None:
    html = (ROOT / "nyx_ai_translator/gui/static/index.html").read_text(encoding="utf-8")
    script = (ROOT / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")
    for value in ("web-gui", "terminal-menu", "direct-cli", "agent-api", "automatic", "internal"):
        assert f'value="{value}"' in html
        assert value in script
    for control in ("featuresView", "featureSearch", "featureSurface", "featureCatalog", "featureCount"):
        assert f'id="{control}"' in html
    assert 'jsonRequest("/api/features")' in script
    assert "feature.surfaces.includes(surface)" in script
    assert 'data-section="help"' in html  # Phase 26: the feature list lives in Help


def test_gate3_public_docs_describe_authoritative_surface_policy() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs/WEB_GUI_GUIDE.md").read_text(encoding="utf-8")
    for expected in ("complete regular-user surface", "terminal menu", "automatic reliability"):
        assert expected.casefold() in readme.casefold()
    for expected in ("authoritative searchable capability catalog", "Automatic engine", "Internal policy"):
        assert expected in guide


def test_gate4_informational_source_qa_does_not_promote_job_to_warning(tmp_path: Path) -> None:
    source = tmp_path / "source-info.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello.\n", encoding="utf-8")

    def translator(path, *_args, **kwargs):
        output = path.with_name("source-info.ar.srt")
        output.write_text("\ufeff1\n00:00:01,000 --> 00:00:02,000\nمرحبا.\n", encoding="utf-8")
        kwargs["trace"]["multilingual_qa"] = {"status": "passed"}
        kwargs["trace"]["professional_qa"] = {"issues": [{
            "cue_id": "1", "origin": "source", "severity": "info",
            "code": "unusual-source-timing",
        }]}
        return output

    service = GuiJobService(core.default_config, translator)
    try:
        result = _wait_for_job(service, service.submit(GuiJobSpec(
            input_path=str(source), provider="free",
        )).id)
    finally:
        service.shutdown()
    assert result["state"] == "completed"
