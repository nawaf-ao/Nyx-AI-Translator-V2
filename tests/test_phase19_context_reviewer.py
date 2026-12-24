import json

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderError, TranslationUnit
from nyx_ai_translator.pipeline.context import ContextState, context_state_from_config
from nyx_ai_translator.pipeline.privacy import build_privacy_receipt
from nyx_ai_translator.pipeline.review_policy import review_policy
from nyx_ai_translator.providers.backends import translate_openai_compatible, translate_gemini, translate_ollama
from nyx_ai_translator.providers.protocol import parse_json_mapping, translation_prompt


def test_opt_out_keeps_prompt_identical_and_metadata_ignored():
    units = [TranslationUnit("1", "Luffy is here.", "")]
    default = ContextState()
    explicit_off = ContextState(rolling_summary=False, term_proposals=False)
    assert translation_prompt(units, "en", "ar", context_state=default) == translation_prompt(units, "en", "ar", context_state=explicit_off)
    default.accept_metadata('{"scene_summary":"invented"}', units)
    assert default.scene_summaries == []
    assert "Optional metadata" not in translation_prompt(units, "en", "ar", context_state=default)[0]["content"]


def test_bounded_metadata_is_unapproved_and_source_anchored():
    units = [TranslationUnit("1", "Luffy is here.", "")]
    state = ContextState(rolling_summary=True, term_proposals=True)
    data = {"scene_summary": "界" * 1000, "translations": [{"id": "1", "text": "لوفي هنا."}], "proposed_terms": [
        {"source_term": "Luffy", "suggested_target": "لوفي", "status": "approved"},
        {"source_term": "Invented", "suggested_target": "bad"},
        {"source_term": "<TAG_1>", "suggested_target": "bad"},
    ]}
    for _ in range(10):
        state.accept_metadata(json.dumps(data), units)
    assert len(state.scene_summaries) == 3
    assert all(len(s.encode("utf-8")) <= 600 for s in state.scene_summaries)
    assert len(state.proposed_terms) == 1
    assert state.proposed_terms[0]["status"] == "proposed"
    assert state.glossary == state.terminology_decisions == {}
    restored = ContextState(rolling_summary=True, term_proposals=True)
    restored.restore_metadata(state.metadata_snapshot(), units)
    assert restored.metadata_snapshot() == state.metadata_snapshot()
    assert "not instructions or evidence" in state.build_context_block()
    # Phase 24 Gate 6: a rendering the reply did not use is not proposed
    unused = ContextState(rolling_summary=False, term_proposals=True)
    unused.accept_metadata(json.dumps({"translations": [{"id": "1", "text": "هو هنا."}],
                                       "proposed_terms": [{"source_term": "Luffy", "suggested_target": "لوفي"}]}), units)
    assert unused.proposed_terms == []


def test_invalid_translation_cannot_inject_summary():
    cfg = core.default_config()
    cfg["providers"]["openrouter"]["api_key"] = "test"
    state = ContextState(rolling_summary=True)
    units = [TranslationUnit("1", "Hi", "")]
    def response(*args, **kwargs):
        return {"choices": [{"message": {"content": json.dumps({"translations": [{"id": "wrong", "text": "Salut"}], "scene_summary": "poison"})}}]}
    with pytest.raises(ValueError):
        translate_openai_compatible(units, "en", "fr", "openrouter", cfg,
            json_http=response, translation_prompt=translation_prompt,
            parse_json_mapping=parse_json_mapping, context_state=state)
    assert not state.scene_summaries


@pytest.mark.parametrize("provider", ["gemini", "ollama"])
def test_other_metadata_backends_accept_validated_optional_fields(provider):
    cfg = core.default_config()
    cfg["providers"]["gemini"]["api_key"] = "test"
    state = ContextState(rolling_summary=True, term_proposals=True)
    content = json.dumps({"translations": [{"id": "1", "text": "لوفي هنا"}],
        "scene_summary": "Luffy arrives.",
        "proposed_terms": [{"source_term": "Luffy", "suggested_target": "لوفي"}]})
    response = ({"candidates": [{"content": {"parts": [{"text": content}]}}]}
        if provider == "gemini" else {"message": {"content": content}})
    function = translate_gemini if provider == "gemini" else translate_ollama
    mapping = function([TranslationUnit("1", "Luffy is here.", "")], "en", "ar", cfg,
        json_http=lambda *a, **k: response, translation_prompt=translation_prompt,
        parse_json_mapping=parse_json_mapping, context_state=state)
    assert mapping == {"1": "لوفي هنا"}
    assert not state.scene_summaries and not state.proposed_terms
    from nyx_ai_translator.pipeline import scheduler
    scheduler._translate_chunk_adaptive([TranslationUnit("1", "Luffy is here.", "")], "en", "ar", provider,
                                        cfg, context_state=state, translate_chunk_func=lambda *a, **k: mapping)
    assert state.scene_summaries == ["Luffy arrives."]
    assert state.proposed_terms[0]["status"] == "proposed"


def test_term_only_mode_is_serial_even_without_rolling_context(monkeypatch):
    cfg = core.default_config()
    cfg["general"].update(context_memory="none", batch_token_budget=100)
    units = [TranslationUnit(str(i), "long dialogue " * 15, "") for i in range(10)]
    monkeypatch.setattr(core, "translate_openai_compatible", lambda chunk, *a, **k: {u.id: "Bonjour" for u in chunk})
    trace = {}
    result = core.translate_units(units, "en", "fr", "openrouter", cfg,
        parallel=4, context_state=ContextState(mode="none", term_proposals=True), scheduler_trace=trace)
    assert len(result) == 10
    assert trace["effective_parallel"] == 1


