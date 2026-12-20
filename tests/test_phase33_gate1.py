"""Offline transport and scheduler regressions. All requests end at the injected opener."""
from dataclasses import asdict
from io import BytesIO
import json
import urllib.error

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderError, ProviderUsage, TranslationUnit
from nyx_ai_translator.pipeline import control
from nyx_ai_translator.providers import http


def cues(n=2):
    return [TranslationUnit(str(i), f"Hello {i}", "") for i in range(1, n+1)]


@pytest.fixture
def route(monkeypatch):
    cfg = core.default_config()
    cfg["providers"]["openai"].update(enabled=True, api_key="synthetic")
    cfg["providers"]["deepl"].update(enabled=True, api_key="synthetic")
    cfg["providers"]["gemini"].update(enabled=True, api_key="synthetic", model="old")
    cfg["general"]["request_interval"] = 0
    sends, waits = [], []
    monkeypatch.setattr(control, "retry_wait", lambda delay, sleeper: waits.append(delay))

    def install(reply):
        def send(req, **kwargs):
            sends.append(req)
            result = reply(req, len(sends))
            return BytesIO(result if isinstance(result, bytes) else json.dumps(result).encode())
        monkeypatch.setattr(http, "open_provider_request", send)

    install(lambda *_: pytest.fail("unexpected request"))
    return cfg, install, sends, waits


def reject(status, code=None, delay="0"):
    body = {"error": {"code": code, "message": "Provider returned error PRIVATE-DIALOGUE"}}
    raise urllib.error.HTTPError("https://example.invalid", status, "private", {"Retry-After": delay},
                                 BytesIO(json.dumps(body).encode()))


def chat(content=None, reason="stop", **fields):
    return {"choices": [{"finish_reason": reason, "message": {"content": content, **fields}}]}


def translate(cfg, units, usage, **kw):
    return core.translate_units(units, "en", "fr", "openai", cfg, usage=usage, context_mode="none", **kw)


@pytest.mark.parametrize("status,attempts", [(400, 1), (503, 3)])
def test_outage(route, status, attempts):
    cfg, install, sends, _ = route
    install(lambda *_: reject(status))
    usage = ProviderUsage()
    with pytest.raises(ProviderError) as error:
        translate(cfg, cues(8), usage)
    assert len(sends) == usage.as_dict()["network_attempt_count"] == attempts
    assert "PRIVATE-DIALOGUE" not in str(error.value)


def reject_body(req, status, error):
    raise urllib.error.HTTPError(req.full_url, status, "bad", {"Retry-After": "0"},
                                 BytesIO(json.dumps({"error": error}).encode()))


def test_openrouter_upstream_outage(route):
    cfg, install, sends, waits = route
    cfg["providers"]["openrouter"].update(enabled=True, api_key="synthetic")
    install(lambda req, n: reject_body(req, 400, {"code": 400, "message": "Provider returned error"}))
    usage = ProviderUsage()
    with pytest.raises(ProviderError) as error:
        core.translate_units(cues(8), "en", "fr", "openrouter", cfg, usage=usage, context_mode="none")
    assert error.value.category == "provider-unavailable"
    assert len(sends) == usage.as_dict()["network_attempt_count"] == 3
    assert usage.request_count == 1 and usage.retry_count == len(waits) == 2
    assert all(req.data == sends[0].data for req in sends)


def test_safe_provider_identifiers(route):
    _, install, sends, _ = route
    key = "synthetic-private"
    nested = {"code": key, "param": "x" * 65, "type": "bad value", "message": "PRIVATE-DIALOGUE"}
    error = {"code": 404, "type": "routing_error", "param": "provider.order",
             "message": "No endpoints found matching your data policy. PRIVATE-DIALOGUE",
             "metadata": {"provider_name": "Example-1", "raw": json.dumps({"error": nested})}}
    install(lambda req, n: reject_body(req, 404, error))
    with pytest.raises(ProviderError) as failure:
        http.json_http("https://example.invalid", {}, {"Authorization": "Bearer " + key})
    detail = str(failure.value)
    assert all(field in detail for field in ("code=404", "type=routing_error", "param=provider.order",
                                              "upstream_provider=Example-1", "privacy settings"))
    assert all(text not in detail for text in (key, "PRIVATE-DIALOGUE", "bad value", "xxx", "No endpoints"))
    assert len(sends) == 1 and failure.value.category == "provider-http"


