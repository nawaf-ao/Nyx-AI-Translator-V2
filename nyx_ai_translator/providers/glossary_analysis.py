"""Optional LLM-backed glossary proposal analysis."""

from __future__ import annotations

from typing import Any, Callable

from nyx_ai_translator.models import ProviderUsage, TranslationUnit
from nyx_ai_translator.pipeline.glossary import glossary_analysis_prompt
from nyx_ai_translator.providers.backends import _nested_text
from nyx_ai_translator.providers.http import counted
from nyx_ai_translator.providers.protocol import extract_json_candidate, tolerant_json_loads
from nyx_ai_translator.providers.routing import openrouter_options, resolve_provider


def _candidate_list(content: str) -> list[dict[str, Any]]:
    parsed = tolerant_json_loads(extract_json_candidate(content))
    if not isinstance(parsed, list):
        raise ValueError("AI glossary analysis did not return a JSON array")
    result = []
    for item in parsed:
        if not isinstance(item, dict) or not str(item.get("source_term") or "").strip():
            continue
        result.append({
            "source_term": str(item["source_term"]).strip(),
            "suggested_target": str(item.get("suggested_target") or "").strip(),
            "kind": str(item.get("kind") or "term"),
            "reason": str(item.get("reason") or ""),
            "status": "proposed",
        })
    return result


def analyze_glossary_with_provider(
    units: list[TranslationUnit], target_language: str, provider: str, cfg: dict[str, Any],
    *, json_http: Callable[..., Any], usage: ProviderUsage | None = None,
) -> list[dict[str, Any]]:
    provider = resolve_provider(provider, cfg, require_enabled=True)
    controller = (cfg.get("_runtime") or {}).get("adaptive_concurrency_controller")
    if provider not in {"openrouter", "openai", "custom_openai", "gemini", "ollama"}:
        raise RuntimeError("AI glossary analysis requires an LLM provider: OpenRouter, OpenAI, Gemini, Ollama, or custom OpenAI-compatible")
    pcfg = cfg["providers"][provider]
    prompt = glossary_analysis_prompt(units, target_language)

    def send(*args, **kwargs):
        return counted(usage, provider, pcfg.get("model"), json_http, *args,
                       on_retry=usage.record_retry if usage else None, **kwargs)

    if provider in {"openrouter", "openai", "custom_openai"}:
        payload: dict[str, Any] = {"model": pcfg["model"], "messages": [
            {"role": "system", "content": "You extract audiovisual terminology. Return JSON only."},
            {"role": "user", "content": prompt}], "temperature": 0}
        if provider == "openrouter" and (options := openrouter_options(pcfg)):
            payload["provider"] = options
        response = send(
            str(pcfg["base_url"]).rstrip("/") + "/chat/completions", payload,
            headers={"Authorization": f"Bearer {pcfg.get('api_key', '')}"}, timeout=120, concurrency_controller=controller,
        )
        content = _nested_text(response, ("choices", 0, "message", "content"), provider)
    elif provider == "gemini":
        response = send(
            f"https://generativelanguage.googleapis.com/v1beta/models/{pcfg['model']}:generateContent",
            {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json", "temperature": 0}},
            headers={"x-goog-api-key": pcfg.get("api_key", "")}, timeout=120, concurrency_controller=controller,
        )
        content = _nested_text(response, ("candidates", 0, "content", "parts", 0, "text"), provider)
    else:
        response = send(
            str(pcfg.get("base_url") or "http://localhost:11434").rstrip("/") + "/api/chat",
            {"model": pcfg["model"], "messages": [{"role": "user", "content": prompt}], "stream": False, "format": "json"}, timeout=180, concurrency_controller=controller,
        )
        content = _nested_text(response, ("message", "content"), provider)
    return _candidate_list(content)
