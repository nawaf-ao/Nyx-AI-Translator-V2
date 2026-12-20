from pathlib import Path

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderError
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.providers.protocol import translation_prompt


def _source(tmp_path: Path) -> Path:
    path = tmp_path / "review.srt"
    path.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nHello there.\n",
        encoding="utf-8",
    )
    return path


def test_optional_semantic_review_provider_failure_keeps_validated_draft(
    tmp_path, monkeypatch,
):
    source = _source(tmp_path)
    calls = 0

    def fake_translate(units, *_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {units[0].id: "مرحبا بك."}
        raise ProviderError("provider-unavailable", "provider HTTP 400", True)

    monkeypatch.setattr(core, "translate_units", fake_translate)
    monkeypatch.setattr(
        core,
        "selective_review_candidates",
        lambda doc, *_args, **_kwargs: [doc.units[0]],
    )
    cfg = core.default_config()
    cfg["general"]["default_quality"] = "refined"
    trace = {}
    messages = []

    output = core.translate_subtitle_file(
        source,
        "en",
        "ar",
        "openrouter",
        cfg,
        overwrite=True,
        trace=trace,
        progress=messages.append,
    )

    assert "مرحبا بك." in output.read_text(encoding="utf-8")
    assert trace["selective_review"]["skipped_ids"] == ["1"]
    assert trace["selective_review"]["skip_categories"] == ["provider-unavailable"]
    assert any("retaining validated draft" in message for message in messages)


def test_optional_semantic_review_does_not_hide_authentication_failure(
    tmp_path, monkeypatch,
):
    source = _source(tmp_path)
    calls = 0

    def fake_translate(units, *_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {units[0].id: "مرحبا بك."}
        raise ProviderError("authentication", "provider authentication failed")

    monkeypatch.setattr(core, "translate_units", fake_translate)
    monkeypatch.setattr(
        core,
        "selective_review_candidates",
        lambda doc, *_args, **_kwargs: [doc.units[0]],
    )
    cfg = core.default_config()
    cfg["general"]["default_quality"] = "refined"

    with pytest.raises(ProviderError, match="authentication"):
        core.translate_subtitle_file(
            source, "en", "ar", "openrouter", cfg, overwrite=True,
        )


def test_final_script_leakage_retry_receives_failed_draft_and_strict_contract(
    tmp_path, monkeypatch,
):
    source = tmp_path / "hybrid.srt"
    source.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nSit down, Shuu!\n",
        encoding="utf-8",
    )
    calls = 0

    def fake_translate(units, *_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"1": "اجلس، شuu!"}
        assert units[0].tags["__review_strict__"] == "1"
        assert units[0].tags["__review_script_leakage__"] == "1"
        assert units[0].tags["__review_translation__"] == "اجلس، شuu!"
        return {"1": "اجلس، شو!"}

    monkeypatch.setattr(core, "translate_units", fake_translate)
    monkeypatch.setattr(
        core,
        "selective_review_candidates",
        lambda *_args, **_kwargs: [],
    )
    cfg = core.default_config()
    cfg["general"]["default_quality"] = "refined"

    output = core.translate_subtitle_file(
        source, "en", "ar", "openrouter", cfg, overwrite=True,
    )

    assert calls == 2
    assert "اجلس، شو!" in output.read_text(encoding="utf-8")


def test_complete_resumed_checkpoint_still_runs_final_qa_repair(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(core, "translation_contract_fingerprint", lambda *args, **kwargs: "")
    source = tmp_path / "resumed-hybrid.srt"
    source.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nSit down, Shuu!\n",
        encoding="utf-8",
    )
    cfg = core.default_config()
    cfg["general"]["qa_mode"] = "pro"
    # Balanced now gives prompt models smart context (Phase 23 F10), which changes the
    # checkpoint context fingerprint; this test is about resume, so keep context off.
    cfg["general"]["context_memory"] = "none"
    cfg["_runtime"] = {"explicit_quality_controls": ["qa_mode", "context_memory"]}
    checkpoint_dir = tmp_path / "checkpoints"
    checkpoint = core.checkpoint_path_for(source, checkpoint_dir)
    core.save_checkpoint(
        checkpoint,
        source,
        "en",
        "ar",
        "openrouter",
        core.provider_model_name("openrouter", cfg),
        {"1": "اجلس، شuu!"},
    )
    seen = []

    def fake_translate(units, *_args, **_kwargs):
        seen.extend(unit.id for unit in units)
        assert units[0].tags["__review_strict__"] == "1"
        return {"1": "اجلس، شو!"}

    monkeypatch.setattr(core, "translate_units", fake_translate)

    output = core.translate_subtitle_file(
        source,
        "en",
        "ar",
        "openrouter",
        cfg,
        overwrite=True,
        resume=True,
        checkpoint_dir=checkpoint_dir,
    )

    assert seen == ["1"]
    assert "اجلس، شو!" in output.read_text(encoding="utf-8")


def test_script_leakage_review_prompt_requires_target_script_rewrite():
    unit = TranslationUnit(
        "1",
        "Do not let anyone escape!",
        "Do not let anyone escape!",
        tags={
            "__review_strict__": "1",
            "__review_script_leakage__": "1",
        },
    )

    messages = translation_prompt([unit], "en", "ar")

    assert "Target-script repair" in messages[0]["content"]
    assert "using Arabic letters" in messages[0]["content"]
    assert '"target_script_leakage": true' in messages[1]["content"]


def test_confirmed_size_rejection_is_bisected_without_transport_retries(monkeypatch):
    units = [
        TranslationUnit(str(index), f"Line {index}", f"Line {index}")
        for index in range(1, 5)
    ]
    calls = []

    def fake_translate(chunk, *_args, **_kwargs):
        calls.append(len(chunk))
        if len(chunk) > 1:
            raise ProviderError("request-size", "context length exceeded", status=400)
        return {chunk[0].id: f"AR-{chunk[0].id}"}

    monkeypatch.setattr(core, "translate_chunk", fake_translate)
    result = core.translate_units(
        units,
        "en",
        "ar",
        "openrouter",
        core.default_config(),
        max_chars=10000,
        context_mode="none",
    )

    assert result == {str(index): f"AR-{index}" for index in range(1, 5)}
    assert calls == [4, 2, 1, 1, 2, 1, 1]


@pytest.mark.parametrize("source,draft,candidate,accept", [
    ("I saw 3.", "J’ai vu 3.", "J’ai vu 5.", False),
    ("I saw 3.", "J’ai vu 5.", "J’en ai vu ٣.", True),
    ("I saw 3.", "J’en ai vu trois.", "Je les ai vus trois.", True),
    ("I saw 3.", "J’en ai vu trois.", "J’en ai vu 5.", False),
    ("- Hi!\n- Bye!", "Salut!<ASS_BREAK_1>Adieu!", "Bonjour!<ASS_BREAK_1>Adieu!", True),
    ("- Hi 3!\n- Bye!", "- Salut trois!<ASS_BREAK_1>- Adieu!", "Salut trois!<ASS_BREAK_1>Adieu!", False),
    ("You two won.", "Tu as gagné.", "Vous avez gagné.", True),
    ("- Hi!\n- Bye!", "- Salut!<ASS_BREAK_1>- Adieu!", "Salut!<ASS_BREAK_1>Adieu!", False),
    ("Stay here.", "Reste ici.", "Reste ici.", True),
    ("Stay here.", "Reste ici.", "Ne pars pas.", True),
    ("Stay here.", "Reste ici.", "<i>Reste</i> ici.", False),
])
@pytest.mark.parametrize("strict", [False, True])
def test_g2_review_preserves_source_evidence(tmp_path, monkeypatch, source, draft, candidate, accept, strict):
    path = _source(tmp_path)
    path.write_text(f"1\n00:00:01,000 --> 00:00:02,000\n{source}\n", encoding="utf8")
    calls = []

    def send(units, *args, **kwargs):
        calls.append([u.id for u in units])
        return {"1": draft if len(calls) == 1 else units[0].text if strict and len(calls) == 2 else candidate}

    monkeypatch.setattr(core, "translate_units", send)
    monkeypatch.setattr(core, "selective_review_candidates", lambda doc, *a, **kw: doc.units)
    cfg = core.default_config()
    cfg["general"].update(default_quality="refined", add_translator_note=False)
    trace = {}
    out = core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg, trace=trace)
    assert calls == [["1"]] * (3 if strict else 2)
    assert (candidate if accept else draft).replace("<ASS_BREAK_1>", "\n") in out.read_text(encoding="utf8")
    if not accept:
        assert trace["selective_review"]["skipped_ids"] == ["1"]
        assert "review-regression" in trace["selective_review"]["skip_categories"]