@pytest.mark.parametrize("nested", [False, True])
def test_openrouter_context_length(route, nested):
    cfg, install, sends, waits = route
    error = {"code": 400, "message": "This model's maximum context length is 4096 tokens. PRIVATE-DIALOGUE"}
    if nested:
        error = {"code": 400, "message": "Provider returned error",
                 "metadata": {"raw": json.dumps({"error": error})}}
    install(lambda req, n: reject_body(req, 400, error) if n == 1 else chat(json.dumps({str(n-1): "Bonjour"})))
    usage = ProviderUsage()
    assert translate(cfg, cues(), usage) == {"1": "Bonjour", "2": "Bonjour"}
    assert len(sends) == 3 and not waits and usage.retry_count == 0


@pytest.mark.parametrize("nested", [{"message": "PRIVATE-DIALOGUE"}, {"type": "invalid_request_error"},
                                     {"code": "invalid_parameter", "message": "PRIVATE-DIALOGUE"}])
def test_nested_bad_request_does_not_retry(route, nested):
    _, install, sends, waits = route
    error = {"code": 400, "metadata": {"raw": json.dumps({"error": nested})}}
    if "type" in nested:
        error["message"] = "Provider returned error"
    install(lambda req, n: reject_body(req, 400, error))
    with pytest.raises(ProviderError):
        http.json_http("https://example.invalid", {}, max_retries=8)
    assert len(sends) == 1 and not waits


@pytest.mark.parametrize("limit,attempts", [(0, 1), (8, 3)])
def test_nested_upstream_retry_ceiling(route, limit, attempts):
    _, install, sends, waits = route
    raw = json.dumps({"error": {"type": "upstream_error", "message": "PRIVATE-DIALOGUE"}})
    install(lambda req, n: reject_body(req, 400, {"code": 400, "metadata": {"raw": raw}}))
    with pytest.raises(ProviderError) as failure:
        http.json_http("https://example.invalid", {}, max_retries=limit)
    assert len(sends) == attempts and len(waits) == attempts - 1
    assert "upstream_type=upstream_error" in str(failure.value)
    assert "PRIVATE-DIALOGUE" not in str(failure.value)


@pytest.mark.parametrize("status", [400, 413])
def test_size(route, status):
    cfg, install, sends, _ = route
    install(lambda req, n: reject(status, "context_length_exceeded") if n == 1
            else chat(json.dumps({str(n-1): "Bonjour"})))
    usage = ProviderUsage()
    assert translate(cfg, cues(), usage) == {"1": "Bonjour", "2": "Bonjour"}
    assert len(sends) == 3 and usage.retry_count == usage.same_size_retry_count == 0
    install(lambda *_: reject(status, "context_length_exceeded"))
    with pytest.raises(ProviderError) as failure:
        translate(cfg, cues(1), usage)
    assert failure.value.category == "request-size" and len(sends) == 4


@pytest.mark.parametrize("status", [408, 425, 429, 503])
def test_free_retry_and_probe(route, status):
    cfg, install, sends, waits = route
    install(lambda req, n: reject(status) if n != 2 else [[["Bonjour"]]])
    usage = ProviderUsage()
    assert core.translate_free(cues(1), "auto", "fr", usage=usage) == {"1": "Bonjour"}
    assert usage.request_count == usage.retry_count == len(waits) == 1
    with pytest.raises(ProviderError):
        http.json_get("https://example.invalid")
    assert len(sends) == 3


def test_google_cooldown(route):
    cfg, install, sends, waits = route
    install(lambda req, n: reject(429, delay="500") if "google" in req.host
            else {"responseData": {"translatedText": "Bonjour"}})
    usage = ProviderUsage()
    assert core.translate_free(cues(3), "en", "fr", usage=usage) == dict.fromkeys("123", "Bonjour")
    assert len(sends) == usage.request_count == 4 and not waits


def test_free_repair_and_unresolved(route):
    cfg, install, sends, _ = route
    install(lambda req, n: [[["Bonjour ami" if n == 1 else "ami"]]])
    usage = ProviderUsage()
    unit = TranslationUnit("1", "Hello<ASS_BREAK_1>friend", "")
    core.translate_free([unit], "auto", "fr", usage=usage)
    assert usage.request_count == len(sends) == 2
    install(lambda *_: reject(429))
    with pytest.raises(ProviderError) as error:
        core.translate_free(cues(1), "auto", "fr", usage=usage)
    assert error.value.category == "rate-limit"
    assert usage.provider_request_counts == {"free:google": 3}


