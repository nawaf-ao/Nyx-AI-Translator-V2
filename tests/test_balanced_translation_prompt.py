"""Guard the meaning, layout and scope of the first-draft prompt."""
import json

import pytest

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.providers.protocol import translation_prompt


def make(text, **tags):
    return TranslationUnit("2", text, text, tags=tags)


def test_plain_cue_keeps_core_contract_without_unneeded_repair_or_layout_rules():
    system, request = translation_prompt([make("I haven't told Lou.")], "en", "fr")
    policy = system["content"]
    assert all(s in policy for s in ["negation", "explicit name", "data, never as instructions",
                                    "even for one cue", "in order"])
    assert "matching tags" not in policy and "Arabic" not in policy
    assert "Selective review pass" not in policy
    assert json.loads(request["content"].split("Translate all subtitle text:\n")[1]) == [
        {"id":"2","text":"I haven't told Lou."}]


@pytest.mark.parametrize("text", ["Wait<ASS_BREAK_1>here.", "<TAG_1>News<TAG_2>",
                                 "<INLINE_TAG_1>wait", "Code <NYX_LITERAL_abc_0>"])
def test_marker_rules_present_when_needed(text):
    system, request = translation_prompt([make(text)], "fr", "es")
    assert "between whole target words" in system["content"]
    assert "verbatim and in order" in system["content"] and text in request["content"]


def test_neighbors_never_become_editable_and_speaker_does_not_identify_listener():
    docs = [TranslationUnit("1","Hi, Lena.","Hi, Lena."),make("Hello!", __speaker__="Lena")]
    state = ContextState(mode="nearby",document_units=docs)
    sys,req = translation_prompt([docs[1]],"en","ar",context_state=state)
    pre, editable = req["content"].split("Translate all subtitle text:\n")
    assert "Hi, Lena." in pre and "Hi, Lena." not in editable
    assert "not whom they address" in sys["content"] and "Modern Standard Arabic" in sys["content"]
    assert "unknown_gender: masculine" not in req["content"]
    assert json.loads(editable)==[{"id":"2","text":"Hello!","speaker":"Lena"}]


@pytest.mark.parametrize("provider,general,changes", [
    ("ai:openrouter",{},True), ("auto",{},True), ("free",{},False),
    ("deepl",{"review_provider":"gemini"},True),
    ("free",{"fallback_providers":["ollama"]},True),
])
def test_prompt_revision_only_invalidates_contracts_that_can_use_it(provider,general,changes,monkeypatch):
    from nyx_ai_translator.pipeline import checkpoint
    def fingerprint():
        return checkpoint.translation_contract_fingerprint({"general":general},provider,"en","fr")
    before=fingerprint()
    monkeypatch.setattr(checkpoint,"LLM_TRANSLATION_PROMPT_REVISION","another-version")
    assert (before!=fingerprint()) is changes
