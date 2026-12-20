import threading
import time

import pytest

from nyx_ai_translator.agent.exchange import AgentExchangePending
from nyx_ai_translator.models import ProviderError, TranslationUnit
from nyx_ai_translator.pipeline import scheduler
from nyx_ai_translator.pipeline.control import JobControl, JobStopped
from nyx_ai_translator.providers.fallback import route_with_fallback


def timed(unit_id, text, start, end):
    return TranslationUnit(unit_id, text, text, tags={"__start__": start, "__end__": end})


def test_scene_aware_batching_breaks_on_large_gap_and_respects_tokens():
    units = [
        timed("1", "Hello.", "00:00:01,000", "00:00:02,000"),
        timed("2", "There", "00:00:02,100", "00:00:03,000"),
        timed("3", "New scene", "00:00:10,000", "00:00:11,000"),
    ]
    chunks = scheduler.chunk_units(units, max_chars=1000, scene_aware=True, max_tokens=900, hard_gap_seconds=2)
    assert [[u.id for u in chunk] for chunk in chunks] == [["1", "2"], ["3"]]


def test_targeted_retry_only_resends_missing_id_and_stitches_in_order():
    units = [TranslationUnit(str(i), f"text{i}", f"text{i}") for i in range(1, 4)]
    calls = []
    def backend(chunk, *_args, **_kwargs):
        calls.append([u.id for u in chunk])
        if len(chunk) == 3:
            return {"1": "one", "3": "three"}
        return {"2": "two"}
    result = scheduler._translate_chunk_adaptive(units, "en", "ar", "x", {}, translate_chunk_func=backend)
    assert result == {"1": "one", "2": "two", "3": "three"}
    assert calls == [["1", "2", "3"], ["2"]]


def test_fallback_is_opt_in_and_records_provenance():
    events = []
    result = route_with_fallback("primary", ["free"], {"primary": lambda: (_ for _ in ()).throw(RuntimeError("down")), "free": lambda: {"1": "ok"}}, provenance=events)
    assert result == {"1": "ok"}
    assert [event["status"] for event in events] == ["failed", "success"]
    assert events[1]["role"] == "fallback"


def test_fallback_does_not_swallow_agent_wait_boundary():
    called = []
    with pytest.raises(AgentExchangePending):
        route_with_fallback(
            "agent_assisted", ["free"],
            {
                "agent_assisted": lambda: (_ for _ in ()).throw(AgentExchangePending("wait")),
                "free": lambda: called.append("free") or {"1": "wrong"},
            },
        )
    assert called == []


def test_job_control_pause_resume_and_stop():
    control = JobControl()
    control.pause()
    passed = []
    thread = threading.Thread(target=lambda: (control.checkpoint(), passed.append(True)))
    thread.start()
    time.sleep(0.03)
    assert not passed
    control.resume()
    thread.join(1)
    assert passed == [True]
    control.stop()
    with pytest.raises(JobStopped):
        control.checkpoint()


def test_permanent_provider_error_is_not_retried_by_splitting_cues():
    calls = []

    def fail(units, *_args, **_kwargs):
        calls.append([unit.id for unit in units])
        raise ProviderError("provider-http", "provider HTTP 404")

    units = [TranslationUnit(str(index), f"cue {index}", "") for index in range(1, 5)]
    with pytest.raises(ProviderError, match="404"):
        scheduler._translate_chunk_adaptive(
            units, "en", "ar", "gemini", {}, translate_chunk_func=fail,
        )
    assert calls == [["1", "2", "3", "4"]]


def test_unclassified_runtime_error_is_not_multiplied_by_validation_splitting():
    calls = []
    units = [TranslationUnit(str(index), f"cue {index}", "") for index in range(4)]

    def fail(chunk, *_args, **_kwargs):
        calls.append([unit.id for unit in chunk])
        raise RuntimeError("unexpected provider failure")

    with pytest.raises(RuntimeError, match="unexpected provider failure"):
        scheduler._translate_chunk_adaptive(
            units, "en", "ar", "openrouter", {}, translate_chunk_func=fail,
        )
    assert len(calls) == 1


