"""Shared subtitle data models with no CLI or provider dependencies."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class TranslationUnit:
    id: str
    text: str
    original_text: str
    line_index: int | None = None
    cue_index: int | None = None
    tags: dict[str, str] = field(default_factory=dict)


@dataclass
class SubtitleDocument:
    format: str
    input_ext: str
    output_ext: str
    original_lines: list[str]
    units: list[TranslationUnit]
    cues: list[dict[str, Any]] = field(default_factory=list)
    newline: str = "\n"
    final_newline: bool = True
    parse_errors: list[str] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)
    interpretation: str = ""
    source_sha256: str = ""

    def with_line_endings(self, source: str) -> SubtitleDocument:
        """Capture decoded source conventions before parser normalization."""
        import re

        if "\ufffd" in source:
            self.interpretation += ":literal-fffd-v1"
        counts: dict[str, int] = {}
        for match in re.finditer(r"\r\n|\r|\n", source):
            ending = match.group()
            counts[ending] = counts.get(ending, 0) + 1
        # Dict iteration preserves first appearance when counts tie.
        self.newline = max(counts, key=counts.__getitem__, default="\n")
        self.final_newline = source.endswith(("\n", "\r"))
        return self

    def serialize(self, rendered: str) -> str:
        """Apply only at the final boundary, after notes and RTL rendering."""
        text = rendered.replace("\r\n", "\n").replace("\r", "\n")
        if self.final_newline:
            if text and not text.endswith("\n"):
                text += "\n"
        else:
            text = text.rstrip("\n")
        return text.replace("\n", self.newline)


@dataclass
class ValidationResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


TEXT_CODECS = {
    "ass": ".ass", "ssa": ".ass", "subrip": ".srt", "srt": ".srt",
    "text": ".srt", "mov_text": ".srt", "webvtt": ".vtt", "vtt": ".vtt",
}
IMAGE_CODECS = {
    "hdmv_pgs_subtitle": ".sup", "hdmv_pgs": ".sup", "pgs": ".sup",
    "dvd_subtitle": ".idx", "vobsub": ".idx", "dvb_subtitle": "", "xsub": "",
}


@dataclass(frozen=True)
class SubtitleTrack:
    global_index: int
    subtitle_ordinal: int
    matroska_track_id: int | None
    codec: str
    language: str = "und"
    title: str = ""
    default: bool = False
    forced: bool = False
    dispositions: dict[str, bool] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        codec = self.codec.lower()
        if codec in TEXT_CODECS:
            return "text"
        if codec in IMAGE_CODECS:
            return "image"
        return "unknown"

    def display_identifiers(self) -> str:
        matroska_id = "n/a" if self.matroska_track_id is None else str(self.matroska_track_id)
        return f"global={self.global_index}, subtitle={self.subtitle_ordinal}, matroska={matroska_id}"


@dataclass
class TrackScore:
    track: SubtitleTrack
    score: int
    reasons: list[str] = field(default_factory=list)


@dataclass
class TrackSelection:
    selected: SubtitleTrack
    ranked: list[TrackScore]
    confidence: str

    def explanation(self) -> str:
        winner = self.ranked[0]
        details = "; ".join(winner.reasons) or "no scoring signals"
        return (
            f"selected subtitle {winner.track.subtitle_ordinal} "
            f"({winner.track.display_identifiers()}), score={winner.score}, "
            f"confidence={self.confidence}: {details}"
        )


@dataclass
class BatchResult:
    input_path: Path
    status: str
    output_path: Path | None = None
    detail: str = ""
    error_category: str | None = None
    retry_after: float | None = None


class ProviderError(RuntimeError):
    """Classified provider failure used by retry and reporting layers."""

    def __init__(
        self,
        category: str,
        message: str,
        retryable: bool = False,
        retry_after: float | None = None,
        *, status: int | None = None, reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.retry_after = retry_after
        self.status = status
        self.reason = reason


class SourceTrackMismatch(ValueError):
    """No embedded track satisfies the selected source language."""


class ProviderValidationError(ValueError):
    """Invalid translation response. Keep ValueError handling for local repair."""


def failure_category(exc: BaseException) -> str | None:
    """Keep only stable, non-sensitive categories in job history."""
    if isinstance(exc, ProviderError):
        return exc.category if exc.category in {
            "authentication", "configuration", "quota", "rate-limit", "network", "delivery-uncertain",
            "provider-unavailable", "provider-http", "malformed-response", "validation", "redirect", "blocked", "request-size",
        } else "provider"
    if isinstance(exc, SourceTrackMismatch):
        return "source-track-mismatch"
    if isinstance(exc, ProviderValidationError):
        return "validation"
    message = str(exc).casefold()
    if message.startswith(("quality assurance failed", "qa failed")):
        return "qa"
    if message.startswith("validation failed"):
        return "validation"
    return None


class PartialTranslationError(ProviderValidationError):
    """Identity-safe response with independently validated survivors."""

    def __init__(self, message: str, valid_mapping: dict[str, str], *, blocked: bool = False) -> None:
        super().__init__(message)
        self.valid_mapping = dict(valid_mapping)
        self.blocked = blocked


class RequestBudgetError(ValueError):
    """Local budget rejection; split locally, never change provider to bypass it."""


def no_provider_fee(usage: dict[str, Any]) -> bool:
    """Use the routes actually dispatched, never the primary job label or today's endpoint."""
    if usage.get("cost") is not None and _metric_value("cost", usage["cost"]) != 0:
        return False
    if "cost" in (usage.get("incomplete_metrics") or ()):
        return False
    from nyx_ai_translator.providers.routing import fee_free_route
    routes = usage.get("provider_request_counts") or {}
    count = _metric_value("request_count", usage.get("request_count"))
    if not count or not isinstance(routes, dict):
        return False
    if routes and sum(_metric_value("request_count", n) or 0 for n in routes.values()) != count:
        return False
    if not routes and not usage.get("provider"):
        return usage.get("no_fee") is True  # Aggregate of independently checked observations.
    return all(fee_free_route(str(name), local_argos=usage.get("no_fee") is True)
               for name in routes or [usage.get("provider")])