def test_deepl(route):
    cfg, install, sends, _ = route
    install(lambda req, n: reject(429) if n == 1 else {"translations": [{"text": "Merci"}]})
    usage = ProviderUsage()
    assert core.translate_deepl(cues(1), "en", "fr", cfg, usage=usage) == {"1": "Merci"}
    assert usage.retry_count == 1 and sends[0].data == sends[1].data
    install(lambda *_: reject(456))
    with pytest.raises(ProviderError) as error:
        core.translate_deepl(cues(1), "en", "fr", cfg, usage=usage)
    assert error.value.category == "quota" and len(sends) == 3


def test_cancel_during_wait(route, monkeypatch):
    cfg, install, sends, _ = route
    install(lambda *_: reject(429))
    def cancel(*args):
        raise control.JobStopped()
    monkeypatch.setattr(control, "retry_wait", cancel)
    usage = ProviderUsage()
    with pytest.raises(control.JobStopped):
        translate(cfg, cues(1), usage)
    assert len(sends) == usage.request_count == 1
    assert not usage.retry_delays and not usage.retry_count


def test_refusal_and_explicit_backup(route):
    cfg, install, sends, _ = route
    install(lambda req, n: chat(refusal="PRIVATE-DIALOGUE") if "openai" in req.host
            else {"translations": [{"text": "Salut"}]})
    usage = ProviderUsage()
    assert translate(cfg, cues(1), usage) == {"1": "Hello 1"}
    assert usage.unresolved_cue_ids == ["1"] and len(sends) == 1
    cfg["general"]["fallback_providers"] = ["deepl"]
    assert translate(cfg, cues(1), usage) == {"1": "Salut"}
    assert len(sends) == 3


def test_filter_partial(route):
    cfg, install, sends, _ = route
    install(lambda req, n: chat('{"1":"Salut"}', "content_filter") if n == 1 else chat(refusal="denied"))
    usage = ProviderUsage()
    assert translate(cfg, cues(), usage) == {"1": "Salut", "2": "Hello 2"}
    assert usage.unresolved_cue_ids == ["2"] and len(sends) == 2
    assert b"Hello 1" not in sends[-1].data


@pytest.mark.parametrize("parallel", [1, 2])
def test_blocked_title(route, parallel):
    cfg, install, sends, _ = route
    install(lambda *_: chat(reason="content_filter"))
    usage, saved = ProviderUsage(), []
    units = cues(32)
    batches = [units[i:i+8] for i in range(0, 32, 8)]
    with pytest.raises(ProviderError) as failure:
        translate(cfg, units, usage, batches=batches, parallel=parallel, checkpoint_callback=saved.append)
    assert failure.value.category == "blocked"
    assert len(sends) == usage.request_count == 8
    assert len(saved[-1]) == len(usage.unresolved_cue_ids) == 16


def test_gemini_thought_is_not_dialogue(route):
    cfg, install, sends, _ = route
    parts = [{"thought": True, "text": '{"1":"private"}'}]
    install(lambda *_: {"candidates": [{"content": {"parts": parts}}]})
    with pytest.raises(ProviderError, match="reasoning"):
        core.translate_gemini(cues(1), "en", "fr", cfg)
    parts.append({"text": '{"1":"Merci"}'})
    assert core.translate_gemini(cues(1), "en", "fr", cfg) == {"1": "Merci"}
    assert len(sends) == 2


