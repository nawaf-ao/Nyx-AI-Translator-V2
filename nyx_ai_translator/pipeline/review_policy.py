"""Explicit review routing and bounded cue passes; never changes the draft route."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nyx_ai_translator.providers.routing import normalize_provider_alias


METADATA_PROVIDERS = {"openrouter", "openai", "custom_openai", "gemini", "ollama"}


@dataclass
class ReviewPolicy:
    provider: str
    config: dict[str, Any]
    max_cues: int = 0
    used_cues: int = 0

    def reserve(self) -> bool:
        """A strict retry is another cue pass. Transport retries are not cue passes."""
        if self.max_cues and self.used_cues >= self.max_cues:
            return False
        self.used_cues += 1
        return True

    def summary(self) -> dict[str, Any]:
        return {"provider": self.provider,
            "model": (self.config.get("providers") or {}).get(self.provider, {}).get("model", ""),
            "max_cue_passes": self.max_cues, "used_cue_passes": self.used_cues,
            "budget_scope": "semantic review cue passes, including strict passes; not a token or HTTP retry cap"}


def review_policy(cfg: dict[str, Any], primary: str) -> ReviewPolicy:
    general = cfg.get("general") or {}
    selected = str(general.get("review_provider") or "").strip()
    model = str(general.get("review_model") or "").strip()
    limit = int(general.get("review_max_cues") or 0)
    if limit < 0:
        raise ValueError("review cue budget cannot be negative")
    provider = normalize_provider_alias(selected or primary)
    if selected and provider not in METADATA_PROVIDERS:
        raise ValueError("choose a concrete prompt-capable review provider")
    if (selected or model) and not general.get("reviewer_consent", False):
        raise ValueError("confirm reviewer consent before sending subtitle text to a separately configured reviewer")
    if model and provider not in METADATA_PROVIDERS:
        raise ValueError("a review model requires a concrete prompt-capable provider")
    config = {**cfg, "general": dict(general), "_runtime": dict(cfg.get("_runtime") or {}),
        "providers": {key: dict(value) for key, value in (cfg.get("providers") or {}).items()}}
    if selected or model:
        config["general"]["fallback_providers"] = []
        # An explicitly chosen review model must not silently switch after a 404.
        config["providers"].setdefault(provider, {})["allow_model_fallback"] = False
    if model:
        config["providers"][provider]["model"] = model
    return ReviewPolicy(provider, config, limit)
