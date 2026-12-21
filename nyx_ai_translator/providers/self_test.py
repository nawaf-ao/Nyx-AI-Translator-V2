"""Opt-in tiny real provider transaction check; not a semantic benchmark."""

from __future__ import annotations

import copy
import re
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable

from nyx_ai_translator.pipeline.qa import SCRIPT_SPECS
from nyx_ai_translator.security import collect_secret_values, redact_text

from nyx_ai_translator.models import ProviderError, ProviderUsage, TranslationUnit, reported_metric
from nyx_ai_translator.providers.protocol import PLACEHOLDER as PLACEHOLDER_RE
from nyx_ai_translator.providers.discovery import provider_health
from nyx_ai_translator.providers.routing import normalize_provider_alias, resolve_provider


@dataclass(frozen=True)
class ProviderTransactionResult:
    provider: str
    status: str
    failure_category: str | None
    model: str | None
    latency_seconds: float
    request_count: int
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    cost: float | None
    structural_compliance: bool
    target_script_evidence: bool
    semantic_quality: str
    synthetic_fixture: bool = True
    subtitle_content_retained: bool = False
    message: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def synthetic_units() -> list[TranslationUnit]:
    return [
        TranslationUnit(
            "1",
            "<INLINE_TAG_1>Hello, Dr. Varen!<INLINE_TAG_2>",
            "",
            tags={
                "<INLINE_TAG_1>": "<i>",
                "<INLINE_TAG_2>": "</i>",
            },
        ),
        TranslationUnit(
            "2",
            "First line\n<TAG_1>North Gate<TAG_2>: ready?",
            "",
            tags={"<TAG_1>": "{\\b1}", "<TAG_2>": "{\\b0}"},
        ),
        TranslationUnit("3", "Price: 12.50 — wait... Go!", ""),
    ]


def matches_route(requested: str, observed: str, counts: dict[str, int], requests: int) -> bool:
    allowed = {"google_free", "mymemory"} if requested == "free" else {requested}
    return (type(requests) is int and requests > 0
            and all(type(n) is int and n > 0 and normalize_provider_alias(k) in allowed for k, n in counts.items())
            and sum(counts.values()) == requests
            and observed == ("mixed" if len(counts) > 1 else next(iter(counts))))


def run_provider_transaction(
    provider: str,
    cfg: dict[str, Any],
    translate: Callable[..., dict[str, str]],
) -> ProviderTransactionResult:
    canonical = normalize_provider_alias(provider)
    usage = ProviderUsage()
    started = time.monotonic()
    secrets = collect_secret_values(cfg)

    def safe_id(value: str | None) -> str | None:
        if not value:
            return None
        if not re.fullmatch(r"[a-zA-Z0-9_.:/>+-]{1,160}", value) or "://" in value:
            return "redacted"
        return redact_text(value, secrets)

    def result(status: str, category: str | None, message: str,
               structural: bool = False, script: bool = False) -> ProviderTransactionResult:
        metrics = usage.as_dict()
        return ProviderTransactionResult(
            provider=canonical, status=status, failure_category=category,
            model=safe_id(usage.model), latency_seconds=round(time.monotonic() - started, 6),
            request_count=usage.request_count, prompt_tokens=reported_metric(metrics, "prompt_tokens"),
            completion_tokens=reported_metric(metrics, "completion_tokens"), total_tokens=reported_metric(metrics, "total_tokens"),
            cost=reported_metric(metrics, "cost"), structural_compliance=structural, target_script_evidence=script,
            semantic_quality="not-evaluated", message=message,
        )

    try:
        selected = resolve_provider(canonical, cfg, require_enabled=True)
    except ValueError:
        return result("not-ready", "configuration", "Contact not attempted. Check the configured default.")
    if selected == "agent_assisted":
        return result("needs-agent", "agent-action-required",
                      "Contact not attempted. Start an Agent-assisted job. SubNyx will not simulate that action.")
    readiness = provider_health(selected, cfg)
    if readiness["status"] != "ready":
        return result("not-ready", "configuration", "Contact not attempted. " + ", ".join(readiness["problems"]))
    requested_model = readiness["configured_model"]
    if selected == "gemini" and requested_model:
        requested_model = requested_model.removeprefix("models/")
    local = {**cfg, "general": copy.deepcopy(cfg["general"]),
             "providers": copy.deepcopy(cfg["providers"]), "_runtime": {}}
    local["general"]["fallback_providers"] = []
    units = synthetic_units()
    expected = {unit.id: PLACEHOLDER_RE.findall(unit.text) for unit in units}
    failure = None
    try:
        translations = translate(units, "en", "ar", selected, local, usage=usage, parallel=1, context_mode="none")
    except Exception as exc:
        # Provider errors can include the request body, credentials or dialogue.
        failure = safe_id(exc.category) if isinstance(exc, ProviderError) else "provider-response"
        translations = {}
    structural = isinstance(translations, dict) and translations.keys() == expected.keys() and all(
        isinstance(translations[key], str) and translations[key].strip()
        and PLACEHOLDER_RE.findall(translations[key]) == markers for key, markers in expected.items()
    )
    script = isinstance(translations, dict) and all(
        isinstance(translations.get(key), str)
        and any(c.isalpha() and SCRIPT_SPECS["ar"][1].fullmatch(c) for c in translations[key])
        for key in expected
    )
    counts = usage.provider_request_counts
    routes = ", ".join(str(safe_id(normalize_provider_alias(k))) for k in sorted(counts))
    matched = matches_route(selected, usage.provider, counts, usage.request_count) and (
        not requested_model or requested_model == usage.model
    )
    contact = "unknown"
    if failure in {"authentication", "rate-limit", "quota", "provider-http", "provider-unavailable", "blocked", "request-size"}:
        contact = f"provider returned an error ({failure})"
    elif usage.request_count or usage.retry_count:
        contact = "translation returned" if translations and usage.request_count else "attempt recorded, response unknown"
    details = [
        f"Requested {selected}" + (f" ({safe_id(requested_model)})" if requested_model else ""),
        f"Recorded {routes or 'unknown'}" + (f" ({safe_id(usage.model)})" if usage.model else ""),
        f"Contact {contact}", f"retries={usage.retry_count}", "Semantic quality not evaluated.",
    ]
    if failure:
        category = failure
    elif not structural:
        category = "structure"
    elif not script:
        category = "target-script"
    elif not matched:
        category = "routing"
    else:
        category = None
    if counts and not matched:
        details.append("Route or model differs from the request.")
    return result("failed" if category else "passed", category, " · ".join(details), structural, script)
