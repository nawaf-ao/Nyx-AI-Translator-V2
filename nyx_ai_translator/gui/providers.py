"""GUI access to provider routes and recorded qualification evidence."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from nyx_ai_translator.providers.evidence import (
    AUTOMATIC_ROUTE, PROVIDER_ROUTES, ProviderRoute,
    Certification as Certification, TESTED as TESTED, NOT_TESTED as NOT_TESTED,
)
from nyx_ai_translator.providers.routing import normalize_provider_alias

ROUTES_BY_SLUG = {route.slug: route for route in PROVIDER_ROUTES}
ROUTES_BY_VALUE = {route.value: route for route in PROVIDER_ROUTES}


def route_for_slug(slug: str) -> ProviderRoute:
    try:
        return ROUTES_BY_SLUG[slug]
    except KeyError as exc:
        raise ValueError(f"unknown provider route: {slug}") from exc


def canonical_provider(value: str) -> str:
    return normalize_provider_alias(value)


def public_routes(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    automatic = {
        **asdict(AUTOMATIC_ROUTE),
        **AUTOMATIC_ROUTE.evidence(),
        "readiness": "automatic routing",
        "enabled": True,
        "configured_model": None,
        "has_api_key": False,
        "credential_mode": None,
        "credential_source": "not-required",
        "credential_vault": None,
        "has_endpoint": False,
        "capabilities": None,
    }
    return [automatic, *(route.public(cfg) for route in PROVIDER_ROUTES)]
