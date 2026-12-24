from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import CLI_GUI_PARITY, GuiJobSpec
from nyx_ai_translator.gui.jobs import GuiJobService


def source_file(tmp_path: Path) -> Path:
    path = tmp_path / "advanced.en.srt"
    path.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nHello Maya.\n",
        encoding="utf-8",
    )
    return path


def wait(service: GuiJobService, job_id: str) -> dict:
    deadline = time.time() + 3
    while time.time() < deadline:
        job = service.get(job_id)
        if job and job.state.value in {"completed", "completed-with-warnings", "failed"}:
            return job.public()
        time.sleep(0.01)
    raise AssertionError("advanced GUI job did not finish")


def configured() -> dict:
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(
        enabled=True, api_key="gate5-secret", model="openai/gpt-4o-mini",
    )
    return cfg


def advanced_spec(path: Path, **changes) -> GuiJobSpec:
    values = {
        "input_path": str(path),
        "source_language": "en",
        "target_languages": ("ar",),
        "provider": "openrouter",
        "model": "openai/gpt-4o",
        "openrouter_sort": "throughput",
        "openrouter_provider_order": ("OpenAI", "Anthropic"),
        "openrouter_allow_fallbacks": False,
        "reasoning_effort": "low",
        "quality": "refined",
        "translation_style": "formal",
        "target_profile": "arabic-media",
        "arabic_gender_mode": "targeted",
        "qa_mode": "pro",
        "context_memory": "smart",
        "context": "A desert rescue drama.",
        "context_file": "context.txt",
        "glossary": "glossary.json",
        "show_name": "Night Watch",
        "batch_mode": "fixed",
        "batch_tokens": 640,
        "parallel": 3,
        "request_interval": 0.25,
        "fallback_providers": ("gemini",),
        "translation_memory": "memory.sqlite3",
        "glossary_analysis": "local",
        "context_token_budget": 1200,
        "bilingual": True,
        "price_input_per_million": 0.15,
        "price_output_per_million": 0.6,
        "translator_note": "on",
        "translator_note_text": "Alex",
        "contributor_opt_in": True,
        "resume": True,
        "checkpoint_dir": "checkpoints",
        "review_csv": True,
        "review_html": True,
        "report_json": True,
    }
    values.update(changes)
    return GuiJobSpec(**values)


def test_shell_exposes_progressive_advanced_and_expert_controls(tmp_path):
    app = create_app(session_token="gate5", config_loader=configured)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        text = client.get("/").text
    # Phase 26: one "Advanced settings" area with named groups replaced Basic/Advanced/Expert.
    for label in (
        "Advanced settings", "Style and wording", "Context and memory", "Quality checks",
        "Output files", "Translator, speed and cost", "Source file and recovery",
        "More target languages", "Show the original line above the translation",
        "Translation style", "Target profile", "Arabic he/she handling",
        "Check strictness", "Context the translator sees", "Glossary suggestions after the job",
        "Translation memory file", "Backup translators", "Batches",
        "SubNyx credit line", "OpenRouter routing", "Only estimate the cost",
    ):
        assert label in text
    assert 'data-control-mode="expert"' not in text
    assert "Each extra language is a separate translation" in text
    assert "extra provider call" in text
    assert 'type="file"' not in text


def test_all_advanced_fields_round_trip_through_typed_contract(tmp_path):
    spec = advanced_spec(source_file(tmp_path))
    payload = spec.as_dict()
    rebuilt = GuiJobSpec.from_mapping(payload)
    assert rebuilt == spec
    assert rebuilt.openrouter_provider_order == ("OpenAI", "Anthropic")
    assert rebuilt.fallback_providers == ("gemini",)


def test_advanced_spec_maps_to_core_configuration_without_mutating_source(tmp_path):
    source_cfg = configured()
    spec = advanced_spec(source_file(tmp_path))
    mapped = GuiJobService._configured_copy(spec, source_cfg)
    general = mapped["general"]
    assert general["default_quality"] == "refined"
    assert general["translation_style"] == "formal"
    assert general["target_profile"] == "arabic-media"
    assert general["arabic_gender_mode"] == "targeted"
    assert general["qa_mode"] == "pro"
    assert general["context_memory"] == "smart"
    assert general["context"] == "A desert rescue drama."
    assert general["context_file"] == "context.txt"
    assert general["glossary"] == "glossary.json"
    assert general["show_name"] == "Night Watch"
    assert general["scene_aware_batching"] is False
    assert general["batch_token_budget"] == 640
    assert general["parallel"] == 3 and general["request_interval"] == 0.25
    assert general["fallback_providers"] == ["gemini"]
    assert general["translation_memory"] == "memory.sqlite3"
    assert general["glossary_analysis"] == "local"
    assert general["bilingual_output"] is True
    assert general["add_translator_note"] is True
    assert general["translator_note_text"] == "Translated by SubNyx"
    assert general["_credit_contributor"] == "Alex"
    assert mapped["providers"]["openrouter"]["sort"] == "throughput"
    assert mapped["providers"]["openrouter"]["provider_order"] == ["OpenAI", "Anthropic"]
    assert mapped["providers"]["openrouter"]["allow_fallbacks"] is False
    assert mapped["providers"]["openrouter"]["reasoning_effort"] == "low"
    assert source_cfg["general"]["default_quality"] == "balanced"


