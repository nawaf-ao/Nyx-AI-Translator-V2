"""Hosted, self-hosted, and offline provider implementations."""

from __future__ import annotations

import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Callable

from nyx_ai_translator.models import ProviderError, ProviderUsage, ProviderValidationError, TranslationUnit
from nyx_ai_translator.pipeline import control
from nyx_ai_translator.pipeline.context import ContextState, MetadataReply
from nyx_ai_translator.providers.discovery import discover_models
from nyx_ai_translator.providers.protocol import OutputLimitError, PartialTranslationError, require_text
from nyx_ai_translator.providers.dialect import apply_dialect, dialect_state, negotiate
from nyx_ai_translator.providers.free import (
    translate_batch_with_protected_markers,
    translate_with_protected_markers,
)
from nyx_ai_translator.providers import http as provider_http
from nyx_ai_translator.providers.http import counted
from nyx_ai_translator.providers.routing import openrouter_options, provider_language_decision


JsonHttp = Callable[..., Any]
JsonGet = Callable[..., Any]
PromptBuilder = Callable[..., list[dict[str, str]]]
MappingParser = Callable[..., dict[str, str]]
LanguageNormalizer = Callable[[str], str]


def _malformed(provider: str, detail: str) -> ProviderError:
    return ProviderError(
        "malformed-response",
        f"{provider} returned a malformed response ({detail})",
        retryable=False,
    )


def _nested_text(response: Any, path: tuple[Any, ...], provider: str) -> str:
    value = response
    try:
        for key in path:
            value = value[key]
    except (KeyError, IndexError, TypeError) as exc:
        raise _malformed(provider, "missing translation content") from exc
    try:
        text = require_text(value)
    except ProviderValidationError:
        raise _malformed(provider, "non-text translation content") from None
    if not text.strip():
        raise _malformed(provider, "empty translation content")
    return text


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _read_reply(response: Any, path: tuple[Any, ...], provider: str, units: list[TranslationUnit],
                parser: MappingParser, context_state: Any, *, limited: bool) -> dict[str, str]:
    if isinstance(context_state, ContextState):
        context_state.record_response()
    message = _object(_first_field(response, "choices", "message"))
    gemini = _object(_object(response).get("promptFeedback"))
    if message.get("refusal") or gemini.get("blockReason") not in (None, "", "BLOCK_REASON_UNSPECIFIED"):
        raise ProviderError("blocked", "Provider blocked this request. Review the affected cues.")
    filtered = (_first_field(response, "choices", "finish_reason") == "content_filter"
                or _first_field(response, "candidates", "finishReason") in
                ("SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "RECITATION", "SPII"))
    parts = _object(_first_field(response, "candidates", "content")).get("parts")
    thoughts_only = False
    if provider == "gemini" and isinstance(parts, list) and parts:
        index = next((i for i, part in enumerate(parts) if not _object(part).get("thought")), len(parts))
        thoughts_only = index == len(parts)
        path = (*path[:-2], index, "text")
    try:
        content = _nested_text(response, path, provider)
    except ProviderError:
        if filtered:
            raise ProviderError("blocked", "Provider blocked this request. Review the affected cues.") from None
        if not limited and (thoughts_only or message.get("reasoning_details")
                            or message.get("reasoning") or message.get("reasoning_content")
                            or _object(_object(response).get("message")).get("thinking")):
            raise ProviderError("malformed-response", "Model returned reasoning only. Reduce reasoning effort or increase the output limit.") from None
        if limited:
            raise ProviderError(
                "malformed-response",
                "The model reached its output limit before writing any text. "
                "Increase the output token limit or reduce reasoning effort where supported.",
                retryable=False,
            ) from None
        raise
    try:
        mapping = parser(content, expected_ids=[unit.id for unit in units], expected_units=units)
    except PartialTranslationError as exc:
        if filtered:
            raise PartialTranslationError("filtered reply", exc.valid_mapping, blocked=True) from None
        if limited:
            raise PartialTranslationError("reply reached the output limit", exc.valid_mapping) from exc
        raise
    except ProviderValidationError as exc:
        if filtered:
            raise ProviderError("blocked", "Provider blocked this request. Review the affected cues.") from None
        if limited:
            raise OutputLimitError("invalid reply at the provider output limit") from exc
        raise
    if not filtered and context_state and (context_state.rolling_summary or context_state.term_proposals):
        return MetadataReply(mapping, content)
    return mapping


def _first_field(response: Any, rows: str, field: str) -> Any:
    try:
        return response[rows][0][field]
    except (KeyError, IndexError, TypeError):
        return None


def openai_prompt_payload(units, source_language, target_language, provider, cfg, context_state,
                          target_profile, translation_prompt, dialect):
    """Build the first chat request without authentication, dispatch or negotiation."""
    pcfg = cfg["providers"][provider]
    model = pcfg.get("model", "")
    keyed = (provider == "openrouter" and model == "openai/gpt-6-luna" and bool(units)
             and pcfg.get("structured_replies", True) and not dialect.get("omit_schema")
             and not (cfg.get("general") or {}).get("request_token_limit")
             and not (context_state and (context_state.rolling_summary or context_state.term_proposals)))

    payload: dict[str, Any] = {
        "model": model,
        "messages": translation_prompt(
            units, source_language, target_language, context_state=context_state, target_profile=target_profile,
            **({"keyed_reply": True} if keyed else {}),
        ),
        "temperature": 0.2,
    }
    if keyed:
        fields = {str(unit.id): {"type": "string"} for unit in units}
        payload["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "subtitle_translations", "strict": True, "schema": {
                "type": "object", "properties": fields, "required": list(fields),
                "additionalProperties": False}}}
    return payload


