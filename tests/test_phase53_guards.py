"""Mapped dialogue and provider failures, through the offline OpenRouter boundary."""

import json
from http.client import RemoteDisconnected
from io import BytesIO
from urllib.error import HTTPError

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderError, ProviderUsage, ProviderValidationError, TranslationUnit
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.memory import TranslationMemory
from nyx_ai_translator.pipeline.output_guards import cue_issues
from nyx_ai_translator.providers import http
from nyx_ai_translator.providers.protocol import PAYLOAD_HEADER, parse_json_mapping


@pytest.mark.parametrize(("source", "reply", "target"), [
    ("There is nothing I can do tonight.", "للأسف، لا أستطيع المساعدة الليلة!", "ar"),
    ("The crew needs help.", "\u202bلا أستطيع المساعدة.\u202c", "ar"),
    ("No puedo ayudar.", "I cannot assist.", "en"),
    ("No puedo traducir esto.", "I can't translate this.", "en"),
    ("No puedo traducir esta palabra.", "I can't translate this word.", "en"),
    ("Je ne peux pas traduire ce passage.", "I can’t translate this passage.", "en"),
    ("No puedo traducir esta frase.", "لا أستطيع ترجمة هذه الجملة.", "ar"),
    ("Je ne peux pas le traduire.", "I can’t translate it.", "en"),
    ("Das kann ich nicht übersetzen.", "I cannot translate that!", "en"),
    ("Je ne peux pas aider.", "I can’t help.", "en"),
    ("No puedo ayudar con la mudanza.", "I'm unable to help with the move.", "en"),
    ("Avería en el panel.", "\u200fError: panel offline!", "en"),
    ("Access failure.", "¡Error de acceso!", "es"),
    ("System failure.", "ERROR DEL SISTEMA", "es"),
    ("An exception to the rule.", "Exception à la règle.", "fr"),
    ("Rastrea la ruta.", "Traceback mode is on.", "en"),
    ("Translate the title? No.", "I cannot translate this title.", "en"),
    ("Where is the translation?", "إليك الترجمة المطلوبة.", "ar"),
    ("Error 504! The server is down!", "504 Gateway Timeout", "en"),
    ("The sign says service unavailable.", "Service unavailable.", "en"),
])
def test_dialogue_needs_no_warning(source, reply, target):
    assert cue_issues(source, reply, target) == []


@pytest.mark.parametrize(("reply", "reason"), [
    ("Here are your translations.", "assistant chatter"),
    ("As an AI, I can only discuss text.", "assistant chatter"),
    ("I cannot assist with this translation.", "assistant chatter"),
    ("لا أستطيع المساعدة في ترجمة النص.", "assistant chatter"),
    ("بصفتي مساعدًا، لا أستطيع المساعدة.", "assistant chatter"),
    ("\u200eError: 504 Gateway Timeout", "error message"),
    ("Traceback (most recent call last):", "error message"),
    ("Error 503", "error message"),
    ("  Error 503", "error message"),
    ("502 Bad Gateway", "error message"),
    ("Service unavailable", "error message"),
    ('{"id":"2","text":"Error del sistema."}', "leaked reply structure"),
    ("Un día ", "cut-off"),
])
def test_high_confidence_failure_still_detected(reply, reason):
    assert any(reason in issue for issue in cue_issues("The captain reached the port.", reply, "es"))


@pytest.mark.parametrize(("source", "raw", "reason"), [
    ("System error.", '{}', "missing expected"),
    ("System error.", '{"2":"Error del sistema."}', "unexpected translation"),
    ("System error.", '{"1":"Error del sistema.", "1":"Otra cosa."}', "conflicting duplicate"),
    ("System error.", '{"1":""}', "empty translation"),
    ("System<ASS_BREAK_1>error.", '{"1":"Error del sistema."}', "lost placeholder"),
])
def test_wording_cannot_bypass_mapping_or_structure(source, raw, reason):
    unit = TranslationUnit("1", source, "")
    with pytest.raises(ProviderValidationError, match=reason):
        parse_json_mapping(raw, ["1"], [unit])


def _srt(lines):
    return "\n".join(f"{i}\n00:00:{4*i:02},000 --> 00:00:{4*i+3:02},000\n{text}\n"
                     for i, text in enumerate(lines, 1))


@pytest.fixture
def offline(tmp_path, monkeypatch):
    cfg = core.default_config()
    cfg["providers"]["openrouter"].update(enabled=True, api_key="offline")
    cfg["general"].update(add_translator_note=False, character_name_style="off", request_interval=0,
                          fallback_providers=[], translation_memory=str(tmp_path / "memory.db"))
    monkeypatch.setattr(core, "config_dir", lambda: tmp_path / "config")
    requests = []

    def install(response):
        def send(request, *, timeout):
            user = json.loads(request.data)["messages"][-1]["content"]
            context, delimiter, payload = user.rpartition(PAYLOAD_HEADER)
            requests.append((context, json.loads(payload) if delimiter else None))
            result = response(request, len(requests))
            return BytesIO(result if isinstance(result, bytes) else json.dumps(result).encode())

        monkeypatch.setattr(http, "open_provider_request", send)

    return cfg, requests, install


def _reply(mapping):
    return {"choices": [{"message": {"content": json.dumps(mapping)}}],
            "usage": {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12, "cost": 0.0}}


