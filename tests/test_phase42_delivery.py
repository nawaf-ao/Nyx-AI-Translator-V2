"""Offline checks for lost responses to translation POSTs."""
import io
from http.client import BadStatusLine, HTTPConnection, HTTPException, IncompleteRead, InvalidURL, RemoteDisconnected
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest

from nyx_ai_translator import core
from nyx_ai_translator.models import ProviderError, ProviderUsage, TranslationUnit, failure_category
from nyx_ai_translator.providers import http

URL = "https://provider.invalid/translate"


class LostResponse(io.BytesIO):
    status = 200

    def __init__(self, error):
        super().__init__()
        self.error = error

    def read(self, *args):
        raise self.error


@pytest.mark.parametrize("fault", [
    TimeoutError("private"), URLError(TimeoutError("private")),
    IncompleteRead(b"private"), ConnectionResetError("private"),
])
def test_successful_post_read_failure_stops_without_replay(monkeypatch, fault):
    send = Mock(return_value=LostResponse(fault))
    monkeypatch.setattr(http, "open_provider_request", send)
    waits = []
    with pytest.raises(ProviderError, match="Check provider usage before retrying") as caught:
        http.json_http(URL, {}, sleeper=waits.append)
    error = caught.value
    assert error.category == "delivery-uncertain" and error.status == 200
    assert not error.retryable and "private" not in str(error)
    assert send.call_count == 1 and not waits


@pytest.mark.parametrize("fault", [
    TimeoutError("private"), RemoteDisconnected("private"), ConnectionError("private"),
    BadStatusLine("private"), HTTPException("private"), IncompleteRead(b"private"),
])
def test_post_sent_but_headers_lost(monkeypatch, fault):
    # Keep urllib's distinction between request() and getresponse() exceptions.
    send = Mock()
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    monkeypatch.setattr(HTTPConnection, "request", send)
    monkeypatch.setattr(HTTPConnection, "getresponse", Mock(side_effect=fault))
    waits = []
    with pytest.raises(ProviderError, match="Check provider usage before retrying") as caught:
        http.json_http("http://provider.invalid/translate", {}, sleeper=waits.append)
    error = caught.value
    assert failure_category(error) == "delivery-uncertain" and error.status is None
    assert not error.retryable and "private" not in str(error)
    assert send.call_count == 1 and not waits


@pytest.mark.parametrize("fault", [InvalidURL("invalid"), http.control.JobStopped()])
def test_opener_control_and_validation_errors_are_preserved(monkeypatch, fault):
    send = Mock(side_effect=fault)
    monkeypatch.setattr(http, "open_provider_request", send)
    with pytest.raises(type(fault)):
        http.json_http(URL, {})
    assert send.call_count == 1


@pytest.mark.parametrize("before_headers", [True, False])
@pytest.mark.parametrize("provider,backup", [
    ("openrouter", False), ("openrouter", True), ("deepl", True),
])
def test_lost_generation_never_reaches_backup_or_split(monkeypatch, provider, backup, before_headers):
    cfg = core.default_config()
    for name in (provider, "openai"):
        cfg["providers"][name].update(enabled=True, api_key="offline")
    cfg["general"]["fallback_providers"] = ["ai:openai"] if backup else []
    texts = [f"Train {i} has arrived." for i in range(1, 11)]
    units = [TranslationUnit(str(i), text, text) for i, text in enumerate(texts, 1)]
    replies = []
    if provider == "deepl":
        # Complete one native group, then lose the response to the remaining group.
        units[0].tags["__deepl_context__"] = "The station"
        replies.append(io.BytesIO(b'{"translations":[{"text":"Le train est arrive."}]}'))
    replies.append(RemoteDisconnected("private") if before_headers else LostResponse(TimeoutError("private")))
    send = Mock(side_effect=replies)
    monkeypatch.setattr(http, "open_provider_request", send)
    usage = ProviderUsage()
    with pytest.raises(ProviderError) as caught:
        core.translate_units(units, "en", "fr", provider, cfg, usage=usage, parallel=1,
                             context_mode="none", batches=[units])
    assert caught.value.category == "delivery-uncertain"
    assert send.call_count == usage.request_count == len(replies)
    assert usage.provider_request_counts == {provider: len(replies)}
    assert usage.retry_count == usage.validation_split_count == usage.same_size_retry_count == 0
    assert usage.missing_usage_requests == len(replies)


@pytest.mark.parametrize("method,first,category", [
    ("GET", LostResponse(TimeoutError()), "network"),
    ("POST", URLError(TimeoutError()), "network"),
    ("POST", HTTPError(URL, 429, "slow down", {"Retry-After": "0"}, io.BytesIO()), "rate-limit"),
])
def test_safe_transport_retries_remain(monkeypatch, method, first, category):
    send = Mock(side_effect=[first, io.BytesIO(b'{"ok":true}')])
    monkeypatch.setattr(http, "open_provider_request", send)
    monkeypatch.setattr(http.control, "retry_wait", lambda *_: None)
    retries = []

    def retried(error, delay):
        retries.append(error.category)

    if method == "GET":
        result = http.json_get(URL, max_retries=1, on_retry=retried)
    else:
        result = http.json_http(URL, {}, on_retry=retried)
    assert result == {"ok": True} and send.call_count == 2
    assert retries == [category]
