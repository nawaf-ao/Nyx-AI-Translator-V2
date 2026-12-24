"""Explicit provider fallback policy with auditable provenance."""

from __future__ import annotations

from typing import Any, Callable

from nyx_ai_translator.pipeline import control
from nyx_ai_translator.agent.exchange import AgentExchangeCancelled, AgentExchangePending
from nyx_ai_translator.pipeline.control import JobStopped
from nyx_ai_translator.models import PartialTranslationError, ProviderError, RequestBudgetError, TranslationUnit

from .routing import normalize_provider_alias


OPTIONAL_REVIEW_TERMINAL = frozenset({"delivery-uncertain", "quota", "authentication"})


def route_with_fallback(
    primary: str,
    fallbacks: list[str],
    backends: dict[str, Callable[[], dict[str, str]]],
    *,
    provenance: list[dict[str, Any]] | None = None,
    cue_ids: list[str] | None = None,
    request_units: list[TranslationUnit] | None = None,
    providers: dict[str, Any] | None = None,
    optional_review: bool = False,
) -> dict[str, str]:
    terminal = OPTIONAL_REVIEW_TERMINAL if optional_review else {"delivery-uncertain"}
    candidates = [normalize_provider_alias(primary), *[normalize_provider_alias(item) for item in fallbacks]]
    if "agent_assisted" in candidates[1:]:
        raise ValueError("Agent-assisted translation must be the primary provider, not a backup.")
    completed: dict[str, str] = {}
    last_error: Exception | None = None
    for index, candidate in enumerate(candidates):
        backend = backends.get(candidate)
        if backend is None:
            last_error = ValueError(f"fallback provider is unavailable: {candidate}")
            continue

        def record(status: str, **extra: Any) -> None:
            if provenance is None:
                return
            if index:
                extra["cue_ids"] = [u.id for u in request_units] if request_units is not None else list(cue_ids or [])
                model = (providers or {}).get(candidate, {}).get("model")
                if model:
                    extra["model"] = model
            provenance.append({"provider": candidate, "role": "fallback" if index else "primary",
                               "status": status, **extra})

        try:
            control.checkpoint()
            result = backend()
            record("success")
            return {**completed, **result} if completed else result
        except PartialTranslationError as exc:
            # Retrying missing IDs would resend the DeepL group whose reply was lost.
            if isinstance(exc.__cause__, ProviderError) and exc.__cause__.category in terminal:
                record("failed", error_type=type(exc.__cause__).__name__)
                raise exc.__cause__ from None
            if (candidate != "deepl" or request_units is None or not isinstance(exc.__cause__, ProviderError)
                    or index + 1 == len(candidates)):
                if completed:
                    raise PartialTranslationError(str(exc), {**completed, **exc.valid_mapping}, blocked=exc.blocked) from exc
                raise
            # Backends close over this private list. Keep finished groups out of both the
            # backup payload and its request-limit check and provenance.
            completed.update(exc.valid_mapping)
            request_units[:] = [u for u in request_units if u.id not in completed]
            record("failed", error_type=type(exc.__cause__).__name__)
        except (AgentExchangePending, AgentExchangeCancelled, JobStopped, RequestBudgetError):
            # These are workflow control boundaries, not provider failures.
            # Falling through would leak work to another provider after a pause,
            # cancellation, stop, or durable agent hand-off.
            raise
        except Exception as exc:
            last_error = exc
            record("failed", error_type=type(exc).__name__)
            if isinstance(exc, ProviderError) and exc.category in terminal:
                raise
    if last_error is not None:
        raise last_error
    raise RuntimeError("no provider was available")
