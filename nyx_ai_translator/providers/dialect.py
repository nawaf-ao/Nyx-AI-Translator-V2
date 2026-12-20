"""Conservative, run-local negotiation of explicit model parameter rejections."""
from __future__ import annotations

import hashlib
from typing import Any

from nyx_ai_translator.models import ProviderError


def dialect_state(cfg: dict[str, Any], endpoint: str, model: str) -> dict[str, bool]:
    key = hashlib.sha256((endpoint + "\n" + model).encode()).hexdigest()
    cache = cfg.setdefault("_runtime", {}).setdefault("model_dialects", {})
    if len(cache) >= 128 and key not in cache:
        cache.pop(next(iter(cache)), None)
    return cache.setdefault(key, {})


def apply_dialect(payload: dict[str, Any], state: dict[str, bool]) -> None:
    if state.get("omit_temperature"):
        payload.pop("temperature", None)
    if state.get("completion_limit") and "max_tokens" in payload:
        payload["max_completion_tokens"] = payload.pop("max_tokens")


def negotiate(payload: dict[str, Any], error: ProviderError, state: dict[str, bool]) -> bool:
    """Change only known parameters on explicit HTTP 400 rejection evidence."""
    if error.category != "provider-http" or error.status != 400:
        return False
    if "response_format" in payload and error.reason == "response_format":
        payload.pop("response_format")
        state["omit_schema"] = True
    elif "temperature" in payload and error.reason == "temperature":
        state["omit_temperature"] = True
    elif "max_tokens" in payload and error.reason == "max_completion_tokens":
        state["completion_limit"] = True
    else:
        return False
    apply_dialect(payload, state)
    return True