def mark_cache_breakpoint(provider, model, messages):
    if provider == "openrouter" and str(model).startswith("anthropic/"):
        system = messages[0]
        system["content"] = [{"type": "text", "text": system["content"], "cache_control": {"type": "ephemeral"}}]


def translate_openai_compatible(
    units: list[TranslationUnit], source_language: str, target_language: str,
    provider: str, cfg: dict[str, Any], *, json_http: JsonHttp,
    translation_prompt: PromptBuilder, parse_json_mapping: MappingParser,
    context_state: Any | None = None, usage: ProviderUsage | None = None,
    target_profile: Any | None = None,
) -> dict[str, str]:
    pcfg = cfg["providers"][provider]
    api_key = pcfg.get("api_key", "")
    base_url = pcfg.get("base_url", "").rstrip("/")
    model = pcfg.get("model", "")
    if not api_key and provider != "custom_openai":
        raise RuntimeError(f"{provider} API key not configured")
    if not base_url or not model:
        raise RuntimeError(f"{provider} base_url/model not configured")
    dialect = dialect_state(cfg, base_url, model)
    payload = openai_prompt_payload(units, source_language, target_language, provider, cfg, context_state,
                                    target_profile, translation_prompt, dialect)
    keyed = "response_format" in payload
    if pcfg.get("max_output_tokens") is not None:
        limit = int(pcfg["max_output_tokens"])
        if limit < 1:
            raise ValueError("max_output_tokens must be positive")
        payload["max_tokens"] = limit
    apply_dialect(payload, dialect)
    if provider == "openrouter":
        routing = openrouter_options(pcfg)
        if routing:
            payload["provider"] = routing
        if pcfg.get("reasoning_effort") and pcfg.get("reasoning_effort") != "none":
            payload["reasoning"] = {"effort": pcfg["reasoning_effort"]}
    mark_cache_breakpoint(provider, model, payload["messages"])
    for negotiation_attempt in range(4):
        try:
            response = counted(
                usage, provider, model, json_http, f"{base_url}/chat/completions", payload,
                headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
                on_retry=usage.record_retry if usage else None,
                concurrency_controller=(cfg.get("_runtime") or {}).get("adaptive_concurrency_controller"),
            )
            break
        except ProviderError as exc:
            if negotiation_attempt == 3 or not negotiate(payload, exc, dialect):
                raise
            if keyed and dialect.get("omit_schema"):
                keyed = False
                payload["messages"] = translation_prompt(
                    units, source_language, target_language, context_state=context_state, target_profile=target_profile)
            cfg.setdefault("_runtime", {}).setdefault("provider_notices", []).append(
                "Adjusted an explicitly rejected model parameter; provider and model unchanged."
            )
    return _read_reply(response, ("choices", 0, "message", "content"), provider, units,
                       parse_json_mapping, context_state,
                       limited=_first_field(response, "choices", "finish_reason") == "length")