@pytest.mark.parametrize("provider, malformed", [
    ("azure", [{"translations": []}]), ("azure", [{"translations": [{"text": 3}]}]),
    ("google_cloud", {"data": {"translations": [{"translatedText": None}]}}),
    ("google_cloud", {}), ("google_cloud", {"data": {"translations": []}}),
])
def test_g0_native_envelope(provider, malformed):
    from nyx_ai_translator.providers import backends

    cfg = {"providers": {provider: {"api_key": "dummy", "endpoint": "https://example.invalid", "region": "test"}}}
    with pytest.raises(ProviderError) as failure:
        getattr(backends, "translate_" + provider)(
            [TranslationUnit("7", "Hello", "")], "en", "fr", cfg,
            json_http=lambda *a, **kw: malformed, normalize_language=str)
    assert failure.value.category == "malformed-response"


@pytest.mark.parametrize("reply, expected", [
    ('{"1":"Bonjour","2":"Merci"}', [["1", "2"]]),
    ('```json\n{"1":"Bonjour","2":"Merci"}\n```\nextra comm', [["1", "2"]]),
    ('{"1":"Bonjour"}', [["1", "2"], ["2"]]),
    ('{"1":"Bon', [["1", "2"], ["1"], ["2"]]),
])
def test_g0_output_limit(reply, expected):
    from nyx_ai_translator.providers import backends, protocol

    calls, notes = [], []
    cfg = {"providers": {"custom_openai": {"model": "test", "base_url": "https://example.invalid"}}}

    def send(chunk, *_args, **_kwargs):
        calls.append([u.id for u in chunk])
        text = reply if len(calls) == 1 else '{"%s":"Merci"}' % chunk[0].id
        response = {"choices": [{"finish_reason": "length", "message": {"content": text}}]}
        return backends.translate_openai_compatible(
            chunk, "en", "fr", "custom_openai", cfg, json_http=lambda *a, **kw: response,
            translation_prompt=lambda *a, **kw: [], parse_json_mapping=protocol.parse_json_mapping)

    units = [TranslationUnit(i, "Test", "") for i in "12"]
    scheduler._translate_chunk_adaptive(units, "en", "fr", "custom_openai", cfg,
                                        translate_chunk_func=send, progress=notes.append)
    assert calls == expected
    if len(expected) > 1:
        assert any("limit" in note.lower() for note in notes)
    if len(expected) == 3:
        calls.clear()
        with pytest.raises(ValueError, match="limit"):
            scheduler._translate_chunk_adaptive(units[:1], "en", "fr", "custom_openai", cfg,
                                                translate_chunk_func=send)
        assert calls == [["1"]]


@pytest.mark.parametrize("header, delay", [("inf", 1), ("nan", 1), ("-3", 1), ("180", 180), ("600", 600),
                                            ("601", None), ("Wed, 21 Oct 2099 07:28:00 GMT", None)])
def test_g0_rate_limits(monkeypatch, header, delay):
    import urllib.error
    from nyx_ai_translator.providers import http

    monkeypatch.setattr(http.random, "uniform", lambda low, high: high)
    waits = []
    clock = [0.]
    controller = scheduler.AdaptiveConcurrencyController(2, clock=lambda: clock[0])

    def reject(*args, **kwargs):
        raise urllib.error.HTTPError("https://example.invalid", 429, "rate", {"Retry-After": header}, None)

    def sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(http, "open_provider_request", reject)
    with pytest.raises(ProviderError) as failure:
        http.json_http("https://example.invalid", {}, sleeper=sleep, concurrency_controller=controller, max_retries=1)
    assert failure.value.category == "rate-limit" and controller.active_requests == 0
    if delay is None:
        assert not waits and controller.cooldown_until == 0 and not failure.value.retryable
    else:
        # Invalid hints use 1s then 2s exponential backoff, including the final shared deadline.
        assert sum(waits) == delay and controller.cooldown_until == (3 if delay == 1 else 2 * delay)


