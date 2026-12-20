from __future__ import annotations

import inspect
import json
import re
from hashlib import sha256
from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.gui.contracts import (
    CLI_GUI_PARITY,
    GUI_SCHEMA_VERSION,
    JOB_TRANSITIONS,
    POSITIONAL_GUI_PARITY,
    TERMINAL_JOB_STATES,
    GuiEvent,
    GuiJobSpec,
    JobState,
    can_transition,
)
from nyx_ai_translator.subtitles import parse_subtitle_text


def test_every_public_cli_flag_has_gui_parity_entry():
    source = inspect.getsource(core.main)
    cli_flags = set(re.findall(r"parser\.add_argument\(\s*[\"'](--[a-z0-9-]+)", source))
    cli_flags.update(core._RECOVERY_OPTIONS)
    assert len(cli_flags) == 105
    assert CLI_GUI_PARITY["--confirmed-srt-speakers"]["exposure"] == "gui"
    assert set(CLI_GUI_PARITY) == cli_flags
    assert POSITIONAL_GUI_PARITY["setup"]["panel"] == "Setup & diagnostics"


def test_parity_registry_has_no_duplicate_group_members():
    assert len(CLI_GUI_PARITY) == 105
    assert CLI_GUI_PARITY["--episode-workers"]["exposure"] == "gui"
    assert all(
        item["exposure"] in {"gui", "derived", "cli-only", "not-applicable"}
        for item in CLI_GUI_PARITY.values()
    )


def test_gui_job_spec_is_versioned_secret_free_and_round_trips():
    spec = GuiJobSpec(
        input_mode="subtitle",
        input_path="episode.en.ass",
        target_languages=("ar", "fr"),
        provider="openrouter",
        fallback_providers=("gemini",),
        review_csv=True,
    )
    payload = spec.as_dict()
    assert payload["schema_version"] == GUI_SCHEMA_VERSION
    assert not any("key" in name.casefold() or "secret" in name.casefold() for name in payload)
    assert GuiJobSpec.from_mapping(payload) == spec


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"input_path": ""}, "input path is required"),
        ({"input_path": "x.srt", "target_languages": ()}, "target language"),
        ({"input_path": "x.srt", "parallel": 0}, "parallel"),
        ({"input_path": "x.srt", "request_interval": -1}, "request interval"),
        ({"input_path": "x.srt", "batch_tokens": 99}, "batch token"),
        ({"input_path": "x.srt", "context_token_budget": 99}, "context token"),
        ({"input_path": "x.srt", "quality": "unlimited"}, "quality"),
        ({"input_path": "x.srt", "input_mode": "upload"}, "input mode"),
        ({"input_path": "x.srt", "provider": ""}, "provider"),
    ],
)
def test_gui_job_spec_rejects_invalid_jobs_before_provider_use(values, message):
    with pytest.raises(ValueError, match=message):
        GuiJobSpec(**values)


def test_gui_job_mapping_rejects_unknown_and_secret_fields():
    with pytest.raises(ValueError, match="unknown GUI job"):
        GuiJobSpec.from_mapping({"input_path": "x.srt", "api_key": "must-not-enter-job"})
    with pytest.raises(ValueError, match="OCR engine"):
        GuiJobSpec.from_mapping({"input_path": "x.srt", "ocr": {"engine": "cloud"}})


def test_gui_job_normalizes_targets_and_rejects_alias_duplicates():
    spec = GuiJobSpec(input_path="x.srt", target_languages=("Arabic", "English"))
    assert spec.target_languages == ("ar", "en")
    with pytest.raises(ValueError, match="duplicate target languages"):
        GuiJobSpec(input_path="x.srt", target_languages=("ar", "Arabic"))


def test_job_state_machine_has_no_terminal_escape_and_valid_workflow():
    assert can_transition(JobState.CREATED, JobState.QUEUED)
    assert can_transition(JobState.TRANSLATING, JobState.PAUSED)
    assert can_transition(JobState.PAUSED, JobState.TRANSLATING)
    assert can_transition(JobState.VALIDATING, JobState.COMPLETED)
    assert not can_transition(JobState.COMPLETED, JobState.QUEUED)
    assert all(not JOB_TRANSITIONS[state] for state in TERMINAL_JOB_STATES)


def test_gui_event_serializes_state_as_stable_string():
    event = GuiEvent("job-1", JobState.TRANSLATING, "Translated 2/3", 2, 3)
    assert event.as_dict()["state"] == "translating"


@pytest.mark.parametrize("name", ["tiny.en.srt", "tiny.en.ass", "tiny.en.ssa", "tiny.en.vtt"])
def test_phase8_text_fixtures_are_parseable_and_have_three_units(name):
    path = Path(__file__).parent / "fixtures" / "gui" / name
    document = parse_subtitle_text(path.read_text(encoding="utf-8-sig"), path.suffix)
    assert len(document.units) == 3


def test_phase8_fixture_manifest_matches_frozen_artifacts():
    manifest_path = Path(__file__).parent / "fixtures" / "gui" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    artifact_root = Path(__file__).parents[1] / manifest["artifact_root"]
    if not artifact_root.exists():
        pytest.skip("frozen media corpus is not part of the clean source/package certification context")
    for item in manifest["files"]:
        path = artifact_root / item["name"]
        assert path.stat().st_size == item["bytes"]
        assert sha256(path.read_bytes()).hexdigest() == item["sha256"]
