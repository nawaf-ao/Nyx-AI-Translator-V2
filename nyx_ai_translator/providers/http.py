"""Provider-neutral JSON-over-HTTP transport with classified retries."""

from __future__ import annotations

import http.client
import json
import math
import random
import re
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qsl, urlsplit
from email.utils import parsedate_to_datetime
from functools import lru_cache
from typing import Any, Callable

import certifi

from nyx_ai_translator.pipeline import control
from nyx_ai_translator.models import ProviderError
from nyx_ai_translator.security import is_sensitive_key, redact_text
from nyx_ai_translator.diagnostics import record_event, record_exception


def _retry_after_seconds(value: str | None) -> float | None:
    """Parse Retry-After delta seconds or an RFC HTTP date."""
    if value is None:
        return None
    candidate = value.strip()
    try:
        delay = float(candidate)
        return delay if math.isfinite(delay) and delay >= 0 else None
    except ValueError:
        try:
            return max(0.0, parsedate_to_datetime(candidate).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError, OSError):
            return None


def _error_object(raw: bytes | str) -> dict[str, Any]:
    if not raw or len(raw) > 8192:
        return {}
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    error = body.get("error", body) if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def _identifier_detail(error, nested, provider, request) -> str:
    """Expose bounded diagnostic identifiers only. Never render upstream prose."""
    secrets = []
    if request is not None:
        secrets = [value.split(" ", 1)[-1] for key, value in request.header_items() if is_sensitive_key(key)]
        secrets.extend(value for key, value in parse_qsl(urlsplit(request.full_url).query) if is_sensitive_key(key))
    fields = []
    for prefix, source in (("", error), ("upstream_", nested)):
        for key in ("code", "type", "param"):
            fields.append((prefix + key, source.get(key)))
    fields.append(("upstream_provider", provider))
    safe = []
    for name, value in fields:
        if type(value) is int:
            value = str(value)
        if (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:/-]{1,64}", value)
                and "://" not in value and redact_text(value, secrets) == value):
            safe.append(f"{name}={value}")
    return " (" + ", ".join(safe) + ")" if safe else ""


def _reason(error: dict[str, Any]) -> str | None:
    code = error.get("code")
    kind = error.get("type")
    param = error.get("param")
    message = error.get("message")
    if code == "invalid_model" and param == "model":
        return "invalid_model"
    if code in ("context_length_exceeded", "request_too_large", "input_too_long"):
        return "request-size"
    if code in ("content_filter", "content_policy_violation"):
        return "blocked"
    if isinstance(message, str) and re.match(
        r"^(?:this model's |the )?maximum context length (?:is [0-9,]+ tokens?\b|exceeded\b)", message, re.I
    ):
        return "request-size"
    if code in ("temporarily_unavailable", "server_error") or kind == "server_error":
        return "transient"
    if code in ("unsupported_parameter", "unsupported_value") or kind == "unsupported_parameter":
        if param in ("response_format", "temperature"):
            return str(param)
        if param == "max_tokens" and isinstance(message, str) and "max_completion_tokens" in message:
            return "max_completion_tokens"
    return None


def _http_failure(exc: urllib.error.HTTPError, *, get: bool, form: bool, request=None) -> ProviderError:
    status = exc.code
    retry = _retry_after_seconds(exc.headers.get("Retry-After") if exc.headers else None)
    if status in (401, 403):
        if form:
            return ProviderError("authentication", "DeepL authentication failed. Check the API key and Free or Pro endpoint.",
                                 status=status)
        return ProviderError("authentication", f"provider authentication failed ({status})", status=status)
    if status == 402 or (form and status == 456):
        return ProviderError("quota", "Provider quota or payment limit reached. Check the account before retrying.",
                             status=status)
    if status == 429:
        return ProviderError("rate-limit", "provider rate limit", True, retry, status=status)
    try:
        error = _error_object(exc.read(8193))
    except (OSError, http.client.HTTPException, ValueError, TypeError):
        error = {}
    metadata = error.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    raw = metadata.get("raw")
    nested = _error_object(raw) if isinstance(raw, str) else {}
    reason = (_reason(nested) or _reason(error)) if status == 400 else None
    if not get and (status == 413 or reason == "request-size"):
        return ProviderError("request-size", "Provider request too large. Reduce context or batch size.",
                             status=status, reason="single-text" if form else None)
    if reason == "blocked" and not form and not get:
        return ProviderError("blocked", "Provider blocked this request. Review the affected cues.", status=status)
    detail = _identifier_detail(error, nested, metadata.get("provider_name"), request)
    message = f"provider HTTP {status}{detail}"
    # A specific upstream rejection wins over OpenRouter's generic wrapper.
    if status == 400 and not get and not form and reason is None and (
        (error.get("message") == "Provider returned error" and not nested.get("type") and not nested.get("code"))
        or (error.get("code") == 400 and "upstream_error" in (nested.get("type"), nested.get("code"))
            and nested.get("code") in (None, "upstream_error") and nested.get("type") in (None, "upstream_error"))
    ):
        reason = "transient"
    if 500 <= status < 600 or (get and status in (408, 425)) or reason == "transient":
        return ProviderError("provider-unavailable", message, True, retry, status=status)
    if reason == "invalid_model":
        message += " Check the configured model. Provider message [REDACTED]."
    if status == 404 and any(isinstance(text, str) and text.startswith("No endpoints found matching your data policy")
                             for text in (error.get("message"), nested.get("message"))):
        message += " Check provider privacy settings and model availability."
    return ProviderError("provider-http", message, status=status, reason=reason)


