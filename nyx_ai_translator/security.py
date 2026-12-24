"""Secret collection and recursive report redaction."""

from __future__ import annotations

import re
from typing import Any

SENSITIVE_CONFIG_KEYS = {"api_key", "key", "secret", "token", "access_token", "password", "authorization",
                         "deepl_auth_key", "ocp_apim_subscription_key", "proxy_authorization"}
_AUTH = re.compile(
    r"""(?ix)(\b(?:authorization|deepl-auth-key|x-goog-api-key|ocp-apim-subscription-key|api[_-]key)["']?\s*[:=]\s*["']?"""
    r"""(?:(?:bearer|basic|deepl-auth-key)\s+)?|\b(?:deepl-auth-key|bearer)\s+)[^\s,;"'}]+"""
)
_PROVIDER_KEY = re.compile(r"\b(?:AIza[A-Za-z0-9_-]{24,}|hf_[A-Za-z0-9]{16,}|[a-fA-F0-9]{8}-[a-fA-F0-9-]{27,}:fx)\b")

def is_sensitive_key(key: Any) -> bool:
    normalized = str(key).strip().lower().replace("-", "_")
    return normalized in SENSITIVE_CONFIG_KEYS or normalized.endswith("_api_key") or normalized.endswith("_secret") or normalized.endswith("_token")

def collect_secret_values(value: Any, *, min_length: int = 4) -> list[str]:
    """Collect configured secret strings for exact-value redaction."""
    secrets: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if is_sensitive_key(key) and isinstance(item, str) and len(item) >= min_length:
                secrets.add(item)
            else:
                secrets.update(collect_secret_values(item, min_length=min_length))
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            secrets.update(collect_secret_values(item, min_length=min_length))
    return sorted(secrets, key=len, reverse=True)

def redact_text(value: Any, secrets: list[str] | None = None) -> str:
    text = str(value)
    for secret in secrets or []:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = _AUTH.sub(r"\1[REDACTED]", text)
    text = _PROVIDER_KEY.sub("[REDACTED]", text)
    text = re.sub(r"(?i)([?&](?:key|api_key|token|access_token)=)[^&\s\"'}]+", r"\1[REDACTED]", text)
    text = re.sub(
        r"(?i)\b(?:sk|key|token|secret)[-_][A-Za-z0-9._-]{12,}\b",
        "[REDACTED]",
        text,
    )
    return text

def redact_value(value: Any, secrets: list[str] | None = None) -> Any:
    if isinstance(value, dict):
        return {
            key: (
                "[REDACTED]"
                if (
                    is_sensitive_key(key)
                    and not isinstance(item, bool)
                    and item not in (None, "", [], {}, ())
                )
                else redact_value(item, secrets)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item, secrets) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item, secrets) for item in value)
    if isinstance(value, str):
        return redact_text(value, secrets)
    return value