@pytest.mark.parametrize("shared", [True, False])
def test_g0_stop_during_cooldown(monkeypatch, shared):
    import urllib.error
    from nyx_ai_translator.pipeline import control
    from nyx_ai_translator.providers import http

    waits = []
    job = JobControl()

    def wait(timeout):
        waits.append(timeout)
        job.stop()
        if len(waits) > 1:
            pytest.fail("wait continued after stop")

    def reject(*args, **kwargs):
        raise urllib.error.HTTPError("https://example.invalid", 429, "rate", {"Retry-After": "180"}, None)

    monkeypatch.setattr(http, "open_provider_request", reject)
    with control.controlled(job.checkpoint), pytest.raises(JobStopped):
        if shared:
            controller = scheduler.AdaptiveConcurrencyController(2)
            controller.record_rate_limit(180)
            monkeypatch.setattr(controller._condition, "wait", wait)
            controller.acquire()
        else:
            http.json_http("https://example.invalid", {}, sleeper=wait)
    assert len(waits) == 1 and waits[0] <= 1


def test_g0_cooldown_visible_and_stoppable(monkeypatch):
    import urllib.error
    from nyx_ai_translator import core
    from nyx_ai_translator.providers import http

    cfg, notes, job = core.default_config(), [], JobControl()
    cfg.setdefault("_runtime", {})["job_control"] = job
    cfg["providers"]["openrouter"]["api_key"] = "synthetic"
    calls = []

    def reject(*args, **kwargs):
        calls.append(1)
        raise urllib.error.HTTPError("https://example.invalid", 429, "rate", {"Retry-After": "180"}, None)

    def sleep(seconds):
        job.stop()
        if seconds > 1 or len(calls) > 1:
            pytest.fail("uninterruptible rate-limit wait")

    monkeypatch.setattr(http, "open_provider_request", reject)
    monkeypatch.setattr(core, "json_http", lambda *a, **kw: http.json_http(*a, **kw, sleeper=sleep))
    with pytest.raises(JobStopped):
        core.translate_units([TranslationUnit("1", "Hello", "")], "en", "fr", "openrouter", cfg,
                             progress=notes.append)
    assert calls == [1] and any("180" in note for note in notes)


def _reply_backend(provider, chunk, request, usage):
    from nyx_ai_translator.providers import backends, protocol

    cfg = {"providers": {provider: {"api_key": "dummy", "model": "test", "base_url": "https://example.invalid"}}}
    func = {"custom_openai": backends.translate_openai_compatible, "gemini": backends.translate_gemini,
            "ollama": backends.translate_ollama}[provider]
    return func(chunk, "en", "fr", *([provider] if provider == "custom_openai" else []), cfg,
                json_http=request, translation_prompt=lambda *a, **kw: [],
                parse_json_mapping=protocol.parse_json_mapping, usage=usage)


@pytest.mark.parametrize("provider,response", [
    ("custom_openai", {"choices": [{"finish_reason": "length", "message": {"content": None}}]}),
    ("custom_openai", {"choices": [{"finish_reason": "length", "message": {"content": ""}}]}),
    ("gemini", {"candidates": [{"finishReason": "MAX_TOKENS", "content": {}}]}),
    ("ollama", {"done_reason": "length", "message": {"content": "  \n"}}),
])
def test_g0_empty_at_limit_stops_before_split(provider, response):
    from nyx_ai_translator.models import ProviderUsage

    units = [TranslationUnit(i, "Test", "") for i in "1234"]
    calls, usage = [], ProviderUsage()

    def send(chunk, *_args, **_kwargs):
        def request(*args, **kwargs):
            calls.append([u.id for u in chunk])
            return response

        return _reply_backend(provider, chunk, request, usage)

    with pytest.raises(ProviderError) as failure:
        scheduler._translate_chunk_adaptive(units, "en", "fr", provider, {}, usage=usage, translate_chunk_func=send)
    assert calls == [list("1234")]
    assert usage.request_count == 1 and usage.validation_split_count == 0
    error = failure.value
    assert not error.retryable and error.category == "malformed-response"
    assert "output limit" in str(error) and "reasoning" in str(error)
    assert "before writing any text" in str(error) and "malformed" not in str(error)


@pytest.mark.parametrize("provider", ["custom_openai", "gemini", "ollama"])
def test_g0_malformed_envelope_with_usage(provider):
    from nyx_ai_translator.models import ProviderUsage

    usage = ProviderUsage()
    with pytest.raises(ProviderError) as failure:
        _reply_backend(provider, [TranslationUnit("1", "Test", "")], lambda *a, **kw: ["private-body"], usage)
    assert failure.value.category == "malformed-response" and usage.request_count == 1
    assert "private-body" not in str(failure.value)