def test_gemini_recovery(route):
    cfg, install, sends, _ = route
    def respond(req, n):
        if req.method == "GET":
            return {"models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]}]}
        if "/old:" in req.full_url:
            reject(404)
        return {"promptFeedback": {"blockReason": "SAFETY"}}
    install(respond)
    usage = ProviderUsage()
    assert core.translate_units(cues(1), "en", "fr", "gemini", cfg, usage=usage) == {"1": "Hello 1"}
    assert cfg["providers"]["gemini"]["model"] == "old"
    assert len(sends) == 3 and usage.request_count == 2


def test_glossary_retry_and_error(route):
    cfg, install, sends, _ = route
    install(lambda req, n: reject(429) if n == 1 else chat("[]"))
    usage = ProviderUsage()
    def run():
        return core.analyze_glossary_with_provider(cues(), "fr", "openai", cfg, json_http=core.json_http, usage=usage)
    assert run() == [] and usage.retry_count == 1
    install(lambda *_: reject(401))
    with pytest.raises(ProviderError):
        run()
    assert len(sends) == usage.as_dict()["network_attempt_count"] == 3


def test_usage_validation_and_legacy():
    usage = ProviderUsage()
    usage.record("openai", "test", 0, {"usage": {"prompt_tokens": True, "completion_tokens": -2,
                                                   "total_tokens": 3.5, "cost": float("nan")}})
    assert usage.prompt_tokens is usage.completion_tokens is usage.total_tokens is usage.cost is None
    old = asdict(usage)
    old.pop("missing_usage_requests", None)
    restored = ProviderUsage(**old)
    fresh = ProviderUsage()
    fresh.record("openai", "test", 0, {"usage": {"prompt_tokens": 10}})
    assert fresh.translation_delta(ProviderUsage().as_dict())["cached_input_tokens"] is None
    fresh.merge(restored)
    assert fresh.as_dict()["missing_usage_requests"] is None


def test_isolation_includes_retries(route):
    cfg, install, sends, _ = route
    install(lambda req, n: reject(429) if n in (2, 4) else chat(refusal="denied"))
    usage = ProviderUsage()
    assert translate(cfg, cues(12), usage) == {u.id: u.text for u in cues(12)}
    assert len(sends) == usage.as_dict()["network_attempt_count"] == 7
    assert usage.retry_count == 2 and len(usage.unresolved_cue_ids) == 12


def test_isolation_success(route):
    cfg, install, sends, _ = route
    install(lambda req, n: chat('{"1":"Salut"}') if n == 2 else chat(refusal="denied"))
    usage = ProviderUsage()
    assert translate(cfg, cues(), usage) == {"1": "Salut", "2": "Hello 2"}
    assert usage.unresolved_cue_ids == ["2"] and len(sends) == 3


@pytest.mark.parametrize("reply", [b"\xff", b"{", chat(reasoning="private"), chat(42)])
def test_invalid_wire_reply(route, reply):
    cfg, install, sends, _ = route
    install(lambda *_: reply)
    with pytest.raises(ProviderError) as failure:
        translate(cfg, cues(), ProviderUsage())
    assert len(sends) == 1 and failure.value.category == "malformed-response"
    assert "private" not in str(failure.value)
    if isinstance(reply, dict) and "reasoning" in reply["choices"][0]["message"]:
        assert "reasoning" in str(failure.value)


def test_connection_refused(route):
    cfg, install, sends, waits = route
    def fail(*args):
        raise urllib.error.URLError(ConnectionRefusedError("PRIVATE-DIALOGUE"))
    install(fail)
    with pytest.raises(ProviderError) as failure:
        translate(cfg, cues(), ProviderUsage())
    assert len(sends) == 1 and not waits and "PRIVATE-DIALOGUE" not in str(failure.value)


def test_stop_before_first_send(route):
    cfg, install, sends, _ = route
    usage = ProviderUsage()
    def cancel():
        raise control.JobStopped()
    with control.controlled(cancel), pytest.raises(control.JobStopped):
        core.translate_deepl(cues(1), "en", "fr", cfg, usage=usage)
    assert not sends and usage.request_count == 0


def test_structured_negotiation(route):
    cfg, install, sends, _ = route
    def send(req, n):
        if n == 1:
            error = {"code": "unsupported_parameter", "param": "temperature", "message": "PRIVATE"}
            body = {"error": {"metadata": {"raw": json.dumps({"error": error})}}}
            raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, BytesIO(json.dumps(body).encode()))
        return chat('{"1":"Merci"}')
    install(send)
    usage = ProviderUsage()
    assert translate(cfg, cues(1), usage) == {"1": "Merci"}
    assert "temperature" in json.loads(sends[0].data) and "temperature" not in json.loads(sends[1].data)
    assert usage.request_count == len(sends) == 2 and usage.retry_count == 0


