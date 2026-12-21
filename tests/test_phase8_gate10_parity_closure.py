from __future__ import annotations

import csv
import json
import subprocess
import sys
from dataclasses import fields
from pathlib import Path


from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.certification import CORE_CERTIFICATION_INPUTS, generate_core_matrix
from nyx_ai_translator.gui.contracts import (
    GUI_ACTION_CONTRACT,
    GUI_FIELD_SELECTORS,
    GUI_OCR_FIELD_SELECTORS,
    GuiJobSpec,
    OcrJobOptions,
)
from nyx_ai_translator.gui.jobs import GuiJobService


ROOT = Path(__file__).parents[1]


def test_every_job_and_ocr_field_has_a_real_or_derived_gui_control() -> None:
    assert set(GUI_FIELD_SELECTORS) == {item.name for item in fields(GuiJobSpec)}
    assert set(GUI_OCR_FIELD_SELECTORS) == {item.name for item in fields(OcrJobOptions)}
    static = "\n".join([
        (ROOT / "nyx_ai_translator/gui/static/index.html").read_text(encoding="utf-8"),
        (ROOT / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8"),
    ])
    for selectors in GUI_FIELD_SELECTORS.values():
        for selector in selectors:
            if selector.startswith("derived:"):
                continue
            needle = selector.removeprefix("#").strip("[]").split("=")[0]
            assert needle in static, selector
    for selector in GUI_OCR_FIELD_SELECTORS.values():
        assert selector.removeprefix("#") in static


def test_every_registered_gui_action_has_an_application_route() -> None:
    app = create_app(session_token="gate10", config_loader=core.default_config)
    actual = {route.path for route in app.routes}
    normalized = {path.replace("{id}", "{job_id}") for path in GUI_ACTION_CONTRACT.values()}
    normalized |= {path.replace("{id}", "{review_id}") for path in GUI_ACTION_CONTRACT.values()}
    for path in GUI_ACTION_CONTRACT.values():
        assert path in actual or path.replace("{id}", "{job_id}") in actual or path.replace("{id}", "{review_id}") in actual


def test_registry_generates_exact_8_by_18_unique_core_matrix() -> None:
    rows = generate_core_matrix(core.default_config())
    assert len(CORE_CERTIFICATION_INPUTS) == 8
    assert len(rows) == 144
    assert len({row["case_id"] for row in rows}) == 144
    assert len({row["provider_slug"] for row in rows}) == 18
    claude = [row for row in rows if row["provider_slug"] == "agent-claude"]
    assert len(claude) == 8
    assert all(row["certification"] == "tested" for row in claude)
    assert {row["input"]["slug"] for row in rows} == {item.slug for item in CORE_CERTIFICATION_INPUTS}
    assert {row["expected"] for row in rows} <= {"real-output", "preflight-block"}
    assert all(row["status"] == "pending" for row in rows)
    assert any(row["certification"] == "not-tested" for row in rows)


def test_matrix_script_writes_matching_json_and_utf8_bom_csv(tmp_path: Path) -> None:
    json_path, csv_path = tmp_path / "matrix.json", tmp_path / "matrix.csv"
    result = subprocess.run([
        sys.executable, str(ROOT / "scripts/generate_gui_certification_matrix.py"),
        "--json", str(json_path), "--csv", str(csv_path),
    ], cwd=ROOT, check=True, capture_output=True, text=True)
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        csv_rows = list(csv.DictReader(handle))
    assert payload["count"] == len(payload["rows"]) == len(csv_rows) == 144
    assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert "Generated 144" in result.stdout


def test_new_track_and_ocr_controls_map_to_same_core_configuration() -> None:
    spec = GuiJobSpec(
        input_path="episode.sup", subtitle_languages=("jpn", "eng"),
        ocr=OcrJobOptions(
            enabled=True, language="Japanese", engine="tesseract",
            components_dir="managed-components", allow_download=False,
            install_runtime=False, keep_intermediate=False,
        ),
    )
    mapped = GuiJobService._configured_copy(spec, core.default_config())
    assert spec.subtitle_languages == ("jpn", "eng")
    assert {key: mapped["ocr"][key] for key in (
        "enabled", "engine", "language", "components_dir", "allow_download",
        "install_confirmed", "keep_intermediate",
    )} == {
        "enabled": True, "engine": "tesseract", "language": "Japanese",
        "components_dir": "managed-components", "allow_download": False,
        "install_confirmed": False, "keep_intermediate": False,
    }


def test_user_guide_documents_regular_user_workflows_and_untested_status() -> None:
    text = (ROOT / "docs/WEB_GUI_GUIDE.md").read_text(encoding="utf-8")
    for phrase in (
        "Translate workspace", "Provider status", "Not tested by SubNyx — may fail",
        "Folder batches", "Review", "Setup and diagnostics", "Troubleshooting",
        "Docker or Node.js", "UTF-8 BOM", "ASS/SSA",
    ):
        assert phrase in text
