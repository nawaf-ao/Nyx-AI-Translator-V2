"""Translation-provider package with no CLI or media dependencies."""

from .routing import (
    OPENAI_COMPATIBLE_PROVIDERS,
    PROVIDER_ALIASES,
    normalize_provider_alias,
    provider_routing_summary,
    route_translation,
)
from .capabilities import ProviderCapabilities, list_provider_capabilities, provider_capabilities
from .discovery import ProviderModel, discover_models, provider_health

__all__ = [
    "OPENAI_COMPATIBLE_PROVIDERS",
    "PROVIDER_ALIASES",
    "normalize_provider_alias",
    "provider_routing_summary",
    "route_translation",
    "ProviderCapabilities",
    "ProviderModel",
    "discover_models",
    "list_provider_capabilities",
    "provider_capabilities",
    "provider_health",
]