def reported_metric(usage: dict[str, Any], key: str):
    """A subtotal is useful in the raw trace but cannot stand for a completed bill."""
    if key == "cost" and no_provider_fee(usage):
        return 0.0
    if key in (usage.get("incomplete_metrics") or ()):
        return None
    return _metric_value(key, usage.get(key))


def _metric_value(key: str, value: Any):
    if key == "cost":
        return value if type(value) in (int, float) and 0 <= value < 1e9 else None
    return value if type(value) is int and 0 <= value < 2**53 else None


def add_observation(totals: dict[str, Any], usage: dict[str, Any], *metrics: str) -> None:
    """Sum recorded attempts, propagating unknowns separately for each metric."""
    count = reported_metric(usage, "request_count") or 0
    if not count:
        return
    if "cost" in metrics:
        if no_provider_fee(usage) and (not totals.get("request_count") or totals.get("no_fee")):
            totals["no_fee"] = True
        else:
            totals.pop("no_fee", None)
    for key in metrics:
        value = reported_metric(usage, key)
        previous = totals.get(key) if totals.get("request_count") else 0
        totals[key] = previous + value if previous is not None and value is not None else None
    totals["request_count"] = totals.get("request_count", 0) + count
    totals["retry_count"] = totals.get("retry_count", 0) + (reported_metric(usage, "retry_count") or 0)


