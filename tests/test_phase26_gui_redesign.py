"""Phase 26 web GUI redesign: structural guarantees of the new interface."""

from __future__ import annotations

import json
import re
from pathlib import Path

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from nyx_ai_translator.gui.app import create_app

STATIC = Path(__file__).resolve().parents[1] / "nyx_ai_translator" / "gui" / "static"
VIEWS = ("workspaceView", "reviewView", "projectsView", "jobsView", "providersView", "settingsView", "helpView")


def page_soup(tmp_path: Path) -> BeautifulSoup:
    app = create_app(session_token="phase26", job_db_path=tmp_path / "jobs.sqlite3")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get("/")
    assert response.status_code == 200
    return BeautifulSoup(response.text, "html.parser")


def test_app_opens_directly_on_the_translate_form(tmp_path: Path) -> None:
    soup = page_soup(tmp_path)
    visible = [view for view in VIEWS if not soup.select_one(f"#{view}").has_attr("hidden")]
    assert visible == ["workspaceView"]
    active = soup.select(".nav-item.active")
    assert [item["data-section"] for item in active] == ["workspace"]
    assert active[0].get("aria-current") == "page"
    # No landing/hero block before the form: the first panel is the source picker.
    workspace = soup.select_one("#workspaceView")
    assert workspace.select_one(".hero, .hero-card, #heroTitle, .promise-grid") is None
    first_panel = workspace.select_one(".translate-main > .panel")
    assert first_panel is not None and first_panel.select_one("#pathInput") is not None
    assert workspace.select_one(".translate-summary #translateButton") is not None


def test_navigation_has_seven_plain_sections_with_live_review_and_help(tmp_path: Path) -> None:
    soup = page_soup(tmp_path)
    labels = {item["data-section"]: item.get_text(" ", strip=True) for item in soup.select(".nav-item")}
    assert labels == {
        "workspace": "Translate", "review": "Live Review", "projects": "Projects", "jobs": "Jobs",
        "providers": "Providers", "settings": "Settings", "help": "Help",
    }
    assert soup.select_one("#navRunningCount").has_attr("hidden")
    # Features and Setup now live inside Help.
    help_view = soup.select_one("#helpView")
    assert help_view.select_one("#featuresView") is not None and help_view.select_one("#setupView") is not None


def test_jobs_page_is_a_table_with_at_most_one_row_action_and_details() -> None:
    script = (STATIC / "nyx.js").read_text(encoding="utf-8")
    render = script[script.index("function renderJobs(jobs) {"):script.index("function reviewRowMatches(row) {")]
    for header in ('t("File")', 't("Status")', 't("Translated to")', 't("Translator")', 't("Cost")', 't("Started")'):
        assert header in render
    assert '<table class="jobs-table">' in render and 'scope="col"' in render
    assert 'aria-expanded="false" aria-controls=' in render and "job-details-row" in render
    actions = script[script.index("function jobActionButtons(job) {"):script.index("// Secondary actions shown")]
    # Every branch returns a single button (or none while stopping).
    assert actions.count("return ") == 5
    assert "+" not in actions.replace("++", "")
    # Paused and waiting jobs stop counting time.
    assert '["paused", "waiting-agent"].includes(job.state) ? job.updated_at' in script
    # All interface languages, including Arabic, use Western digits and a 24-hour clock.
    formatter = script[script.index("const jobDateFormat"):script.index("function jobStarted(")]
    assert 'numberingSystem:"latn"' in formatter and 'hourCycle:"h23"' in formatter


def test_redesign_layer_is_loaded_last_and_has_no_light_theme() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    links = re.findall(r'<link rel="stylesheet" href="([^"]+)"', html)
    assert links[-1].startswith("/static/nyx-ui.css") or links[-2].startswith("/static/nyx-ui.css")
    css = (STATIC / "nyx-ui.css").read_text(encoding="utf-8")
    assert "prefers-color-scheme: light" not in css
    assert "--nyx-void: #030617" in css and "--nyx-blue: #4e7dff" in css


# Ids the redesign removed on purpose: back buttons (the sidebar is always visible), the old intro
# block and the Basic/Advanced/Expert wrapper. Every other id of the classic interface must still exist.
INTENTIONALLY_REMOVED_IDS = {
    "domainPack",  # Legacy jobs can still load this option, but it no longer changes dialogue.
    "translatorNote", "settingsTranslatorNote", "settingsTranslatorNoteText",  # Fixed opening credit.
    "backFromFeatures", "backFromJobs", "backFromProjects", "backFromSettings", "backFromSetup",
    "backFromReview", "backToWorkspace", "expertControls", "heroTitle", "providerHeading", "sourceHint",
}


