"""Check the actual agent exchange, including scene scope and the public size limit."""
import json
from unittest.mock import Mock

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.agent.exchange import AGENT_BATCH_PUBLIC_CONTEXT_CHARACTERS, AgentTranslationExchange
from nyx_ai_translator.models import RequestBudgetError, TranslationUnit
from nyx_ai_translator.pipeline.best_review import ARABIC_ADDRESS_RULES
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.privacy import build_privacy_receipt
from nyx_ai_translator.projects.cast import SCENE_WINDOW_OPT_IN, bind_cast, normalize_sheet, scene_cast_block
from nyx_ai_translator.providers.protocol import translation_prompt


def scene(enabled):
    lines = ["Mira arrived.", "Is it ready?", "Wait here.", "Not yet.", "Taro left."]
    cues = [TranslationUnit(str(i), line, line) for i, line in enumerate(lines, 1)]
    sheet, _ = normalize_sheet([
        {"name": "Mira", "gender": "female", "aliases": ["Mirabel"], "note": "shift supervisor"},
        {"name": "Taro", "gender": "male", "aliases": ["Tarik"], "note": "outside window"},
    ])
    bind_cast(cues, sheet, "ar", True, scene_window=SCENE_WINDOW_OPT_IN if enabled else 0)
    return cues


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("index", [0, 1])
def test_agent_scene_list_matches_api_only_for_bound_cues(tmp_path, enabled, index):
    units = [scene(enabled)[index]]
    state = ContextState(user_context="At a station.")
    cfg = core.default_config()
    cfg["general"]["cast_scene_list"] = enabled
    db = tmp_path / "exchange.sqlite"
    with AgentTranslationExchange(db) as exchange:
        exchange.register_job("cast-test")
    seen = []

    def submit():
        with AgentTranslationExchange(db) as exchange:
            batch = exchange.next_batch("cast-test")
            seen.append(batch.public()["guidance"])
            exchange.submit(job_id=batch.job_id, batch_id=batch.batch_id,
                            translations={units[0].id: "وصلت ميرا." if index == 0 else "هل هو جاهز؟"})

    cfg["_runtime"] = dict(agent_exchange={"job_id": "cast-test", "db_path": db},
                           agent_exchange_wait_checkpoint=submit)
    system, user = translation_prompt(units, "en", "ar", state)
    core.translate_agent_assisted(units, "en", "ar", cfg, context_state=state)
    guidance, = seen
    assert "At a station." in guidance["context"]
    assert ("cast_for_this_cue" in guidance.get("cue_notes", "")) == (index == 0)
    for text in (guidance["context"], user["content"]):
        assert ("Mirabel" in text) == ("shift supervisor" in text) == enabled
        assert "Tarik" not in text and "outside window" not in text
    assert "Mirabel" not in system["content"] + guidance["instructions"]
    if enabled:
        assert scene_cast_block(units) in guidance["context"]
    receipt = build_privacy_receipt("agent_assisted", units, cfg, state).as_dict()
    assert ("notes: 1" in receipt["cast_facts_sent"]) == enabled
    assert not any(value in json.dumps(receipt) for value in ("Mira", "shift supervisor", "Tarik"))


def test_agent_will_not_truncate_scene_evidence_or_change_destination(tmp_path, monkeypatch):
    units = scene(True)[:1]
    cfg = core.default_config()
    cfg["general"].update(cast_scene_list=True, fallback_providers=["google_free"])
    cfg["_runtime"] = {"agent_exchange": {"job_id": "cast-test", "db_path": tmp_path / "x.db"}}
    context = ContextState()
    size = AGENT_BATCH_PUBLIC_CONTEXT_CHARACTERS - len(scene_cast_block(units)) - 1
    monkeypatch.setattr(context, "build_context_block", lambda **_: "x" * size)
    backup = Mock(side_effect=AssertionError("unexpected fallback"))
    exchange = Mock(side_effect=AssertionError("unexpected exchange"))
    monkeypatch.setattr(core, "translate_deep_translator_backend", backup)
    monkeypatch.setattr(core, "AgentTranslationExchange", exchange)
    with pytest.raises(RequestBudgetError, match="scene cast"):
        core.translate_chunk(units, "en", "ar", "agent_assisted", cfg, context_state=context)
    backup.assert_not_called()
    exchange.assert_not_called()


def test_arabic_review_keeps_agreement_without_scene_examples():
    assert all(term in ARABIC_ADDRESS_RULES for term in (
        "exactly two listeners", "first-person agreement", "relationships", "mark the id uncertain",
    ))
    assert "daughter-in-law" not in ARABIC_ADDRESS_RULES
