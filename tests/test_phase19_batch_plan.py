from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.scheduler import chunk_units


def units():
    return [TranslationUnit(str(i), "Hello.", "Hello.", tags={
        "__start__": f"00:00:{i * 4:02d}.000", "__end__": f"00:00:{i * 4 + 1:02d}.000",
    }) for i in range(10)]


def test_packing_does_not_turn_short_pauses_into_single_cue_requests():
    source = units()
    plan = []
    packed = chunk_units(source, max_tokens=900, packed=True, plan=plan)
    assert len(packed) == 1
    assert packed[0] == source
    assert plan[0]["cues"] == 10
    assert len(chunk_units(source, scene_aware=True)) == 10


def test_long_pause_and_oversized_cue_are_explicit():
    source = units()[:2]
    source[1].tags["__start__"] = "00:01:00.000"
    plan = []
    assert len(chunk_units(source, packed=True, plan=plan)) == 2
    assert plan[0]["reason"] == "long pause"
    huge = TranslationUnit("big", "中" * 1000, "")
    plan = []
    assert chunk_units([huge], max_tokens=100, packed=True, plan=plan) == [[huge]]
    assert plan[0]["oversized"]


def test_budgeted_packing_preserves_every_id_exactly_once():
    source = units()
    plan = []
    chunks = chunk_units(source, max_tokens=100, packed=True, plan=plan)
    assert [u.id for chunk in chunks for u in chunk] == [u.id for u in source]
    assert all(row["estimated_cue_tokens"] <= 100 for row in plan)


def test_packed_defaults_round_trip_and_estimation_use_same_plan(tmp_path):
    from nyx_ai_translator import core
    from nyx_ai_translator.gui.app import _estimate_units
    from nyx_ai_translator.gui.settings import GuiDefaults
    cfg = core.default_config()
    settings = GuiDefaults(batch_mode="packed")
    settings.apply(cfg)
    assert GuiDefaults.from_config(cfg).batch_mode == "packed"
    path = tmp_path / "sample.en.srt"
    path.write_text("\n\n".join(f"{u.id}\n{u.tags['__start__']} --> {u.tags['__end__']}\n{u.text}" for u in units()), encoding="utf-8")
    result = _estimate_units([path], target_count=1, batch_tokens=900,
        context_token_budget=800, context="", provider="openrouter",
        glossary_analysis="off", quality="balanced", batch_mode="packed")
    assert result["translation_batches_per_target"] == 1
    assert result["batch_plan"][0]["cues"] == 10
    assert result["batch_plan"][0]["estimated_input_tokens"] > 500


def test_every_batch_control_refreshes_visible_estimate():
    from pathlib import Path
    script = (Path(__file__).parents[1] / "nyx_ai_translator/gui/static/nyx.js").read_text(encoding="utf-8")
    listener = next(line for line in script.splitlines() if '"batchTokens"' in line and '.forEach((id)' in line)
    for name in ("batchMode", "sceneGapPreset", "sceneGapSeconds", "parallelWorkers", "additionalTargets"):
        assert f'"{name}"' in listener