@dataclass
class ProviderUsage:
    """Provider-neutral request, token, cost, and retry accounting."""

    provider: str = ""
    model: str | None = None
    request_count: int = 0
    elapsed_seconds: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None
    cost: float | None = None
    retry_count: int = 0
    retry_categories: list[str] = field(default_factory=list)
    retry_delays: list[float] = field(default_factory=list)
    validation_split_count: int = 0
    protected_segment_fallback_count: int = 0
    semantic_review_cue_count: int = 0
    semantic_strict_retry_cue_count: int = 0
    style_alignment_span_count: int = 0
    output_guard_retry_cue_count: int = 0
    same_size_retry_count: int = 0
    unresolved_cue_ids: list[str] = field(default_factory=list)
    provider_request_counts: dict[str, int] = field(default_factory=dict)

    # Legacy saved targets have no coverage evidence. Keep reported subtotals
    # while distinguishing metrics that were missing on some requests.
    missing_usage_requests: int | None = None
    incomplete_metrics: list[str] = field(default_factory=list)
    no_fee: bool = False

    def __post_init__(self) -> None:
        if not self.request_count:
            self.missing_usage_requests = 0

    def _add_metrics(self, values: dict[str, Any], previous: int) -> bool:
        observed = False
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens", "cost"):
            value = _metric_value(key, values.get(key))
            valid = value is not None
            current = getattr(self, key)
            # A transition between known and unknown leaves a subtotal.
            if previous and (current is not None) != valid and key not in self.incomplete_metrics:
                self.incomplete_metrics.append(key)
            if valid:
                observed = True
                setattr(self, key, (current or 0) + value)
        return observed

    def record(
        self,
        provider: str,
        model: str | None,
        elapsed: float,
        response: dict[str, Any] | None = None, *, no_fee: bool = False,
    ) -> None:
        from nyx_ai_translator.providers.routing import fee_free_route
        self.no_fee = (not self.request_count or self.no_fee) and fee_free_route(provider, local_argos=no_fee)
        if self.provider and self.provider != provider:
            self.provider = "mixed"
        else:
            self.provider = self.provider or provider
        if self.model and model and self.model != model:
            self.model = "mixed"
        else:
            self.model = self.model or model
        self.request_count += 1
        self.provider_request_counts[provider] = (
            self.provider_request_counts.get(provider, 0) + 1
        )
        self.elapsed_seconds += max(0.0, elapsed)
        raw = (response or {}).get("usage")
        usage = dict(raw) if isinstance(raw, dict) else {}
        details = usage.get("prompt_tokens_details")
        if isinstance(details, dict) and "cached_tokens" in details:
            usage["cached_tokens"] = details["cached_tokens"]
        cached = _metric_value("cached_tokens", usage.get("cached_tokens"))
        inputs = _metric_value("prompt_tokens", usage.get("prompt_tokens"))
        if cached is not None and inputs is not None and cached > inputs:
            usage.pop("cached_tokens")
        if not self._add_metrics(usage, self.request_count - 1) and self.missing_usage_requests is not None:
            self.missing_usage_requests += 1

    def translation_delta(self, before: dict[str, Any]) -> dict[str, Any] | None:
        """Compare only translation work on routes that report input tokens."""
        def delta(key):
            value = getattr(self, key)
            if value is None or key in self.incomplete_metrics:
                return None
            return value - (before[key] or 0)

        inputs = delta("prompt_tokens")
        if not inputs or inputs < 0:
            return None
        cost = delta("cost")
        cached = delta("cached_tokens")
        return {
            **({"cached_input_share": cached / inputs} if cached is not None and 0 <= cached <= inputs else {}),
            "requests": self.request_count - before["request_count"],
            "input_tokens": inputs,
            "output_tokens": delta("completion_tokens"),
            "cached_input_tokens": cached,
            "cost": round(cost, 6) if cost is not None else None,
        }

    def merge(self, other: "ProviderUsage") -> None:
        self.provider = self.provider or other.provider
        if self.model and other.model and self.model != other.model:
            self.model = "mixed"
        else:
            self.model = self.model or other.model
        if other.request_count:
            self.no_fee = other.no_fee and (not self.request_count or self.no_fee)
            self._add_metrics(vars(other), self.request_count)
            self.incomplete_metrics = sorted(set(self.incomplete_metrics + other.incomplete_metrics))
            if self.missing_usage_requests is None or other.missing_usage_requests is None:
                self.missing_usage_requests = None
            else:
                self.missing_usage_requests += other.missing_usage_requests
        self.request_count += other.request_count
        self.elapsed_seconds += other.elapsed_seconds
        self.retry_count += other.retry_count
        self.retry_categories.extend(other.retry_categories)
        self.retry_delays.extend(other.retry_delays)
        self.validation_split_count += other.validation_split_count
        self.protected_segment_fallback_count += other.protected_segment_fallback_count
        self.semantic_review_cue_count += other.semantic_review_cue_count
        self.semantic_strict_retry_cue_count += other.semantic_strict_retry_cue_count
        self.style_alignment_span_count += other.style_alignment_span_count
        self.output_guard_retry_cue_count += other.output_guard_retry_cue_count
        self.same_size_retry_count += other.same_size_retry_count
        self.unresolved_cue_ids.extend(other.unresolved_cue_ids)
        for provider, count in other.provider_request_counts.items():
            self.provider_request_counts[provider] = (
                self.provider_request_counts.get(provider, 0) + count
            )
        if len(self.provider_request_counts) > 1:
            self.provider = "mixed"
            self.model = "mixed"

    def record_retry(self, error: ProviderError, delay: float) -> None:
        self.retry_count += 1
        self.retry_categories.append(error.category)
        self.retry_delays.append(max(0.0, float(delay)))

    def record_validation_split(self) -> None:
        self.validation_split_count += 1

    def record_protected_segment_fallback(self) -> None:
        self.protected_segment_fallback_count += 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "request_count": self.request_count,
            "missing_usage_requests": self.missing_usage_requests,
            **({"no_fee": True} if self.no_fee else {}),
            **({"incomplete_metrics": sorted(self.incomplete_metrics)} if self.incomplete_metrics else {}),
            "network_attempt_count": self.request_count + self.retry_count,
            "provider_request_counts": dict(sorted(self.provider_request_counts.items())),
            "elapsed_seconds": round(self.elapsed_seconds, 6),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cached_tokens": self.cached_tokens,
            "cost": self.cost,
            "retry_count": self.retry_count,
            "retry_scope": "transport-only",
            "retry_categories": list(self.retry_categories),
            "retry_delays": [round(delay, 6) for delay in self.retry_delays],
            "validation_split_count": self.validation_split_count,
            "protected_segment_fallback_count": self.protected_segment_fallback_count,
            "semantic_review_cue_count": self.semantic_review_cue_count,
            "semantic_strict_retry_cue_count": self.semantic_strict_retry_cue_count,
            "style_alignment_span_count": self.style_alignment_span_count,
            "output_guard_retry_cue_count": self.output_guard_retry_cue_count,
            "same_size_retry_count": self.same_size_retry_count,
            "unresolved_cue_ids": list(self.unresolved_cue_ids),
        }