@pytest.mark.parametrize("mode", ["fast", "balanced", "refined", "best"])
@pytest.mark.parametrize(("target", "subject", "control"), [
    ("ar", ("I can't help.", "لا أستطيع المساعدة."), ("The bus stopped.", "توقفت الحافلة.")),
    ("es", ("System error.", "Error del sistema."), ("The bus stopped.", "El autobús se detuvo.")),
])
@pytest.mark.parametrize("position", ["alone", "first", "last"])
def test_dialogue_survives_file_resume_and_approval(tmp_path, offline, mode, target, subject, control, position):
    cfg, requests, install = offline
    cfg["general"].update(default_quality=mode, best_review_scope="risky")
    rows = {"alone": [subject], "first": [subject, control], "last": [control, subject]}[position]
    source = tmp_path / "dialogue.en.srt"
    original = _srt(src for src, _ in rows)
    source.write_text(original, encoding="utf-8")
    expected = _srt(f"\u202b{text}\u202c" if target == "ar" else text for _, text in rows)
    answers = {str(i): text for i, (_, text) in enumerate(rows, 1)}
    install(lambda *_: _reply(answers))

    # Initial translation, checkpoint hit, then a new run with approved memory only.
    for run in range(3):
        trace, usage = {}, ProviderUsage()
        context = ContextState(user_context="Genre: mystery", show_name="Night Shift")
        output = core.translate_subtitle_file(source, "en", target, "openrouter", cfg, resume=run < 2,
                                              context_state=context, usage=usage, trace=trace)
        assert output.read_text(encoding="utf-8-sig").strip() == expected.strip()
        assert source.read_text(encoding="utf-8") == original
        assert len(requests) == 1
        assert usage.as_dict()["network_attempt_count"] == int(run == 0)
        assert usage.provider_request_counts == ({"openrouter": 1} if run == 0 else {})
        assert not usage.unresolved_cue_ids and not usage.output_guard_retry_cue_count
        assert not trace["selective_review"]["cue_ids"]
        if mode == "best":
            review = trace["best_review"]
            assert review["state"] == "complete" and review["selected"] == review["requests"] == 0
        with TranslationMemory(tmp_path / "memory.db") as db:
            entries = db.entries()
            assert {entry.source_text: entry.target_text for entry in entries} == dict(rows)
            assert {entry.status for entry in entries} == ({"approved"} if run == 2 else {"proposed"})
            if run == 1:
                for entry in entries:
                    db.set_status(entry.id, "approved")
    header, sent = requests[0]
    assert "Genre: mystery" in header and "Night Shift" in header and str(tmp_path) not in header
    assert [(row["id"], row["text"], row.get("speaker")) for row in sent] == [
        (str(i), src, None) for i, (src, _) in enumerate(rows, 1)]


@pytest.mark.parametrize("diagnostic", ["Error: 504 Gateway Timeout", "Traceback (most recent call last):"])
@pytest.mark.parametrize("recovered", [True, False])
def test_retry_only_the_failed_id_and_never_remember_the_diagnostic(tmp_path, offline, recovered, diagnostic):
    cfg, requests, install = offline
    source = tmp_path / "station.en.srt"
    source.write_text(_srt(["System error.", "The train arrived."]), encoding="utf-8")
    valid, corrected = "Error del sistema.", "Llegó el tren."
    install(lambda _, n: _reply({"1": valid, "2": diagnostic} if n == 1 else
                               {"2": corrected if recovered else diagnostic}))
    context, usage = ContextState(), ProviderUsage()
    out = core.translate_subtitle_file(source, "en", "es", "openrouter", cfg, context_state=context, usage=usage)
    assert out.read_text(encoding="utf-8-sig").strip() == _srt([valid, corrected if recovered else "The train arrived."]).strip()
    assert [[row["id"] for row in sent] for _, sent in requests] == [["1", "2"], ["2"]]
    assert "error message" in requests[1][1][0]["previous_answer_rejected"]
    assert diagnostic not in requests[1][0]
    assert usage.as_dict()["network_attempt_count"] == 2 and usage.output_guard_retry_cue_count == 1
    assert usage.unresolved_cue_ids == ([] if recovered else ["2"])
    assert context.history_targets == {"1": valid}
    with TranslationMemory(tmp_path / "memory.db") as db:
        assert {e.target_text for e in db.entries()} == ({valid, corrected} if recovered else {valid})


@pytest.mark.parametrize(("fault", "category"), [
    ("refusal", "blocked"), ("invalid", "malformed-response"), ("http", "provider-http"),
    ("error", "malformed-response"), ("lost", "delivery-uncertain"),
])
def test_provider_channel_is_authoritative(tmp_path, offline, fault, category):
    cfg, requests, install = offline
    lines = ["System error."]
    if fault == "lost":
        lines.append("The bus stopped.")
        cfg["providers"]["openai"].update(enabled=True, api_key="offline")
        cfg["general"]["fallback_providers"] = ["ai:openai"]
    source = tmp_path / "failure.en.srt"
    source.write_text(_srt(lines), encoding="utf-8")

    def fail(request, _):
        if fault == "lost":
            raise RemoteDisconnected()
        if fault == "invalid":
            return b"{"
        if fault == "error":
            return {"error": {"message": "Error del sistema.", "code": 400}}
        if fault == "http":
            raise HTTPError(request.full_url, 400, "bad", {}, BytesIO(b'{"error":{"message":"Error del sistema."}}'))
        return {"choices": [{"message": {"refusal": "Error del sistema."}}]}

    install(fail)
    usage = ProviderUsage()
    with pytest.raises(ProviderError) as error:
        core.translate_subtitle_file(source, "en", "es", "openrouter", cfg, usage=usage)
    assert error.value.category == category
    assert len(requests) == usage.as_dict()["network_attempt_count"] == 1
    assert not usage.validation_split_count and not usage.same_size_retry_count
    assert list(tmp_path.glob("*.srt")) == [source]
    with TranslationMemory(tmp_path / "memory.db") as db:
        assert not db.entries()