def translate_gemini(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], *, json_http: JsonHttp, translation_prompt: PromptBuilder,
    parse_json_mapping: MappingParser, context_state: Any | None = None,
    usage: ProviderUsage | None = None,
    target_profile: Any | None = None,
    json_get: JsonGet | None = None,
) -> dict[str, str]:
    pcfg = cfg["providers"]["gemini"]
    key = pcfg.get("api_key")
    model = str(pcfg.get("model") or "gemini-flash-lite-latest").removeprefix("models/")
    if not key:
        raise RuntimeError("Gemini API key not configured")
    prompt = "\n\n".join(
        message["content"]
        for message in translation_prompt(
            units, source_language, target_language,
            context_state=context_state, target_profile=target_profile,
        )
    )
    def request(selected_model: str) -> dict[str, Any]:
        return counted(
            usage, "gemini", selected_model, json_http,
            f"https://generativelanguage.googleapis.com/v1beta/models/{selected_model}:generateContent",
            {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.2}},
            headers={"x-goog-api-key": key}, on_retry=usage.record_retry if usage else None,
            concurrency_controller=(cfg.get("_runtime") or {}).get("adaptive_concurrency_controller"),
        )

    runtime = cfg.setdefault("_runtime", {})
    recovery = runtime.setdefault("gemini_recovery", {})
    selected = recovery.get(model, model) if pcfg.get("allow_model_fallback", True) is True else model
    try:
        response = request(selected)
    except ProviderError as exc:
        if (exc.category != "provider-http" or exc.status != 404 or selected != model or json_get is None
                or pcfg.get("allow_model_fallback", True) is not True):
            raise
        # The workers share a run-local decision. Never change the requested
        # model in saved settings, route authorization or checkpoint identity.
        with runtime.get("gemini_lock") or threading.Lock():
            if model not in recovery:
                available = discover_models("gemini", cfg, json_get=json_get)
                ids = [item.id for item in available if item.id != model
                       and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", item.id)]
                preferences = ["gemini-flash-lite-latest", "gemini-2.5-flash-lite",
                               "gemini-flash-latest", "gemini-2.5-flash"]
                alternate = next((candidate for candidate in preferences if candidate in ids), None)
                if alternate is None:
                    alternate = next((candidate for candidate in ids if "flash" in candidate
                                      and not any(part in candidate for part in ("image", "tts", "live"))), None)
                if alternate is None:
                    raise ProviderError("provider-http", "Gemini model unavailable. List models and select a compatible model.",
                                        status=404) from exc
                recovery[model] = alternate
                runtime.setdefault("provider_notices", []).append(
                    f"Gemini model {model!r} returned HTTP 404; automatically used available model {alternate!r}."
                )
                runtime.setdefault("provider_model_fallbacks", []).append({
                    "provider": "gemini", "requested_model": model, "used_model": alternate, "reason": "HTTP 404",
                })
            selected = recovery[model]
        response = request(selected)
        if usage is not None and usage.provider == "gemini":
            usage.model = selected
    return _read_reply(response, ("candidates", 0, "content", "parts", 0, "text"), "gemini",
                       units, parse_json_mapping, context_state,
                       limited=_first_field(response, "candidates", "finishReason") == "MAX_TOKENS")


def _deepl_fields(source, target, context, cfg):
    from nyx_ai_translator.pipeline.profiles import formality_level

    decision = provider_language_decision("deepl", source, target)
    fields = {"target_lang": decision.target_code}
    if decision.source_code:
        fields["source_lang"] = decision.source_code
    level = formality_level((cfg or {}).get("general") or {})
    if level != "default":
        fields["formality"] = "prefer_" + level
    if context:
        fields["context"] = context
    return fields


def _deepl_slices(texts, fields):
    # urlencode produces ASCII. Count the separator before every repeated text field.
    overhead = len(urllib.parse.urlencode(fields))
    start, size = 0, overhead
    for i, text in enumerate(texts):
        extra = 1 + len(urllib.parse.urlencode({"text": text}))
        if overhead + extra > 128 * 1024:
            raise ProviderError("request-size", "Provider request too large. Reduce context or batch size.",
                                reason="single-text")
        if i - start == 50 or size + extra > 128 * 1024:
            yield slice(start, i)
            start, size = i, overhead
        size += extra
    if start < len(texts):
        yield slice(start, len(texts))


def deepl_groups(units, source, target, cfg=None):
    """Return contiguous runs with one native context and one legal first-pass form."""
    from itertools import groupby
    for context, run in groupby(units, lambda u: u.tags.get("__deepl_context__", "")):
        group = list(run)
        fields = _deepl_fields(source, target, context, cfg)
        for indices in _deepl_slices([u.text for u in group], fields):
            yield group[indices], fields


def translate_deepl(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], *, normalize_language: LanguageNormalizer,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    pcfg = cfg["providers"]["deepl"]
    key = pcfg.get("api_key")
    if not key:
        raise RuntimeError("DeepL API key not configured")
    out: dict[str, str] = {}
    for group, fields in deepl_groups(units, source_language, target_language, cfg):
        active = [u for u in group if u.text.strip()]
        out.update((u.id, u.text) for u in group if not u.text.strip())
        if not active:
            continue

        originals = [u.text for u in active]

        def request_texts(texts):
            translated = []
            for indices in _deepl_slices(texts, fields):
                data = urllib.parse.urlencode({**fields, "text": texts[indices]}, doseq=True).encode()
                request = urllib.request.Request(
                    pcfg["endpoint"], data=data, method="POST",
                    headers={"Authorization": f"DeepL-Auth-Key {key}",
                             "Content-Type": "application/x-www-form-urlencoded"})
                try:
                    payload = counted(usage, "deepl", "deepl", provider_http.form_post, request,
                                      on_retry=usage.record_retry if usage else None,
                                      concurrency_controller=(cfg.get("_runtime") or {}).get("adaptive_concurrency_controller"))
                except ProviderError as exc:
                    if exc.category == "request-size" and texts is originals and len(active) > 1:
                        exc.reason = None  # Only the initial group can safely be subdivided.
                    raise
                rows = _object(payload).get("translations")
                if not isinstance(rows, list) or len(rows) != indices.stop - indices.start:
                    raise _malformed("deepl", "wrong translation count")
                translated.extend(_nested_text(row, ("text",), "deepl") for row in rows)
            return translated

        try:
            values = translate_batch_with_protected_markers(request_texts, originals, locate_breaks=True)
        except ProviderError as exc:
            if out and cfg.get("general", {}).get("fallback_providers"):
                raise PartialTranslationError("DeepL stopped after completed groups", out) from exc
            raise
        out.update((u.id, text) for u, text in zip(active, values, strict=True))
    return {u.id: out[u.id] for u in units}


def ollama_schema(units, context_state):
    # Match the prompt's id/text array and retain its optional metadata envelope.
    # JSON mode alone permits unrelated response shapes on small local models.
    item = {"type": "object", "properties": {
        "id": {"type": "string", "enum": [u.id for u in units]},
        "text": {"type": "string"},
    }, "required": ["id", "text"], "additionalProperties": False}
    array_schema = {"type": "array", "items": item, "minItems": len(units), "maxItems": len(units)}
    schema = array_schema
    if context_state and (context_state.rolling_summary or context_state.term_proposals):
        properties = {"translations": array_schema}
        if context_state.rolling_summary:
            properties["scene_summary"] = {"type": "string"}
        if context_state.term_proposals:
            properties["proposed_terms"] = {"type": "array", "maxItems": 8, "items": {
                "type": "object", "properties": {"source_term": {"type": "string"},
                "suggested_target": {"type": "string"}}, "required": ["source_term", "suggested_target"]}}
        schema = {"type": "object", "properties": properties, "required": ["translations"], "additionalProperties": False}
    return schema


def translate_ollama(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], *, json_http: JsonHttp, translation_prompt: PromptBuilder,
    parse_json_mapping: MappingParser, context_state: Any | None = None,
    usage: ProviderUsage | None = None,
    target_profile: Any | None = None,
) -> dict[str, str]:
    pcfg = cfg["providers"]["ollama"]
    base = pcfg.get("base_url", "http://localhost:11434").rstrip("/")
    model = pcfg.get("model", "llama3.1")
    schema = ollama_schema(units, context_state)
    messages = translation_prompt(
        units, source_language, target_language,
        context_state=context_state, target_profile=target_profile,
    )
    response = counted(
        usage, "ollama", model, json_http,
        f"{base}/api/chat", {"model": model, "messages": messages, "stream": False, "format": schema}, timeout=180,
        on_retry=usage.record_retry if usage else None,
        concurrency_controller=(cfg.get("_runtime") or {}).get("adaptive_concurrency_controller"),
    )
    response = _object(response)
    return _read_reply(response, ("message", "content"), "ollama", units, parse_json_mapping,
                       context_state, limited=response.get("done_reason") == "length")


