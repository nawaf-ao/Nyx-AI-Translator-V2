"""Gate 1. Exercise the actual prompt, acceptance and planning paths without transport."""
import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import SubtitleDocument, TranslationUnit
from nyx_ai_translator.pipeline import quality, scheduler
from nyx_ai_translator.pipeline.context import ContextState, estimate_context_tokens


def cues(lines):
    return [TranslationUnit(str(i), text, text) for i, text in enumerate(lines, 1)]


def test_smart_after_large_batch_and_oversized_latest_pair():
    units = cues([f"Look at the old station number {i} right here." for i in range(50)])
    state = ContextState(document_units=units)
    state.add_pair([u.text for u in units[:25]], ["ع" * 35 + u.id for u in units[:25]])
    for _ in range(2):
        block = state.build_context_block(current_units=units[25:35], arabic_gender_safety=True)
        assert "ع" * 35 + "25" in block
        assert "Do not infer" in block and "Nearby source cues" in block
        assert estimate_context_tokens(block) <= 800
        state.add_pair(["oversize"], ["中" * 3000])
    state.add_pair([units[24].text], ["new rendering"])
    block = state.build_context_block(current_units=units[25:35])
    assert block.count("new rendering") == 1 and "ع" * 35 + "25" not in block
    assert "oversize" not in block


@pytest.mark.parametrize("mode", ["smart", "full"])
def test_rolling_summary_survives_dense_history(mode):
    units = cues([f"Station {i} has a newly restored platform." for i in range(70)])
    summary = "The last train left the station before the passengers arrived."
    state = ContextState(mode=mode, document_units=units, context_token_budget=800, rolling_summary=True)
    for unit in units[:59]:
        state.add_pair([unit.text], [f"Restored platform at station {unit.id}."])
    state.accept_metadata(json.dumps({"scene_summary": summary}), units[:59])

    block = state.build_context_block(current_units=units[59:60])
    assert summary in block
    assert state.last_selection["summaries"] == 1
    assert "Restored platform at station 59." in block
    assert state.last_selection["nearby_cues"] == 6
    assert estimate_context_tokens(block) <= 800


@pytest.mark.parametrize("budget", [800, 5000])
def test_full_sparse_windows_use_whole_nearest_lines_once(budget):
    units = cues([f"Station {i:03} has a newly restored platform." for i in range(656)])
    state = ContextState(mode="full", document_units=units, context_token_budget=budget)
    current = [units[70], units[580]]
    block = state.build_context_block(current_units=current)
    for i in (66, 69, 71, 579, 581, 584):
        assert block.count(units[i].text) == 1
    assert all(units[i].text not in block for i in (70, 310, 580))
    assert estimate_context_tokens(block) <= budget
    assert state.last_selection["wider_cues"] > 0
    assert state.last_selection["nearby_cues"] == 12
    assert all(line.endswith("platform.") for line in block.splitlines() if line.startswith("- "))


def test_short_vtt_time_in_packed():
    units = cues(["One", "Two"])
    units[0].tags["__end__"] = "00:01.000"
    units[1].tags["__start__"] = "00:16.000"
    assert scheduler.chunk_units(units, packed=True) == [[units[0]], [units[1]]]


def test_review_repetition_alone_exempts_short_replies():
    doc = SubtitleDocument("srt", ".srt", ".srt", [], cues(["Yes.", "Yeah.", "Yep."]))
    def suspects(**kwargs):
        return quality.selective_review_candidates(doc, {u.id: "نعم." for u in doc.units},
                                                   target_language="ar", source_language="en", **kwargs)
    assert not suspects()
    assert [u.id for u in suspects(glossary={"Yeah": "أجل"})] == ["2"]
    doc.units = cues(["Take the supplies to the station.", "Why did the lights go out again?",
                      "See you at the end of the summer."])
    assert len(suspects()) == 3


def reply(values, summary, terms=()):
    content = {"translations": [{"id": k, "text": v} for k, v in values.items()],
               "scene_summary": summary,
               "proposed_terms": [{"source_term": k, "suggested_target": v} for k, v in terms]}
    return {"choices": [{"message": {"content": json.dumps(content)}}]}


def test_unused_conflict_keeps_previous_term():
    state = ContextState(term_proposals=True)
    for rendering in ("gare", "station"):
        data = reply({"1": "La gare."}, "", [("Station", rendering)])
        state.accept_metadata(data["choices"][0]["message"]["content"], cues(["Station"]))
    assert [r["suggested_target"] for r in state.proposed_terms] == ["gare"]
    assert not state.conflicting_terms


def config():
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(api_key="test", structured_replies=False)
    return cfg


@pytest.mark.parametrize("mixed", [True, False])
def test_only_surviving_first_answer_supplies_metadata(monkeypatch, mixed):
    units = cues(["The station is here.", "We will take the train."])
    original = {"2": "Sure! Here are the translations you asked for."}
    if mixed:
        original["1"] = "المحطة هنا."
    replies = iter([reply(original, "first", [("station", "المحطة"), ("train", "Sure")]),
                    reply({"2": "سنستقل القطار."}, "retry", [("train", "القطار")])])
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: next(replies))
    state = ContextState(rolling_summary=True, term_proposals=True)
    result = core.translate_units(units if mixed else units[1:], "en", "ar", "openrouter", config(),
                                  context_state=state)
    assert result["2"] == "سنستقل القطار."
    assert state.scene_summaries == (["first"] if mixed else [])
    assert state.response_context["responses"] == 2
    assert [row["source_term"] for row in state.proposed_terms] == (["station"] if mixed else [])