def test_gemini_parallel_single_discovery(route):
    from threading import Barrier
    cfg, install, sends, _ = route
    barrier = Barrier(2)
    def respond(req, n):
        if req.method == "GET":
            return {"models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]}]}
        if "/old:" in req.full_url:
            barrier.wait(timeout=5)
            reject(404)
        text = json.loads(req.data)["contents"][0]["parts"][0]["text"]
        cue = json.loads(text.rsplit("Translate all subtitle text:\n", 1)[1])[0]
        return {"candidates": [{"content": {"parts": [{"text": json.dumps({cue["id"]: "Merci"})}]}}]}
    install(respond)
    usage = ProviderUsage()
    units = cues(4)
    result = core.translate_units(units, "en", "fr", "gemini", cfg, batches=[[u] for u in units],
                                  usage=usage, parallel=2, context_mode="none")
    assert result == dict.fromkeys("1234", "Merci")
    assert len(sends) == 7 and usage.request_count == 6
    assert cfg["providers"]["gemini"]["model"] == "old"
    assert len(cfg["_runtime"]["provider_model_fallbacks"]) == 1


def test_false_404_no_substitution(route, monkeypatch):
    cfg, install, sends, _ = route
    def fake(*a, **kw):
        raise ProviderError("provider-http", "provider HTTP 404 (cue)")
    monkeypatch.setattr(core, "json_http", fake)
    with pytest.raises(ProviderError):
        core.translate_gemini(cues(), "en", "fr", cfg)
    assert not sends


def test_google_direct_repair_retries(route):
    cfg, install, sends, _ = route
    cfg["providers"]["google_cloud"]["api_key"] = "synthetic"
    def respond(req, n):
        if n == 2:
            reject(429)
        return {"data": {"translations": [{"translatedText": "Bonjour"} for _ in json.loads(req.data)["q"]]}}
    install(respond)
    usage = ProviderUsage()
    unit = TranslationUnit("1", "Hello<TAG_1>friend", "")
    result = core.translate_google_cloud([unit], "en", "fr", cfg, usage=usage)
    assert result == {"1": "Bonjour<TAG_1>Bonjour"}
    assert usage.request_count == 2 and usage.retry_count == 1 and len(sends) == 3


def test_legacy_resume_coverage():
    old = {"provider": "openai", "request_count": 1, "cost": 0.001, "total_tokens": 3}
    usage = ProviderUsage()
    usage.merge(ProviderUsage(**old))
    usage.record("openai", "test", 0, {"usage": {"total_tokens": 5}})
    assert usage.total_tokens == 8 and usage.cost == 0.001
    assert usage.missing_usage_requests is None and usage.incomplete_metrics == ["cost"]
    assert ProviderUsage(**asdict(usage)).as_dict() == usage.as_dict()


def test_readiness_evidence(monkeypatch):
    monkeypatch.setattr(core, "check_requirements", lambda: {})
    cfg = core.default_config()
    cfg["providers"]["google_cloud"]["certification"] = "tested"
    result = {p["provider"]: p["certification"] for p in core._diagnostic_readiness(cfg)["providers"]}
    assert result["google_cloud"] == "not-tested"
    assert result["openrouter"] == "historical-tested"
    assert result["ollama"] == "historical-partial"


def test_blocked_file_no_successful_output(route, tmp_path):
    cfg, install, sends, _ = route
    source = tmp_path / "blocked.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello.\n", encoding="utf-8")
    install(lambda *_: chat(refusal="no"))
    for _ in range(2):
        with pytest.raises(ProviderError) as failure:
            core.translate_subtitle_file(source, "en", "fr", "openai", cfg, resume=True)
        assert failure.value.category == "blocked"
    assert len(sends) == 1
    assert list(tmp_path.glob("*.srt")) == [source]


def test_throttled_google_short_wait(route):
    cfg, install, sends, waits = route
    install(lambda req, n: reject(429) if "google" in req.host
            else {"responseData": {"translatedText": "Bonjour"}})
    usage = ProviderUsage()
    core.translate_free(cues(3), "en", "fr", usage=usage)
    assert len(sends) == 6 and len(waits) == usage.retry_count == 2
    assert usage.provider_request_counts == {"free:google": 1, "free:mymemory": 3}


def test_filtered_full_reply_excludes_metadata(route):
    from nyx_ai_translator.pipeline.context import ContextState
    cfg, install, sends, _ = route
    state = ContextState(rolling_summary=True)
    content = json.dumps({"translations": [{"id": "1", "text": "Bonjour"}], "scene_summary": "PRIVATE"})
    install(lambda *_: chat(content, "content_filter"))
    assert translate(cfg, cues(1), ProviderUsage(), context_state=state) == {"1": "Bonjour"}
    assert not state.scene_summaries and len(sends) == 1