def translate_google_cloud(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], *, json_http: JsonHttp, normalize_language: LanguageNormalizer,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    key = cfg["providers"]["google_cloud"].get("api_key")
    if not key:
        raise RuntimeError("Google Cloud Translation API key not configured")
    decision = provider_language_decision("google_cloud", source_language, target_language)
    def translate_texts(texts: list[str]) -> list[str]:
        payload: dict[str, Any] = {
            "q": texts, "target": decision.target_code, "format": "text",
        }
        if decision.source_code:
            payload["source"] = decision.source_code
        response = counted(
            usage, "google_cloud", None, json_http, "https://translation.googleapis.com/language/translate/v2",
            payload, headers={"x-goog-api-key": key}, on_retry=usage.record_retry if usage else None,
        )
        rows = _object(_object(response).get("data")).get("translations")
        if not isinstance(rows, list):
            raise _malformed("google_cloud", "missing translation rows")
        return [_nested_text(row, ("translatedText",), "google_cloud") for row in rows]

    translated = translate_batch_with_protected_markers(
        translate_texts, [unit.text for unit in units],
    )
    return {unit.id: translated[index] for index, unit in enumerate(units)}


def translate_azure(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], *, json_http: JsonHttp, normalize_language: LanguageNormalizer,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    pcfg = cfg["providers"]["azure"]
    key, endpoint, region = pcfg.get("api_key"), pcfg.get("endpoint"), pcfg.get("region")
    if not key or not endpoint or not region:
        raise RuntimeError("Azure key/endpoint/region not configured")
    decision = provider_language_decision("azure", source_language, target_language)
    params = f"api-version=3.0&to={urllib.parse.quote(decision.target_code)}"
    if decision.source_code:
        params += f"&from={urllib.parse.quote(decision.source_code)}"
    def translate_texts(texts: list[str]) -> list[str]:
        response = counted(
            usage, "azure", None, json_http, endpoint.rstrip("/") + "/translate?" + params,
            [{"text": text} for text in texts],
            headers={"Ocp-Apim-Subscription-Key": key, "Ocp-Apim-Subscription-Region": region},
            on_retry=usage.record_retry if usage else None,
        )
        if not isinstance(response, list):
            raise _malformed("azure", "missing translation rows")
        return [_nested_text(row, ("translations", 0, "text"), "azure") for row in response]

    translated = translate_batch_with_protected_markers(
        translate_texts, [unit.text for unit in units],
    )
    return {unit.id: translated[index] for index, unit in enumerate(units)}