@pytest.mark.parametrize("mode,gap,expected", [("scene", 2, 10), ("scene", 4, 1), ("fixed", 2, 1), ("packed", 2, 1)])
def test_file_first_pass_matches_estimate(tmp_path, monkeypatch, mode, gap, expected):
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    cfg = config()
    cfg["general"].update(batch_mode=mode, scene_aware_batching=mode == "scene", scene_hard_gap_seconds=gap)
    source = tmp_path / "ten.en.srt"
    source.write_text("".join(f"{i}\n00:00:{4*i:02},000 --> 00:00:{4*i+1:02},000\n"
                               f"The station is here {i}.\n\n" for i in range(1, 11)), encoding="utf-8")
    # The local request-limit preflight also renders the prompt.
    cfg["general"]["request_token_limit"] = 20000
    calls = []
    selected = []

    def send(url, payload, **kwargs):
        message = payload["messages"][-1]["content"]
        selected.append(message.count("  translated: "))
        items = json.loads(message.split("Translate all subtitle text:\n")[-1])
        calls.append([r["id"] for r in items])
        return reply({uid: f"La gare est ici {uid}." for uid in calls[-1]}, "")

    monkeypatch.setattr(core, "json_http", send)
    estimate = core.estimate_file(source, provider="openrouter", cfg=cfg, source_language="en", targets=("fr",))
    assert not calls
    planned = estimate["privacy_receipt"]["planned_context"]
    assert not planned["history_pairs"] and "translation_context_responses" not in estimate["privacy_receipt"]
    trace = {}
    core.translate_subtitle_file(source, "en", "fr", "openrouter", cfg, trace=trace)
    assert len(calls) == expected == estimate["translation_batches_per_target"]
    assert trace["estimate"]["estimated_requests"] == expected
    assert [uid for batch in calls for uid in batch] == list(map(str, range(1, 11)))
    observed = trace["privacy_receipt"]["translation_context_responses"]
    assert observed["responses"] == expected
    assert observed["history_pairs"] == sum(selected)
    assert observed["nearby_cues"] == planned["nearby_cues"]
    assert bool(sum(selected)) == (expected > 1)
    assert "station" not in json.dumps(observed)


@pytest.mark.parametrize("letter", ["a", "ب", "界"])
def test_scene_and_fixed_keep_original_sizing(letter):
    units = cues([letter * 80 for _ in range(60)])
    for mode in ("scene", "fixed"):
        cfg = {"general": {"batch_mode": mode, "scene_aware_batching": mode == "scene"}}
        assert [len(batch) for batch in scheduler.request_batches(units, cfg)] == [29, 29, 2]


@pytest.mark.parametrize("failure", ["split", "retry", "partial", "repair"])
def test_metadata_does_not_escape_recovery(monkeypatch, failure):
    state = ContextState(rolling_summary=True)
    units = cues(["One.", "Two."])
    good = {"1": "Un.", "2": "Deux."}
    attempts = {"split": [{}, {}, {"1": "Un."}, {"2": "Deux."}], "retry": [{}, good],
                "partial": [{"1": "Un."}, {"2": "Deux."}], "repair": [good]}[failure]
    responses = iter([*(reply(values, "discard") for values in attempts), reply(good, "next")])
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: next(responses))
    cfg = config()
    assert core.translate_units(units, "en", "fr", "openrouter", cfg,
                                retry_smaller=failure == "repair", context_state=state) == good
    assert state.scene_summaries == []
    assert core.translate_units(units, "en", "fr", "openrouter", cfg, context_state=state) == good
    assert state.scene_summaries == ["next"]


def test_invalid_optional_metadata_does_not_reject_good_dialogue(monkeypatch):
    state = ContextState(rolling_summary=True)
    response = reply({"1": "Un."}, "\ud800")
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: response)
    assert core.translate_units(cues(["One."]), "en", "fr", "openrouter", config(), context_state=state) == {"1": "Un."}
    assert not state.scene_summaries


def test_agent_context_matches_prompt_and_review_excludes_history(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    cfg = config()
    cfg["_runtime"] = {"agent_exchange": {"job_id": "test", "db_path": tmp_path / "unused.sqlite"}}
    exchange = MagicMock()
    monkeypatch.setattr(core, "AgentTranslationExchange", lambda path: exchange)
    agent = exchange.__enter__.return_value
    agent.wait_for_submission.return_value = {"15": "Arrivée."}
    units = cues([f"Platform {i}" for i in range(30)])
    current = units[14:15]
    state = ContextState(document_units=units, mode="full", context_token_budget=300)
    state.add_pair(["Arrival"], ["Arrivée"])
    prompt = core.translation_prompt(current, "en", "fr", context_state=state)
    assert not state.response_context
    core.translate_agent_assisted(current, "en", "fr", cfg, context_state=state)
    guidance = agent.create_batch.call_args.kwargs["guidance"]["context"]
    assert guidance in prompt[-1]["content"] and estimate_context_tokens(guidance) <= 300
    assert "Wider source window" in guidance and "Arrivée" in guidance
    assert "Arrivée" not in state.source_review_copy().build_context_block(current_units=current)
    assert state.response_context["responses"] == 1


def test_parallel_nearby_counts_only_returned_prompts(monkeypatch):
    units = cues(["One.", "Two.", "Three.", "Four."])
    cfg = config()
    state = ContextState(document_units=units, mode="nearby")
    def send(url, payload, **kwargs):
        message = payload["messages"][-1]["content"]
        assert "  translated: " not in message
        uid = json.loads(message.split("Translate all subtitle text:\n")[-1])[0]["id"]
        return reply({uid: "Bonjour."}, "")
    monkeypatch.setattr(core, "json_http", send)
    core.translate_units(units, "en", "fr", "openrouter", cfg, max_chars=1, context_state=state,
                         parallel=2, context_mode="nearby", request_interval=0)
    assert state.response_context["responses"] == 4
    assert state.response_context["nearby_cues"] == 12