@pytest.mark.parametrize("tag,value", [
    ("__project_cast__", '{"named_people":[["Maya","female"]]}'),
    ("__scene_terms__", '{"Maya":"Maya"}'),
])
def test_g2_review_protects_established_names(tmp_path, monkeypatch, tag, value):
    path = _source(tmp_path)
    path.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello Maya.\n")
    calls = []

    def send(units, *args, **kwargs):
        calls.append([u.id for u in units])
        return {"1": "Bonjour Maya." if len(calls) == 1 else "Bonjour."}

    def candidates(doc, *args, **kwargs):
        doc.units[0].tags[tag] = value
        return doc.units

    monkeypatch.setattr(core, "translate_units", send)
    monkeypatch.setattr(core, "selective_review_candidates", candidates)
    cfg = core.default_config()
    cfg["general"].update(default_quality="refined", add_translator_note=False)
    out = core.translate_subtitle_file(path, "en", "fr", "openrouter", cfg)
    assert calls == [["1"], ["1"]]
    assert "Bonjour Maya." in out.read_text(encoding="utf8")


@pytest.mark.parametrize("draft,answer,keep", [
    ("أنتَ هنا.", "أنتِ هنا.", True),
    ("أنتِ هنا.", "أنتَ هنا.", False),
    ("أنتَ هنا.", "أنتَ هنا Я.", True),
])
def test_g2_arabic_review_uses_source_title(tmp_path, monkeypatch, draft, answer, keep):
    path = _source(tmp_path)
    path.write_text("1\n00:00:01,000 --> 00:00:02,000\nYou are here.\n")
    calls = []

    def send(units, *args, **kwargs):
        calls.append([u.id for u in units])
        return {"1": draft if len(calls) == 1 else answer}

    def candidates(doc, *args, **kwargs):
        doc.units[0].tags["__reply_evidence__"] = '{"source_title":"Mr. Smith"}'
        return doc.units

    monkeypatch.setattr(core, "translate_units", send)
    monkeypatch.setattr(core, "selective_review_candidates", candidates)
    cfg = core.default_config()
    cfg["general"].update(default_quality="refined", add_translator_note=False)
    out = core.translate_subtitle_file(path, "en", "ar", "openrouter", cfg)
    assert calls == [["1"], ["1"]]
    assert (draft if keep else answer) in out.read_text(encoding="utf8")