@pytest.mark.parametrize("saved_default", [False, True])
def test_gui_translator_note_auto_ignores_saved_switch(tmp_path, saved_default):
    cfg = configured()
    cfg["general"]["add_translator_note"] = saved_default
    spec = advanced_spec(source_file(tmp_path), translator_note="auto")
    mapped = GuiJobService._configured_copy(spec, cfg)
    assert mapped["general"]["add_translator_note"] is True
    assert cfg["general"]["add_translator_note"] is saved_default


def test_multi_target_runs_one_pass_per_target_and_aggregates_usage(tmp_path):
    source = source_file(tmp_path)
    calls = []

    def translator(path, _source, target, provider, cfg, **kwargs):
        calls.append(target)
        kwargs["usage"].record(provider, cfg["providers"][provider]["model"], 0.01, {"usage": {"total_tokens": 10}})
        output = path.with_name(f"advanced.{target}.srt")
        output.write_text(f"\ufeff1\n00:00:01,000 --> 00:00:02,000\n{target}\n", encoding="utf-8")
        kwargs["trace"]["target"] = target
        return output

    service = GuiJobService(configured, translator)
    try:
        job = service.submit(advanced_spec(
            source, target_languages=("ar", "fr"), target_profile="auto",
            glossary=None, bilingual=False,
        ))
        result = wait(service, job.id)
        assert result["state"] == "completed"
        assert calls == ["ar", "fr"]
        assert result["usage"]["request_count"] == 2
        assert result["usage"]["total_tokens"] == 20
        assert set(result["artifacts"]) >= {"target-ar", "target-fr"}
        report = json.loads(Path(result["report_path"]).read_text(encoding="utf-8"))
        assert report["target_languages"] == ["ar", "fr"]
        assert set(report["trace"]["targets"]) == {"ar", "fr"}
    finally:
        service.shutdown()


def test_bilingual_source_lines_are_added_after_target_language_qa(tmp_path, monkeypatch):
    source = source_file(tmp_path)
    monkeypatch.setattr(
        core, "translate_units",
        lambda units, *args, **kwargs: {unit.id: "مرحبًا يا مايا." for unit in units},
    )
    cfg = core.default_config()
    cfg["general"]["bilingual_output"] = True
    trace = {}
    output = core.translate_subtitle_file(
        source, "en", "ar", "free", cfg, overwrite=True, trace=trace,
    )
    text = output.read_text(encoding="utf-8-sig")
    assert "Hello Maya." in text and "مرحبًا يا مايا." in text
    assert trace["multilingual_qa"]["status"] == "passed"
    assert trace["bilingual_output"]["extra_provider_requests"] == 0


def test_gui_promotes_real_qa_warning_to_completed_with_warnings(tmp_path):
    source = source_file(tmp_path)

    def translator(path, *_args, **kwargs):
        output = path.with_name("advanced.ar.srt")
        output.write_text("\ufeffwarning output", encoding="utf-8")
        kwargs["trace"]["multilingual_qa"] = {"status": "warning", "warnings": ["mixed script"]}
        return output

    service = GuiJobService(configured, translator)
    try:
        result = wait(service, service.submit(advanced_spec(source, report_json=False)).id)
        assert result["state"] == "completed-with-warnings"
        assert "QA warnings" in result["message"]
    finally:
        service.shutdown()


def test_estimate_only_makes_no_provider_request_even_if_provider_unconfigured(tmp_path):
    source = source_file(tmp_path)
    calls = []
    service = GuiJobService(core.default_config, lambda *args, **kwargs: calls.append(True))
    try:
        job = service.submit(GuiJobSpec(
            input_path=str(source), provider="openai", target_languages=("ar", "fr"),
            estimate_cost=True, estimate_only=True,
            price_input_per_million=1.0, price_output_per_million=2.0,
        ))
        result = wait(service, job.id)
        assert result["state"] == "completed"
        assert calls == []
        estimate = result["usage"]["estimate"]
        assert estimate["target_count"] == 2
        # Target profiles and applicable context can differ in size.
        assert estimate["estimated_cost_all_targets"] == pytest.approx((
            estimate["estimated_input_tokens_all_targets"] + 2 * estimate["estimated_output_tokens_all_targets"]
        ) / 1_000_000)
        assert Path(result["report_path"]).is_file()
    finally:
        service.shutdown()


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"estimate_only": True, "estimate_cost": False}, "requires cost estimation"),
        ({"price_input_per_million": 1.0, "price_output_per_million": None}, "supplied together"),
        ({"price_input_per_million": -1.0, "price_output_per_million": 1.0}, "cannot be negative"),
        ({"context_token_budget": 99}, "between 100 and 20000"),
    ],
)
def test_invalid_advanced_combinations_fail_before_a_job(tmp_path, changes, message):
    with pytest.raises(ValueError, match=message):
        advanced_spec(source_file(tmp_path), **changes)