def test_no_control_of_the_classic_interface_was_lost() -> None:
    frozen = Path(__file__).parent / "fixtures" / "gui" / "v0.19.1-control-ids.txt"
    old = {line for line in frozen.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")}
    new = set(re.findall(r'\bid="([^"]+)"', (STATIC / "index.html").read_text(encoding="utf-8")))
    assert old - new <= INTENTIONALLY_REMOVED_IDS


def test_credit_preview_is_literal_with_optional_job_only_name(tmp_path: Path) -> None:
    soup = page_soup(tmp_path)
    assert not soup.select("#translatorNote, #settingsTranslatorNote, #settingsTranslatorNoteText")
    preview = soup.select_one('#workspaceView .credit-preview[translate="no"][dir="ltr"][lang="en"]')
    assert preview.find("div").get_text() == "Translated by SubNyx"
    line = preview.select_one("#contributorLine[hidden]")
    assert line.get_text() == "Contributor — " and line.select_one("bdi#contributorName")
    opt_in = soup.select_one('#workspaceView #contributorOptIn[type="checkbox"][autocomplete="off"]')
    assert not opt_in.has_attr("checked")
    name = soup.select_one('#contributorField[hidden] #translatorNoteText[disabled][autocomplete="off"]')
    assert name["dir"] == "auto" and not name.get_text()
    assert soup.select_one("#legacyCreditNotice[hidden]")


def test_credit_controls_and_upgrade_notice_are_localized() -> None:
    soup = BeautifulSoup((STATIC / "index.html").read_text(encoding="utf-8"), "html.parser")
    keys = {item.get_text(strip=True) for item in soup.select(
        "#legacyCreditNotice, #creditHeading, .opening-credit small, .opening-credit label > span"
    )}
    keys.update({
        "Only a direct CLI translation can hide the SubNyx credit.",
        "Confirm the contributor for this job or clear the name.",
        "Enter a contributor name or turn off the contributor option.",
        "The translator credit contributor must be a single plain-text name",
    })
    for path in (STATIC / "locales").glob("*.json"):
        strings = json.loads(path.read_bytes())["strings"]
        for key in keys:
            assert strings[key] and (path.stem == "en" or strings[key] != key), (path, key)


def test_projects_page_has_tabs_and_the_series_features(tmp_path: Path) -> None:
    soup = page_soup(tmp_path)
    tabs = [tab["data-project-tab"] for tab in soup.select("[data-project-tab]")]
    assert tabs == ["overview", "episodes", "cast", "terms", "consistency", "compare", "settings"]
    panels = {panel["data-project-panel"] for panel in soup.select("[data-project-panel]")}
    assert panels == set(tabs)
    assert [panel["data-project-panel"] for panel in soup.select("[data-project-panel]:not([hidden])")] == ["overview", "overview"]
    # The benchmark table moved from Live Review to Projects > Compare translators.
    assert soup.select_one('[data-project-panel="compare"] #benchmarkMatrix') is not None
    assert soup.select_one("#reviewView #benchmarkMatrix") is None
    cast = soup.select_one('[data-project-panel="cast"]')
    for control in ("#castManager", "#castDraftInput", "#castDraftLocalOnly", "#castDraftConfirm", "#castDraftMaxUsd",
                    "#seriesShowName", "#seriesImportCast", "#seriesExportCast"):
        assert cast.select_one(control) is not None, control
    assert cast.select_one("#castDraftLocalOnly").has_attr("checked")  # local by default; AI is opt-in
    assert cast.select_one("#castDraftConfirm").has_attr("checked") is False
    assert soup.select_one('[data-project-panel="terms"] #seasonTermsRun') is not None
    script = (STATIC / "nyx.js").read_text(encoding="utf-8")
    assert 'confirm_request: !local && $("#castDraftConfirm").checked' in script


def test_help_has_four_tabs_a_start_checklist_and_the_optional_tools_panel(tmp_path: Path) -> None:
    soup = page_soup(tmp_path)
    help_view = soup.select_one("#helpView")
    assert [tab["data-help-tab"] for tab in help_view.select("[data-help-tab]")] == ["start", "tools", "check", "features"]
    panels = {panel["data-help-panel"]: panel for panel in help_view.select("[data-help-panel]")}
    assert set(panels) == {"start", "tools", "check", "features"}
    assert not panels["start"].has_attr("hidden") and all(panels[name].has_attr("hidden") for name in ("tools", "check", "features"))
    assert panels["check"]["id"] == "setupView" and panels["features"]["id"] == "featuresView"
    assert len(help_view.select("#startChecklist [data-start-step]")) == 4
    for control in ("#toolsList", "#ocrModelsList", "#installOcrModels", "#refreshTools", "#toolsTask"):
        assert help_view.select_one(control) is not None, control
    script = (STATIC / "nyx.js").read_text(encoding="utf-8")
    assert "confirm: true" in script and "if (!confirm(question)) return;" in script  # always asks first


def test_settings_language_defaults_use_the_same_safe_language_lists(tmp_path: Path) -> None:
    soup = page_soup(tmp_path)
    source = soup.select_one("#settingsSourceLanguage")
    target = soup.select_one("#settingsTargetLanguage")
    assert source.name == target.name == "select"
    assert source["data-language-select"] == "source" and target["data-language-select"] == "target"


def test_every_feature_with_a_web_control_can_be_found_from_help(tmp_path: Path) -> None:
    from nyx_ai_translator.gui.exposure import public_feature_exposures

    soup = page_soup(tmp_path)
    reachable = [feature for feature in public_feature_exposures()
                 if any(soup.select_one(selector) for selector in feature["gui_controls"])]
    assert len(reachable) > 20
    assert any(feature["id"] == "optional-tools" for feature in reachable)
    script = (STATIC / "nyx.js").read_text(encoding="utf-8")
    assert "data-reveal-control" in script and "function revealControl" in script
