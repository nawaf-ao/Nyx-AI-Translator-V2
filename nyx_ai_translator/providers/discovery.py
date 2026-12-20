"""Provider readiness checks and best-effort model discovery."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Callable
from nyx_ai_translator.security import collect_secret_values, redact_text
import urllib.parse

from .capabilities import provider_capabilities
from .routing import normalize_provider_alias


@dataclass(frozen=True)
class ProviderModel:
    id: str
    name: str
    provider: str
    free: bool | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _items(response: Any) -> list[dict[str, Any]]:
    if not isinstance(response, dict):
        return []
    values = response.get("data") or response.get("models") or response.get("items") or []
    return [item for item in values if isinstance(item, dict)]


def _free(pricing: dict[str, Any]) -> bool | None:
    """Require both token rates and no other advertised charges."""
    complete = "prompt" in pricing and "completion" in pricing
    for raw in pricing.values():
        try:
            value = Decimal(str(raw))
        except InvalidOperation:
            complete = False
            continue
        if not value.is_finite() or value < 0:
            complete = False
        elif value > 0:
            return False
    return True if complete else None


def discover_models(
    provider: str, cfg: dict[str, Any], *, json_get: Callable[..., Any],
    sort: str | None = None,
) -> list[ProviderModel]:
    canonical = normalize_provider_alias(provider)
    cap = provider_capabilities(canonical)
    pcfg = (cfg.get("providers") or {}).get(canonical, {})
    if not cap.supports_model_discovery:
        return []
    headers: dict[str, str] = {}
    if canonical in {"openrouter", "openai", "custom_openai"}:
        base = str(pcfg.get("base_url") or "").rstrip("/")
        if not base:
            raise RuntimeError(f"{canonical} base URL is not configured")
        if pcfg.get("api_key"):
            headers["Authorization"] = f"Bearer {pcfg['api_key']}"
        url = f"{base}/models"
        if canonical == "openrouter":
            query = urllib.parse.urlencode({
                "output_modalities": "text",
                "sort": sort or "most-popular",
            })
            url = f"{url}?{query}"
        rows = _items(json_get(url, headers=headers, timeout=30))
        result = []
        for row in rows:
            model_id = str(row.get("id") or row.get("name") or "").strip()
            if model_id:
                pricing = row["pricing"] if isinstance(row.get("pricing"), dict) else {}
                is_free = _free(pricing)
                result.append(ProviderModel(model_id, str(row.get("name") or model_id), canonical, is_free))
        return result
    if canonical == "gemini":
        api_key = str(pcfg.get("api_key") or "")
        headers = {"x-goog-api-key": api_key} if api_key else {}
        params = {"pageSize": "1000"}
        seen: set[str] = set()
        models: dict[str, ProviderModel] = {}
        for _ in range(10):
            url = "https://generativelanguage.googleapis.com/v1beta/models?" + urllib.parse.urlencode(params)
            page = json_get(url, headers=headers, timeout=30)
            if not isinstance(page, dict) or not isinstance(page.get("models", []), list):
                break
            for row in _items(page):
                methods = row.get("supportedGenerationMethods")
                if not isinstance(methods, list) or "generateContent" not in methods:
                    continue
                model_id = str(row.get("name") or "").removeprefix("models/")
                if model_id:
                    models.setdefault(model_id, ProviderModel(model_id, str(row.get("displayName") or model_id), canonical))
            token = page.get("nextPageToken")
            if token in (None, ""):
                return list(models.values())
            if not isinstance(token, str) or len(token) > 4096 or token in seen:
                break
            seen.add(token)
            params["pageToken"] = token
        raise RuntimeError("Gemini model discovery incomplete. Check the selected model and try again.")
    if canonical == "ollama":
        base = str(pcfg.get("base_url") or "http://localhost:11434").rstrip("/")
        rows = _items(json_get(f"{base}/api/tags", timeout=15))
        return [ProviderModel(str(row["name"]), str(row["name"]), canonical) for row in rows if row.get("name")]
    return []


def provider_health(provider: str, cfg: dict[str, Any], *, json_get: Callable[..., Any] | None = None) -> dict[str, Any]:
    canonical = normalize_provider_alias(provider)
    cap = provider_capabilities(canonical)
    pcfg = (cfg.get("providers") or {}).get(canonical, {})
    defaults_enabled = canonical in {
        "agent_assisted",
        "free",
        "google_free",
        "mymemory",
        "argos",
    }
    problems: list[str] = []
    if not pcfg.get("enabled", defaults_enabled):
        problems.append("provider is disabled")
    if cap.authentication == "api-key" and not pcfg.get("api_key"):
        problems.append("API key is missing")
    if canonical in {"openrouter", "openai", "custom_openai", "ollama", "libretranslate"} and not pcfg.get("base_url"):
        problems.append("base URL is missing")
    if canonical == "deepl" and not pcfg.get("endpoint"):
        problems.append("endpoint is missing")
    if canonical == "azure":
        if not pcfg.get("endpoint"):
            problems.append("endpoint is missing")
        if not pcfg.get("region"):
            problems.append("region is missing")
    report: dict[str, Any] = {
        "provider": canonical, "status": "ready" if not problems else "not-ready",
        "problems": problems, "capabilities": cap.as_dict(),
        "configured_model": pcfg.get("model") or None, "discovery": "not-run",
    }
    if not problems and cap.supports_model_discovery and json_get is not None:
        try:
            models = discover_models(canonical, cfg, json_get=json_get)
            report.update(discovery="ok", model_count=len(models), models=[m.as_dict() for m in models])
        except Exception as exc:
            report.update(status="unhealthy", discovery="failed", problems=[redact_text(exc, collect_secret_values(cfg))])
    return report
