from __future__ import annotations

import json
import re
from dataclasses import fields
from pathlib import Path

from fastapi.testclient import TestClient

from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import (
    GUI_FIELD_SELECTORS,
    GUI_OCR_FIELD_SELECTORS,
    GuiJobSpec,
    OcrJobOptions,
)
from nyx_ai_translator.gui.exposure import FEATURE_EXPOSURES


ROOT = Path(__file__).parents[1]
STATIC = ROOT / "nyx_ai_translator" / "gui" / "static"
HTML_PATH = STATIC / "index.html"
UI_LAYER_PATH = STATIC / "nyx-ui.css"
SCRIPT_PATH = STATIC / "nyx.js"


def test_cut_room_is_the_official_last_loaded_interface_layer() -> None:
    # Phase 26 replaced the Cut Room layer with nyx-ui.css (the classic page keeps its own copy).
    html = HTML_PATH.read_text(encoding="utf-8")
    base_index = html.index('/static/nyx.css')
    layer_index = html.index('/static/nyx-ui.css')
    assert layer_index > base_index
    assert '/static/nyx-cut-room.css' not in html
    assert "Translate a subtitle into another language" in html
    assert 'class="cue-ruler"' not in html
    assert "LOCAL SUBTITLE WORKSTATION" not in html


def test_cut_room_keeps_every_primary_product_workspace() -> None:
    html = HTML_PATH.read_text(encoding="utf-8")
    expected = {
        "workspace": "Translate",
        "projects": "Projects",
        "jobs": "Jobs",
        "providers": "Providers",
        "review": "Live Review",
        "settings": "Settings",
        "help": "Help",
    }
    found = dict(re.findall(
        r'<button class="nav-item(?: active)?"[^>]*data-section="([^"]+)"[^>]*>'
        r'.*?<span>([^<]+)</span>',
        html,
        flags=re.DOTALL,
    ))
    assert found == expected
    for section in expected:
        assert f'id="{section}View"' in html


def test_every_job_contract_field_still_has_its_gui_control() -> None:
    assert set(GUI_FIELD_SELECTORS) == {item.name for item in fields(GuiJobSpec)}
    assert set(GUI_OCR_FIELD_SELECTORS) == {
        item.name for item in fields(OcrJobOptions)
    }
    static = HTML_PATH.read_text(encoding="utf-8") + SCRIPT_PATH.read_text(
        encoding="utf-8"
    )
    for selectors in GUI_FIELD_SELECTORS.values():
        for selector in selectors:
            if selector.startswith("derived:"):
                continue
            needle = selector.removeprefix("#").strip("[]").split("=")[0]
            assert needle in static, selector
    for selector in GUI_OCR_FIELD_SELECTORS.values():
        assert selector.removeprefix("#") in static, selector


def test_every_web_feature_retains_a_real_visible_control_contract() -> None:
    static = HTML_PATH.read_text(encoding="utf-8") + SCRIPT_PATH.read_text(
        encoding="utf-8"
    )
    for feature in FEATURE_EXPOSURES:
        if "web-gui" not in feature.surfaces:
            continue
        assert feature.gui_controls, feature.id
        for selector in feature.gui_controls:
            needle = selector.removeprefix("#").strip("[]").split("=")[0]
            assert needle in static, (feature.id, selector)


def test_cut_room_navigation_icons_are_local_and_packaged() -> None:
    expected = {
        "captions.svg",
        "clapperboard.svg",
        "list-video.svg",
        "radio-tower.svg",
        "scan-text.svg",
        "settings-2.svg",
        "book-open.svg",
        "wrench.svg",
    }
    assert {path.name for path in (STATIC / "icons").glob("*.svg")} == expected
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"static/icons/*.svg"' in pyproject


def test_cut_room_design_system_has_required_states_and_breakpoints() -> None:
    # Phase 26 interface layer: one type scale, one spacing scale, one control height.
    css = UI_LAYER_PATH.read_text(encoding="utf-8")
    for token in (
        "--fs-xs",
        "--fs-md",
        "--fs-xl",
        "--s1",
        "--s7",
        "--control-h",
        "--ui-primary-bg",
        "--ui-selected-line",
    ):
        assert token in css
    for state in (
        ":hover",
        ":active",
        ":focus-visible",
        ":disabled",
        "prefers-reduced-motion",
        "@media (max-width: 900px)",
        "@media (max-width: 480px)",
    ):
        assert state in css
    assert "scrollbar-width: none" in css


def test_cut_room_strings_are_available_in_both_locales() -> None:
    english = json.loads(
        (STATIC / "locales" / "en.json").read_text(encoding="utf-8")
    )["strings"]
    arabic = json.loads(
        (STATIC / "locales" / "ar.json").read_text(encoding="utf-8")
    )["strings"]
    required = {
        "Translate",
        "LOCAL SUBTITLE WORKSTATION",
        "TRANSLATION 014",
        "New translation",
        (
            "Translate dialogue while timing, styles, positioning, and media "
            "remain under local control."
        ),
        "Subtitle timeline",
    }
    assert required <= english.keys()
    assert required <= arabic.keys()
    assert all(english[key] for key in required)
    assert all(arabic[key] for key in required)


def test_cut_room_assets_are_served_by_the_real_gui(tmp_path: Path) -> None:
    app = create_app(
        session_token="cut-room-assets",
        job_db_path=tmp_path / "jobs.sqlite3",
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        page = client.get("/")
        css = client.get("/static/nyx-ui.css")
        icon = client.get("/static/icons/captions.svg")
    assert page.status_code == css.status_code == icon.status_code == 200
    assert "/static/nyx-ui.css" in page.text
    assert css.headers["content-type"].startswith("text/css")
    assert icon.headers["content-type"].startswith("image/svg+xml")


def test_estimate_only_completion_is_not_reported_as_translation() -> None:
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    assert 'job.artifacts?.estimate || job.usage?.estimate' in script
    assert 'toast(t("Estimate completed; no provider request was made"))' in script


def test_source_archive_keeps_the_scripts_required_by_packaged_tests() -> None:
    manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert "recursive-include scripts *.py" in manifest