def translate_libretranslate(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], *, json_http: JsonHttp, normalize_language: LanguageNormalizer,
    progress: Callable[[str], None] | None = None,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    pcfg = cfg["providers"]["libretranslate"]
    base_url = str(pcfg.get("base_url") or "").rstrip("/")
    if not base_url:
        raise RuntimeError("LibreTranslate base URL not configured")
    api_key = str(pcfg.get("api_key") or "")
    decision = provider_language_decision("libretranslate", source_language, target_language)
    source, target = decision.source_code or "auto", decision.target_code
    out: dict[str, str] = {}
    total = len(units)
    for index, unit in enumerate(units, 1):
        if not unit.text.strip():
            out[unit.id] = unit.text
            continue
        payload: dict[str, Any] = {"q": unit.text, "source": source, "target": target, "format": "text"}
        if api_key:
            payload["api_key"] = api_key
        def translate_text(text: str) -> str:
            request_payload = dict(payload)
            request_payload["q"] = text
            response = counted(
                usage, "libretranslate", None, json_http, f"{base_url}/translate", request_payload,
                on_retry=usage.record_retry if usage else None,
            )
            translated = _object(response).get("translatedText")
            if not isinstance(translated, str) or not translated.strip():
                raise _malformed("libretranslate", "missing translation text")
            return translated

        out[unit.id] = translate_with_protected_markers(translate_text, unit.text)
        if progress:
            progress(f"LibreTranslate: translated line {index}/{total}")
    return out