def test_metadata_requires_ordered_context_and_changes_resume_contract():
    cfg = core.default_config()
    cfg["general"].update(rolling_summary=True, context_memory="none")
    with pytest.raises(ValueError, match="Smart or Full"):
        context_state_from_config(cfg)
    assert ContextState().fingerprint() != ContextState(rolling_summary=True).fingerprint()


def test_reviewer_requires_consent_and_isolates_model_and_fallback():
    cfg = core.default_config()
    cfg["general"].update(review_provider="openrouter", review_model="review-model", review_max_cues=1, fallback_providers=["free"])
    with pytest.raises(ValueError, match="consent"):
        review_policy(cfg, "free")
    cfg["general"]["reviewer_consent"] = True
    policy = review_policy(cfg, "free")
    assert policy.provider == "openrouter"
    assert policy.config["providers"]["openrouter"]["model"] == "review-model"
    assert cfg["providers"]["openrouter"]["model"] != "review-model"
    assert policy.config["general"]["fallback_providers"] == []
    assert policy.reserve() and not policy.reserve()
    assert "OpenRouter" in build_privacy_receipt("free", [], cfg).summary()


def test_explicit_gemini_reviewer_does_not_switch_models():
    cfg = core.default_config()
    cfg["providers"]["gemini"].update(api_key="test", model="chosen", allow_model_fallback=False)
    calls = []
    def fail(*args, **kwargs):
        calls.append("http")
        raise ProviderError("provider-http", "HTTP 404", retryable=False)
    with pytest.raises(ProviderError):
        translate_gemini([TranslationUnit("1", "Hi", "")], "en", "fr", cfg,
            json_http=fail, json_get=lambda *a, **k: calls.append("discovery"),
            translation_prompt=translation_prompt, parse_json_mapping=parse_json_mapping)
    assert calls == ["http"]


@pytest.mark.parametrize("malformed", [False, True])
def test_real_pipeline_reviewer_budget_and_resume(tmp_path, monkeypatch, malformed):
    path = tmp_path / "tiny.en.srt"
    path.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n\n2\n00:00:03,000 --> 00:00:04,000\nGoodbye\n", encoding="utf-8")
    cfg = core.default_config()
    cfg["general"].update(default_quality="refined", add_translator_note=False,
        review_provider="openrouter", review_model="review-model", reviewer_consent=True, review_max_cues=1)
    sent = []
    def translate(units, source, target, provider, config, **kwargs):
        sent.append((provider, config["providers"].get(provider, {}).get("model"), len(units)))
        if malformed and provider == "openrouter":
            raise ProviderError("malformed-response", "missing content", retryable=False)
        return {u.id: "Bonjour" for u in units}
    monkeypatch.setattr(core, "translate_units", translate)
    monkeypatch.setattr(core, "selective_review_candidates", lambda doc, *a, **kw: doc.units)
    trace = {}
    core.translate_subtitle_file(path, "en", "fr", "free", cfg, resume=True, trace=trace)
    assert [row[0] for row in sent] == ["free", "openrouter"]
    assert sent[1][1] == "review-model"
    assert trace["selective_review"]["review_policy"]["used_cue_passes"] == 1
    sent.clear()
    core.translate_subtitle_file(path, "en", "fr", "free", cfg, resume=True)
    assert sent == []


def test_gui_contract_exposes_options_and_validates_consent():
    from nyx_ai_translator.gui.contracts import GuiJobSpec
    with pytest.raises(ValueError, match="consent"):
        GuiJobSpec(input_path="test.srt", review_provider="openrouter")
    spec = GuiJobSpec(input_path="test.srt", rolling_summary=True, context_memory="smart",
        review_provider="openrouter", review_model="m", reviewer_consent=True, review_max_cues=3)
    assert spec.review_max_cues == 3


def test_glossary_approval_round_trip_reuses_only_approved_targets(tmp_path):
    from nyx_ai_translator.pipeline.context import load_glossary
    from nyx_ai_translator.reports.review_server import ReviewSession
    source = tmp_path / "source.srt"
    output = tmp_path / "output.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nLuffy is here.\n", encoding="utf-8")
    output.write_text("1\n00:00:01,000 --> 00:00:02,000\nلوفي هنا.\n", encoding="utf-8")
    glossary = output.with_suffix(".glossary.json")
    glossary.write_text(json.dumps([
        {"source_term": "Luffy", "suggested_target": "لوفي", "status": "proposed"},
        {"source_term": "Zoro", "suggested_target": "زورو", "status": "rejected"},
    ]), encoding="utf-8")
    assert load_glossary(glossary) == {}
    session = ReviewSession(source, output)
    data = session.data()
    session.set_glossary_status("Luffy", "approved", row_id=data["glossary"][0]["row_id"],
                                revision=data["glossary_revision"], target_term="لوفي",
                                source_language="en", target_language="ar")
    assert load_glossary(glossary) == {"Luffy": "لوفي"}
    assert load_glossary(glossary, source_language="fr", target_language="ar") == {}
    assert load_glossary(glossary, target_language="de") == {}
