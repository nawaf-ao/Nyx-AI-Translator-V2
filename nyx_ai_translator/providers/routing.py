"""Provider alias normalization, reporting metadata, and backend dispatch."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from typing import Any, Callable

from nyx_ai_translator.credentials import endpoint_summary
from nyx_ai_translator.languages import normalize_language


OPENAI_COMPATIBLE_PROVIDERS = {"openrouter", "openai", "custom_openai"}
NATIVE_AUTO_PROVIDERS = {"free", "google_free", "google_cloud", "azure", "libretranslate", "deepl"}
MODEL_AUTO_PROVIDERS = OPENAI_COMPATIBLE_PROVIDERS | {"agent_assisted", "gemini", "ollama"}
EXPLICIT_SOURCE_PROVIDERS = {"mymemory", "argos"}

PROVIDER_ALIASES = {
    "free:auto": "free", "free:google": "google_free", "free:mymemory": "mymemory",
    "free:libretranslate": "libretranslate", "ai:openrouter": "openrouter", "ai:openai": "openai",
    "ai:gemini": "gemini", "ai:deepl": "deepl", "ai:google_cloud": "google_cloud",
    "ai:azure": "azure", "ai:custom-openai": "custom_openai",
    "local:ollama": "ollama", "local:argos": "argos",
    "local:libretranslate": "libretranslate", "local:openai-compatible": "custom_openai",
    "agent-assisted": "agent_assisted", "agent:assisted": "agent_assisted",
    "agent:claude": "agent_assisted",
    "agent:codex": "agent_assisted",
}


def normalize_provider_alias(provider: str) -> str:
    normalized = provider.strip().lower()
    return PROVIDER_ALIASES.get(normalized, normalized)


def fee_free_route(provider: str, *, local_argos: bool = False) -> bool:
    name = normalize_provider_alias(provider)
    return name in {"free", "google_free", "mymemory"} or (name == "argos" and local_argos)


def migrate_automatic_default(cfg: dict[str, Any]) -> list[str]:
    """Keep the former first choice for saved Automatic defaults only."""
    general = cfg["general"]
    saved = general.get("default_provider")
    if not isinstance(saved, str) or saved.strip().lower() not in {"", "auto"}:
        return []
    free = (cfg.get("providers") or {}).get("free")
    if not isinstance(free, dict) or free.get("enabled") is not True:
        return []  # Never enable a disabled destination or search for another one.
    general["default_provider"] = "free"
    changed = ["general.default_provider"]
    # A concrete CLI default would activate backups that Automatic ignored.
    if general.get("fallback_providers"):
        general["fallback_providers"] = []
        changed.append("general.fallback_providers")
    return changed


def invalid_provider_field(name: str, cfg: dict[str, Any]) -> str | None:
    warnings = (cfg.get("_runtime") or {}).get("settings_warning_keys", ())
    for field in ("providers", f"providers.{name}", f"providers.{name}.enabled"):
        if field in warnings:
            return field
    return None


def check_provider_switch(name: str, cfg: dict[str, Any]) -> bool:
    """A malformed permission cannot authorize even an explicit selection."""
    enabled = cfg.get("providers", {}).get(name, {}).get("enabled", True)
    field = invalid_provider_field(name, cfg)
    if field or type(enabled) is not bool:
        field = field or f"providers.{name}.enabled"
        raise ValueError(f"Invalid {field}. Review the saved provider settings.")
    return enabled


def resolve_provider(provider: str, cfg: dict[str, Any], *, require_enabled: bool = False) -> str:
    """Automatic routing selects one default, never a list of alternatives."""
    normalized = normalize_provider_alias(provider)
    automatic = normalized == "auto"
    if automatic:
        normalized = normalize_provider_alias(str((cfg.get("general") or {}).get("default_provider") or ""))
        if normalized in {"", "auto"}:
            raise ValueError("Automatic routing requires a concrete default provider")
    if require_enabled:
        enabled = check_provider_switch(normalized, cfg)
        if automatic and not enabled:
            raise ValueError(f"Default provider {normalized} is disabled")
    return normalized


def provider_language_code(provider: str, language: str, *, role: str) -> str:
    """Return the provider dialect without discarding an explicit locale/script."""
    normalized = normalize_language(language)
    provider = normalize_provider_alias(provider)
    if provider == "deepl":
        return normalized.upper()
    return normalized


@dataclass(frozen=True)
class ProviderLanguageDecision:
    provider: str
    source_code: str | None
    target_code: str
    source_mode: str
    auto_supported: bool
    note: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def provider_language_decision(
    provider: str,
    source_language: str,
    target_language: str,
) -> ProviderLanguageDecision:
    provider = normalize_provider_alias(provider)
    source = normalize_language(source_language)
    target = provider_language_code(provider, target_language, role="target")
    if source != "auto":
        return ProviderLanguageDecision(
            provider=provider,
            source_code=provider_language_code(provider, source, role="source"),
            target_code=target,
            source_mode="locked-explicit",
            auto_supported=provider not in EXPLICIT_SOURCE_PROVIDERS,
            note="SubNyx resolved or the user supplied the source language.",
        )
    if provider in EXPLICIT_SOURCE_PROVIDERS:
        raise RuntimeError(
            f"{provider} requires an explicit source language, but SubNyx could not lock one; "
            "choose --from or use a provider with automatic detection"
        )
    if provider in MODEL_AUTO_PROVIDERS:
        mode = "model-auto"
        note = "The model is instructed to detect each cue because the run is unresolved or mixed."
    else:
        mode = "native-auto"
        note = "The provider's source parameter is omitted or set to Auto."
    return ProviderLanguageDecision(
        provider=provider,
        source_code=None,
        target_code=target,
        source_mode=mode,
        auto_supported=provider in NATIVE_AUTO_PROVIDERS | MODEL_AUTO_PROVIDERS,
        note=note,
    )


def provider_routing_summary(
    provider: str,
    cfg: dict[str, Any],
    source_language: str | None = None,
    target_language: str | None = None,
) -> dict[str, Any]:
    normalized = resolve_provider(provider, cfg)
    pcfg = (cfg.get("providers") or {}).get(normalized, {})
    if normalized == "agent_assisted":
        category = "connected-agent"
    elif normalized in {"free", "google_free", "mymemory"}:
        category = "free-online"
    elif normalized in {"ollama", "argos", "libretranslate"}:
        category = "local-or-self-hosted"
    else:
        category = "hosted-api"
    result: dict[str, Any] = {
        "requested_provider": provider,
        "provider": normalized,
        "category": category,
        "model": pcfg.get("model") or None,
    }
    result.update(endpoint_summary(cfg, normalized))
    if pcfg.get("credential_source"):
        result["credential_source"] = pcfg["credential_source"]
    if normalized == "free":
        result["backends"] = ["google", "mymemory-quality-fallback"]
    if normalized == "openrouter":
        result["openrouter"] = {
            "sort": pcfg.get("sort") or None,
            "provider_order": list(pcfg.get("provider_order") or []),
            "allow_fallbacks": pcfg.get("allow_fallbacks", True) is True,
            "reasoning_effort": pcfg.get("reasoning_effort") or "none",
        }
    if source_language is not None and target_language is not None:
        result["language_decision"] = provider_language_decision(
            normalized, source_language, target_language,
        ).as_dict()
    return result


def route_translation(
    provider: str,
    cfg: dict[str, Any],
    backends: dict[str, Callable[[], dict[str, str]]],
) -> dict[str, str]:
    """Choose a provider without depending on subtitle, pipeline, or CLI layers."""
    normalized = resolve_provider(provider, cfg, require_enabled=True)
    try:
        backend = backends[normalized]
    except KeyError as exc:
        raise ValueError(f"Unsupported provider: {normalized}") from exc
    return backend()


def openrouter_options(provider: dict[str, Any], *, review: bool = False) -> dict[str, Any]:
    """One upstream policy for translation, glossary and paid review."""
    options: dict[str, Any] = {}
    if provider.get("sort"):
        options["sort"] = provider["sort"]
    order = provider.get("provider_order")
    if order:
        if not isinstance(order, (list, tuple)) or not all(isinstance(s, str) and s.strip() for s in order):
            raise ValueError("OpenRouter provider order must be a list of named providers.")
        options["order"] = list(order)
    if review or provider.get("allow_fallbacks", True) is not True:
        options["allow_fallbacks"] = False
    return options


def authorized_route(provider: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """Bind the destinations of a durable submission without storing URLs or keys."""
    primary = resolve_provider(provider, cfg, require_enabled=True)
    general = cfg["general"]
    providers = cfg["providers"]
    routes = [(primary, providers.get(primary, {}).get("model"))]
    for item in general.get("fallback_providers") or []:
        name = normalize_provider_alias(item)
        if name == "agent_assisted":
            raise ValueError("Agent-assisted translation must be the primary provider, not a backup.")
        if name == "auto" or name == primary:
            raise ValueError("Fallback providers must be concrete and cannot include the selected primary provider.")
        routes.append((name, providers.get(name, {}).get("model")))
    if general.get("review_provider") or general.get("review_model"):
        reviewer = normalize_provider_alias(general.get("review_provider") or primary)
        routes.append((reviewer, general.get("review_model") or providers.get(reviewer, {}).get("model")))
    if general.get("full_review") or general.get("default_quality") == "best":
        from nyx_ai_translator.pipeline.best_review import best_review_model
        routes.append(("openrouter", best_review_model(cfg)))
    destinations = []
    configurable = False
    for name, model in routes:
        settings = providers.get(name, {})
        configurable |= name in {"openrouter", "openai", "custom_openai", "ollama", "azure",
                                 "deepl", "libretranslate", "argos"}
        destinations.append((name, model, settings.get("base_url"), settings.get("endpoint"),
                             settings.get("region"), openrouter_options(settings) if name == "openrouter" else None,
                             settings.get("allow_model_fallback", True) if name == "gemini" else None))
    digest = hashlib.sha256(json.dumps(destinations, sort_keys=True).encode()).hexdigest()
    return {"provider": primary, "model": routes[0][1], "signature": digest, "configurable": configurable}


def verify_route(saved: Any, current: dict[str, Any], requested: str) -> None:
    if saved is None and not current["configurable"] and normalize_provider_alias(requested) == current["provider"]:
        return
    if not saved or saved != current:
        raise ValueError("Provider route changed or cannot be verified. Submit a new job with the intended provider, model and endpoint.")
