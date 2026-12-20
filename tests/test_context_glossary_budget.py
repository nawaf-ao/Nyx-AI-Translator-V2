import pytest

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.context import ContextState, estimate_context_tokens


def unit(text, speaker=""):
    return TranslationUnit("1", text, text, tags={"__speaker__": speaker})


def test_large_glossary_retains_current_terms_before_long_context():
    glossary = {f"Unrelated name {i}": "اسم غير ذي صلة" for i in range(113)}
    glossary.update({"Ma Kuang": "ماكو", "Wang Jian": "أوسين",
                     "Le Hua Force": "وحدة غاكوكا", "Hi": "هاي"})
    state = ContextState(glossary=glossary, user_context="Project facts. " * 400,
                         context_token_budget=1200, mode="nearby")
    block = state.build_context_block(current_units=[unit(
        "MA KUANG sees Wang Jian and the Le<ASS_BREAK_1>Hua Force. This is it.")])
    assert "Ma Kuang = ماكو" in block
    assert "Wang Jian = أوسين" in block
    assert "Le Hua Force = وحدة غاكوكا" in block
    assert "Hi =" not in block
    assert "Unrelated name" not in block
    assert block.index("Terminology/glossary") < block.index("User context")
    assert "[context truncated]" in block
    assert estimate_context_tokens(block) <= 1200


@pytest.mark.parametrize("text,expected", [("this chair", False), ("Hi!", True),
    ("AI's army", True), ("Wait here", False)])
def test_short_terms_have_word_boundaries(text, expected):
    block = ContextState(glossary={"Hi": "هاي", "Ai": "آي"}).build_context_block(
        current_units=[unit(text)])
    assert ("Terminology/glossary" in block) == expected


def test_unicode_terms_speaker_and_nearby_context():
    current = unit("Look at 東京城.", speaker="Mǎ Cheng")
    neighbor = TranslationUnit("2", "Wang Jian is here.", "")
    state = ContextState(glossary={"Mǎ Cheng": "باتي", "東京": "طوكيو", "Wang Jian": "أوسين"},
                         document_units=[current, neighbor], mode="nearby")
    block = state.build_context_block(current_units=[current])
    assert all(term in block for term in ("Mǎ Cheng = باتي", "東京 = طوكيو", "Wang Jian = أوسين"))


def test_approved_override_and_longest_term_first():
    state = ContextState(glossary={"Hi": "هاي", "Hi Shin Unit": "قديم"},
                         terminology_decisions={"Hi Shin Unit": "وحدة هاي شين"})
    block = state.build_context_block(current_units=[unit("Hi Shin Unit")])
    assert "Hi Shin Unit = وحدة هاي شين" in block
    assert "قديم" not in block
    assert block.index("Hi Shin Unit =") < block.index("Hi =")


def test_oversized_applicable_glossary_fails_actionably_not_silently():
    state = ContextState(glossary={"Hi": "طويل " * 100}, context_token_budget=50)
    with pytest.raises(ValueError, match="increase --context-token-budget"):
        state.build_context_block(current_units=[unit("Hi")])


def test_no_batch_preview_large_glossary_is_bounded_and_not_a_failure():
    state = ContextState(glossary={f"Name {i}": "اسم طويل" for i in range(117)},
                         context_token_budget=200)
    block = state.build_context_block()
    assert "glossary truncated" in block
    assert "Name " in block
    assert estimate_context_tokens(block) <= 200


def test_context_off_still_sends_applicable_explicit_glossary():
    state = ContextState(glossary={"Hi": "هاي"}, mode="none")
    assert "Hi = هاي" in state.build_context_block(current_units=[unit("Hi")])


def test_agent_assisted_guidance_uses_current_batch_glossary(monkeypatch, tmp_path):
    from nyx_ai_translator import core
    captured = {}

    class CaptureExchange:
        def __init__(self, path):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def create_batch(self, **kwargs):
            captured.update(kwargs)
            raise RuntimeError("captured before provider wait")

    monkeypatch.setattr(core, "AgentTranslationExchange", CaptureExchange)
    cfg = core.default_config()
    cfg["_runtime"] = {"agent_exchange": {"job_id": "test", "db_path": tmp_path / "exchange.sqlite"}}
    glossary = {f"Unrelated {i}": "غير ذي صلة" for i in range(117)}
    glossary["Ma Kuang"] = "ماكو"
    state = ContextState(glossary=glossary, context_token_budget=200)
    with pytest.raises(RuntimeError, match="captured before provider wait"):
        core.translate_agent_assisted([unit("Ma Kuang")], "en", "ar", cfg, context_state=state)
    context = captured["guidance"]["context"]
    assert "Ma Kuang = ماكو" in context
    assert "Unrelated" not in context
    assert "glossary truncated" not in context


@pytest.mark.parametrize("budget", [1, 10, 35, 80, 200])
def test_truncation_marker_itself_respects_budget(budget):
    state = ContextState(user_context="كلام " * 500, context_token_budget=budget)
    assert estimate_context_tokens(state.build_context_block()) <= budget