def translate_argos(
    units: list[TranslationUnit], source_language: str, target_language: str,
    *, normalize_language: LanguageNormalizer,
    progress: Callable[[str], None] | None = None,
    usage: ProviderUsage | None = None,
    cfg: dict[str, Any] | None = None,
    json_http: JsonHttp | None = None,
) -> dict[str, str]:
    decision = provider_language_decision("argos", source_language, target_language)
    source, target = decision.source_code, decision.target_code
    pcfg = ((cfg or {}).get("providers") or {}).get("argos") or {}
    base_url = str(pcfg.get("base_url") or "").rstrip("/")
    if base_url:
        if json_http is None:
            raise RuntimeError("Argos HTTP mode requires an HTTP client")
        service_out: dict[str, str] = {}
        total = len(units)
        for index, unit in enumerate(units, 1):
            if not unit.text.strip():
                service_out[unit.id] = unit.text
                continue
            def translate_text(text: str) -> str:
                response = counted(
                    usage, "argos", f"{source}->{target}", json_http, f"{base_url}/translate",
                    {"q": text, "source": source, "target": target}, timeout=180,
                    on_retry=usage.record_retry if usage else None,
                )
                translated = _object(response).get("translatedText")
                if not isinstance(translated, str) or not translated.strip():
                    raise _malformed("argos", "missing translation text")
                return translated

            service_out[unit.id] = translate_with_protected_markers(translate_text, unit.text)
            if progress:
                progress(f"Argos: translated line {index}/{total}")
        return service_out
    try:
        import argostranslate.translate as argos_translate  # type: ignore
    except Exception as exc:
        raise RuntimeError("Argos provider requires argostranslate. Install with: python -m pip install argostranslate") from exc
    languages = argos_translate.get_installed_languages()
    source_obj = next((language for language in languages if language.code == source), None)
    target_obj = next((language for language in languages if language.code == target), None)
    if not source_obj or not target_obj:
        raise RuntimeError(f"Argos language package not installed for {source} -> {target}")
    try:
        translation = source_obj.get_translation(target_obj)
    except Exception as exc:
        raise RuntimeError(f"Argos language package not installed for {source} -> {target}") from exc
    out: dict[str, str] = {}
    total = len(units)
    for index, unit in enumerate(units, 1):
        if not unit.text.strip():
            out[unit.id] = unit.text
        else:
            def translate_text(text: str) -> str:
                started = time.perf_counter()
                control.checkpoint()
                try:
                    translated = translation.translate(text)
                except Exception:
                    if usage:
                        usage.record("argos", f"{source}->{target}", time.perf_counter() - started, no_fee=True)
                    raise
                if usage:
                    usage.record("argos", f"{source}->{target}", time.perf_counter() - started, no_fee=True)
                return translated

            out[unit.id] = translate_with_protected_markers(translate_text, unit.text)
        if progress:
            progress(f"Argos: translated line {index}/{total}")
    return out