def test_direct_provider_rejects_ai_glossary_but_allows_local_analysis(tmp_path):
    source = source_file(tmp_path)
    service = GuiJobService(core.default_config, lambda *args, **kwargs: source)
    try:
        with pytest.raises(ValueError, match="does not support AI glossary analysis"):
            service.submit(GuiJobSpec(input_path=str(source), provider="free", glossary_analysis="ai"))
        job = service.submit(GuiJobSpec(input_path=str(source), provider="free", glossary_analysis="local"))
        assert job.id
    finally:
        service.shutdown()


def test_selected_provider_cannot_appear_in_its_own_fallback_chain(tmp_path):
    source = source_file(tmp_path)
    service = GuiJobService(configured, lambda *args, **kwargs: source)
    try:
        with pytest.raises(ValueError, match="cannot include the selected"):
            service.submit(GuiJobSpec(
                input_path=str(source), provider="openrouter", fallback_providers=("ai:openrouter",),
            ))
    finally:
        service.shutdown()


def test_multi_target_profile_conflict_is_rejected_before_provider_work(tmp_path):
    source = source_file(tmp_path)
    calls = []
    service = GuiJobService(configured, lambda *args, **kwargs: calls.append(True))
    try:
        with pytest.raises(ValueError, match="not compatible with target language 'fr'"):
            service.submit(advanced_spec(
                source, target_languages=("ar", "fr"), target_profile="arabic-media",
            ))
        assert calls == []
        assert not (tmp_path / "advanced.ar.srt").exists()
    finally:
        service.shutdown()


def test_multi_target_glossary_conflict_is_rejected_before_provider_work(tmp_path):
    source = source_file(tmp_path)
    calls = []
    service = GuiJobService(configured, lambda *args, **kwargs: calls.append(True))
    try:
        with pytest.raises(ValueError, match="target-specific glossary"):
            service.submit(advanced_spec(
                source, target_languages=("ar", "fr"), target_profile="auto",
                glossary="arabic-glossary.json",
            ))
        assert calls == []
    finally:
        service.shutdown()


def test_srt_translator_note_is_at_top_for_first_three_seconds(tmp_path):
    source = source_file(tmp_path)
    output = core.add_translator_note_to_output(
        source.read_text(encoding="utf-8"), ".srt", "Translated by Nyx",
    )
    document = core.parse_subtitle_text(output, ".srt")
    assert [unit.id for unit in document.units] == ["1", "2"]
    assert document.units[0].tags["__start__"] == "00:00:00,000"
    assert document.units[0].tags["__end__"] == "00:00:03,000"
    assert document.units[0].original_text == "{\\an8}Translated by Nyx"
    assert document.units[0].text == "Translated by Nyx"
    assert core.rebuild_subtitle(document, {"1": document.units[0].text}).splitlines().count(r"{\an8}Translated by Nyx") == 1


def test_browser_payload_maps_every_gate5_option_and_disables_prompt_only_controls():
    root = Path(__file__).parents[1]
    script = (root / "nyx_ai_translator" / "gui" / "static" / "nyx.js").read_text(encoding="utf-8")
    for field in (
        "target_languages", "bilingual", "translation_style", "target_profile",
        "qa_mode", "context_memory", "context_file", "glossary", "show_name",
        "batch_mode", "batch_tokens", "parallel", "request_interval",
        "fallback_providers", "translation_memory", "glossary_analysis",
        "context_token_budget", "estimate_cost", "estimate_only",
        "price_input_per_million", "price_output_per_million", "resume",
        "checkpoint_dir", "contributor_opt_in", "translator_note_text",
        "review_csv", "review_html", "openrouter_sort",
        "openrouter_provider_order", "openrouter_allow_fallbacks", "reasoning_effort",
    ):
        assert f"{field}:" in script
    assert "does not accept prompt context or style instructions" in script
    assert "most target languages do not need this control" in script
    assert "updateGenderApplicability" in script
    assert "Bilingual composition is local and adds no provider tokens" in script
    assert "A glossary is target-specific" in script
    assert "Validating settings before any provider request" in script


def test_cli_parity_contract_remains_complete_after_gate5():
    assert len(CLI_GUI_PARITY) == 105
    assert CLI_GUI_PARITY["--episode-workers"]["exposure"] == "gui"
    assert all(
        item["exposure"] in {"gui", "derived", "cli-only", "not-applicable"}
        for item in CLI_GUI_PARITY.values()
    )
