"""Data-driven provider capabilities used by the CLI and review reports."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from .routing import normalize_provider_alias


@dataclass(frozen=True)
class ProviderCapabilities:
    name: str
    category: str
    authentication: str
    translation_mode: str
    supports_auto_source: bool
    supports_model_selection: bool = False
    supports_model_discovery: bool = False
    supports_prompt_context: bool = False
    supports_usage_reporting: bool = False
    supports_native_glossary: bool = False
    recommended_concurrency: int = 1

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


_REGISTRY = {
    "agent_assisted": ProviderCapabilities(
        "agent_assisted",
        "connected-agent",
        "agent-session",
        "llm",
        True,
        supports_prompt_context=True,
        supports_usage_reporting=False,
        recommended_concurrency=1,
    ),
    "free": ProviderCapabilities("free", "free-online", "none", "machine-translation", True),
    "google_free": ProviderCapabilities("google_free", "free-online", "none", "machine-translation", True),
    "mymemory": ProviderCapabilities("mymemory", "free-online", "none", "machine-translation", False),
    "openrouter": ProviderCapabilities("openrouter", "hosted-llm", "api-key", "llm", True, True, True, True, True, recommended_concurrency=4),
    "openai": ProviderCapabilities("openai", "hosted-llm", "api-key", "llm", True, True, True, True, True, recommended_concurrency=4),
    "custom_openai": ProviderCapabilities("custom_openai", "custom-llm", "optional-api-key", "llm", True, True, True, True, True, recommended_concurrency=2),
    "gemini": ProviderCapabilities("gemini", "hosted-llm", "api-key", "llm", True, True, True, True, True, recommended_concurrency=4),
    "ollama": ProviderCapabilities("ollama", "local-llm", "none", "llm", True, True, True, True, supports_usage_reporting=True, recommended_concurrency=1),
    "deepl": ProviderCapabilities("deepl", "hosted-mt", "api-key", "machine-translation", True, recommended_concurrency=4),
    "google_cloud": ProviderCapabilities("google_cloud", "hosted-mt", "api-key", "machine-translation", True, recommended_concurrency=4),
    "azure": ProviderCapabilities("azure", "hosted-mt", "api-key", "machine-translation", True, recommended_concurrency=4),
    "libretranslate": ProviderCapabilities("libretranslate", "local-or-hosted-mt", "optional-api-key", "machine-translation", True, recommended_concurrency=2),
    "argos": ProviderCapabilities("argos", "local-mt", "none", "machine-translation", False),
}


def provider_capabilities(provider: str) -> ProviderCapabilities:
    canonical = normalize_provider_alias(provider)
    try:
        return _REGISTRY[canonical]
    except KeyError as exc:
        raise ValueError(f"Unsupported provider: {canonical}") from exc


def list_provider_capabilities() -> list[dict[str, Any]]:
    return [_REGISTRY[name].as_dict() for name in sorted(_REGISTRY)]