@lru_cache(maxsize=1)
def provider_ssl_context() -> ssl.SSLContext:
    """Return a reusable verified TLS context for isolated Windows runtimes."""
    return ssl.create_default_context(cafile=certifi.where())


class _ProviderRedirect(urllib.request.HTTPRedirectHandler):
    """Never let urllib copy credentials or dialogue to a different origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        before, after = urlsplit(req.full_url), urlsplit(newurl)
        if (after.scheme != before.scheme or after.netloc.lower() != before.netloc.lower()
                or after.username is not None):
            raise ProviderError("redirect", "Provider redirect refused. Check the configured endpoint.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_provider_request(request: urllib.request.Request, *, timeout: int) -> Any:
    """Open a completed provider request, including DeepL form requests."""
    if request.type not in {"http", "https"}:
        raise ProviderError("configuration", "Provider endpoints require HTTP or HTTPS.")
    opener = urllib.request.build_opener(
        _ProviderRedirect(), urllib.request.HTTPSHandler(context=provider_ssl_context())
    )
    return opener.open(request, timeout=timeout)  # nosec B310


def json_get(url: str, headers: dict[str, str] | None = None, timeout: int = 30, *,
             max_retries: int = 0, on_retry: Callable[[ProviderError, float], None] | None = None,
             quick_fallback: bool = False) -> dict[str, Any] | list[Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/json", **(headers or {})}, method="GET")
    return _send(req, timeout, max_retries, time.sleep, on_retry, None, quick_fallback=quick_fallback)


def form_post(req: urllib.request.Request, *, on_retry=None, concurrency_controller=None):
    return _send(req, 90, 2, time.sleep, on_retry, concurrency_controller, form=True)


def json_http(
    url: str,
    payload: dict[str, Any] | list[Any],
    headers: dict[str, str] | None = None,
    timeout: int = 120,
    max_retries: int = 2,
    sleeper: Callable[[float], None] = time.sleep,
    on_retry: Callable[[ProviderError, float], None] | None = None,
    concurrency_controller: Any | None = None,
) -> dict[str, Any] | list[Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    return _send(req, timeout, max_retries, sleeper, on_retry, concurrency_controller)


def counted(usage, provider, model, send, *args, **kwargs):
    """Count a logical request once, including a rejected or malformed reply."""
    if budget := control.isolation.get():
        control.checkpoint()
        budget.claim()
    if usage is None:
        return send(*args, **kwargs)
    started = time.perf_counter()
    try:
        response = send(*args, **kwargs)
    except Exception as exc:
        if not getattr(exc, "before_send", False) and not (isinstance(exc, ProviderError) and exc.category == "configuration"):
            usage.record(provider, model, time.perf_counter() - started)
        raise
    raw = response if isinstance(response, dict) else {}
    if provider == "gemini":
        meta = raw.get("usageMetadata")
        meta = meta if isinstance(meta, dict) else {}
        values = {"prompt_tokens": meta.get("promptTokenCount"), "completion_tokens": meta.get("candidatesTokenCount"),
                  "total_tokens": meta.get("totalTokenCount"), "cached_tokens": meta.get("cachedContentTokenCount")}
    elif provider == "ollama":
        inputs, outputs = raw.get("prompt_eval_count"), raw.get("eval_count")
        values = {"prompt_tokens": inputs, "completion_tokens": outputs}
        if type(inputs) is int and type(outputs) is int and min(inputs, outputs) >= 0:
            values["total_tokens"] = inputs + outputs
    else:
        values = raw.get("usage")
    usage.record(provider, model, time.perf_counter() - started, {"usage": values})
    return response


def _send(req, timeout, max_retries, sleeper, on_retry, controller, *, form=False, quick_fallback=False):
    get = req.get_method() == "GET"
    event = "provider.http.get" if get else "provider.http.post"
    pending = None
    for attempt in range(max_retries + 1):
        started = time.perf_counter()
        fields = {"stage": "provider-request", "attempt": attempt + 1, "retry_count": attempt}
        acquired = False
        try:
            if controller is not None:
                controller.acquire()
                acquired = True
            control.checkpoint()
            budget = control.isolation.get()
            if attempt and budget is not None:
                budget.claim()
            if pending and on_retry:
                on_retry(*pending)
            record_event("provider-http", "provider.http.get.started" if get else "provider.http.post.started",
                         status="started", **fields)
            try:
                with open_provider_request(req, timeout=timeout) as resp:
                    fields["http_status"] = getattr(resp, "status", 200)
                    body = resp.read()
            except (OSError, http.client.HTTPException) as exc:
                status = fields.get("http_status")
                # urllib wraps connect/send errors in URLError, but getresponse()
                # can fail directly after the provider received the entire POST.
                if get or (status is not None and not 200 <= status < 300):
                    raise
                if status is None and isinstance(exc, (
                    urllib.error.URLError, ConnectionRefusedError, ssl.SSLCertVerificationError,
                    http.client.InvalidURL, http.client.CannotSendRequest, http.client.CannotSendHeader,
                )):
                    raise
                raise ProviderError(
                    "delivery-uncertain",
                    "SubNyx could not read the provider response. The request may have been billed. "
                    "Check provider usage before retrying.",
                    status=status,
                ) from None
            try:
                response = json.loads(body.decode("utf-8"))
            except (ValueError, RecursionError):
                raise ProviderError("malformed-response", "provider returned malformed JSON") from None
        except ProviderError as exc:
            if exc.category not in {"malformed-response", "delivery-uncertain"}:
                if acquired:
                    controller.record_failure()
                raise
            error = exc
        except urllib.error.HTTPError as exc:
            fields["http_status"] = exc.code
            try:
                error = _http_failure(exc, get=get, form=form, request=req)
            finally:
                exc.close()
        except (TimeoutError, urllib.error.URLError, http.client.IncompleteRead,
                http.client.RemoteDisconnected, ConnectionError, ssl.SSLError) as exc:
            cause = getattr(exc, "reason", exc)
            retryable = not form and not isinstance(cause, (ConnectionRefusedError, ssl.SSLCertVerificationError))
            error = ProviderError("network", "Provider connection failed. Check the endpoint and network.", retryable)
        except Exception as exc:
            if acquired:
                controller.record_failure()
            if isinstance(exc, control.JobStopped) and not attempt:
                exc.before_send = True
            raise
        else:
            if controller is not None:
                controller.record_success()
            record_event("provider-http", event + ".completed", status="completed",
                         duration_ms=int((time.perf_counter() - started) * 1000), **fields)
            return response

        delay = error.retry_after
        if delay is None:
            ceiling = min(2 ** attempt, 8)
            delay = random.uniform(ceiling / 2, ceiling)
        if delay > 600:
            error = ProviderError(error.category, "Provider requested more than 10 minutes of cooldown. "
                                  "Retry later. Resume reuses compatible saved progress. "
                                  "Unfinished requests may already have been billed.", status=error.status)
        if controller is not None:
            if error.category == "rate-limit" and error.retryable:
                controller.record_rate_limit(delay)
            else:
                controller.record_failure()
        if (attempt >= max_retries or (error.status == 400 and attempt >= 2) or not error.retryable
                or (quick_fallback and delay > 2)
                or (budget is not None and not budget.remaining)):
            record_exception("provider-http", event + ".failed", error,
                             duration_ms=int((time.perf_counter() - started) * 1000), **fields)
            raise error
        record_event("provider-http", "provider.http.get.retrying" if get else "provider.http.post.retrying",
                     stage="provider-request", status="retrying",
                     attempt=attempt + 1, retry_count=attempt + 1, error_category=error.category)
        if error.category == "rate-limit":
            control.rate_limit_notice(delay)
        control.retry_wait(delay, sleeper)
        pending = (error, delay)
    raise ProviderError("network", "provider request failed")
