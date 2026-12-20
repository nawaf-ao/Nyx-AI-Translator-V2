"""Phase 23 R8: the full bilingual review used by "Best quality" and the optional "Full review" switch.

Best quality (experimental) reviews with stronger instructions (report only clear errors; for Arabic,
check who is addressed and agreement) and more reasoning (``general.best_review_effort``, default
medium). It costs more and is not guaranteed to improve the translation: on Nyx's 2026-12-05 dev
benchmark neither change beat the standard review with Luna; it is kept for stronger reviewers.
The Full review switch runs the standard review (low effort, standard prompt) after any quality.

After the Refined translation is written, every cue is reviewed by the chosen
reviewer model through the existing bilingual review ledger. The ledger is the
one the review table opens for the same source/output pair, so the suggestions
are waiting there for the user's accept/reject. Nothing is applied to the
subtitle automatically and no earlier file is overwritten.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nyx_ai_translator.agent.exchange import AgentExchangePending
from nyx_ai_translator.pipeline import control
from nyx_ai_translator.models import ProviderUsage, SubtitleDocument
from nyx_ai_translator.pipeline.readability import ReadabilityProfile

# Provisional reviewer chosen in Phase 23 Gate 7; the owner may change it
# (general.best_review_model). See the Phase 23 plan, "Needs owner input".
DEFAULT_BEST_REVIEW_MODEL = "openai/gpt-6-luna"
REVIEW_BATCH = 10
BEST_REVIEW_EFFORTS = ("low", "medium", "high")
CLEAR_ERRORS_ONLY = (
    "Report an issue only when the source or neighbors clearly show the draft is wrong. "
    "Do not report wording preferences, style or punctuation."
)
ARABIC_ADDRESS_RULES = (
    "For an Arabic draft, also check from the source and neighbors who is being addressed - one man, one "
    "woman, exactly two people, or a group - and that second-person verbs, pronouns and adjectives agree with "
    "that listener; the dual is only for exactly two listeners. Check the speaker's own first-person agreement "
    "the same way, and that names, titles and relationships are kept. If the "
    "listener's gender or number cannot be determined, keep the draft and mark the id uncertain; never switch "
    "gender or number on a guess."
)


def best_review_model(cfg: dict[str, Any]) -> str:
    value = str((cfg.get("general") or {}).get("best_review_model") or DEFAULT_BEST_REVIEW_MODEL).strip()
    if len(value) > 160 or not re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.:-]+", value) or value.startswith("openrouter/"):
        raise ValueError("Choose a specific OpenRouter reviewer (vendor/model), not an automatic router.")
    return value


def best_review_scope(cfg: dict[str, Any]) -> str:
    """Phase 24 Gate 8: "risky" (default) reviews only cues with a local risk signal; "all" reviews every cue."""
    general = cfg.get("general") or {}
    if general.get("full_review"):
        return "all"
    value = str(general.get("best_review_scope") or "risky").strip().casefold()
    if value not in {"risky", "all"}:
        raise ValueError("general.best_review_scope must be risky or all")
    return value


def best_review_effort(cfg: dict[str, Any]) -> str:
    value = str((cfg.get("general") or {}).get("best_review_effort") or "medium").strip().casefold()
    if value not in BEST_REVIEW_EFFORTS:
        raise ValueError("general.best_review_effort must be low, medium or high")
    return value


def full_review_mode(cfg: dict[str, Any], quality: str) -> str:
    """"best" (enhanced review), "standard" (the Full review switch) or "" (no full review)."""
    if quality == "best":
        return "best"
    return "standard" if bool((cfg.get("general") or {}).get("full_review")) else ""


def review_instructions(target_language: str) -> str:
    rules = [CLEAR_ERRORS_ONLY]
    if str(target_language or "").casefold().split("-")[0] in {"ar", "ara", "arabic"}:
        rules.append(ARABIC_ADDRESS_RULES)
    return " ".join(rules)


def require_best_review_route(cfg: dict[str, Any], mode: str = "best") -> None:
    """The full review goes to OpenRouter; fail before translating if that cannot work."""
    best_review_model(cfg)
    provider = (cfg.get("providers") or {}).get("openrouter") or {}
    if not str(provider.get("api_key") or "").strip():
        what = "Best quality" if mode == "best" else "Full review"
        raise ValueError(f"{what} uses an OpenRouter reviewer. Add an OpenRouter API key, "
                         "or turn the full review off (choose another quality).")
    if mode == "best":
        best_review_effort(cfg)


def review_ledger_dir() -> Path:
    from nyx_ai_translator import core

    return Path(core.config_dir()) / "bilingual-reviews"


def review_ledger_path(parent: Path, source: Path, output: Path) -> Path:
    """The ledger the review table uses for this exact source/output pair (same name rule)."""
    source, output = source.resolve(), output.resolve()
    hashes = (hashlib.sha256(source.read_bytes()).hexdigest(), hashlib.sha256(output.read_bytes()).hexdigest())
    name = hashlib.sha256(repr((str(source), str(output), hashes)).encode()).hexdigest()
    return parent / (name + ".sqlite")


def review_estimate(cues: int, cfg: dict[str, Any], targets: int = 1, *, mode: str = "best") -> dict[str, Any]:
    """Extra requests/tokens/time of the full review (per-cue figures measured in Gates 7-8 and 2026-12-05).

    Medium/high reasoning roughly doubles the review's answer tokens and time (dev benchmark: 269 vs
    153 tokens per cue, ~2.4x the time).
    """
    requests = math.ceil(cues / REVIEW_BATCH) * targets if cues else 0
    effort = best_review_effort(cfg) if mode == "best" else "low"
    deep = effort != "low"
    return {
        "mode": mode,
        "scope": best_review_scope(cfg) if mode == "best" else "all",
        "eligible_cues_per_target": cues,
        "estimate_basis": "All eligible cues; risky selection depends on the draft. Unresolved source uses all cues.",
        "review_model": best_review_model(cfg),
        "review_effort": effort,
        "review_requests": requests,
        "review_input_tokens": cues * 160 * targets + requests * 500,
        "review_output_tokens": cues * (200 if deep else 70) * targets,  # answers incl. reasoning
        "estimated_review_seconds": requests * (14 if deep else 7),
        "note": ("Best quality (experimental): stronger review instructions and more reasoning; costs more "
                 "and is not guaranteed to improve the translation. " if mode == "best" else
                 "Full review: a second AI opinion on every cue. ") +
                "Suggestions wait for your accept or reject in Review; nothing is applied automatically.",
    }


def keep_review_source(path: Path) -> Path:
    """Keep a copy of a derived (extracted/OCR) source so Review can open Best's suggestions later.

    Video extraction happens in a temporary folder that is deleted after the job; the review
    ledger is keyed on the source path, so it must point at a file that stays.
    """
    data = path.read_bytes()
    folder = review_ledger_dir() / "sources"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{hashlib.sha256(data).hexdigest()[:16]}-{path.name}"
    from itertools import count
    from nyx_ai_translator.storage.publication import publish
    from nyx_ai_translator.storage.ownership import stamp

    for number in count(1):
        candidate = target if number == 1 else target.with_name(f"{target.stem}.{number}{target.suffix}")
        try:
            return publish(data, [candidate])
        except FileExistsError:
            try:
                info = stamp(candidate.lstat())
                if (not info.directory and info.size == len(data) and candidate.read_bytes() == data
                        and stamp(candidate.lstat()) == info):
                    return candidate
            except (ValueError, OSError):
                pass
    raise OSError("Unable to retain review source")


def review_allowance(cues: int) -> tuple[int, int]:
    """Request and token ceilings for one full review (with room for a retry per batch)."""
    batches = max(1, math.ceil(cues / REVIEW_BATCH))
    return batches * 2 + 4, max(20_000, cues * 1_200)


def run_full_review(source: Path, output: Path, cfg: dict[str, Any], *, source_language: str, target_language: str,
                    progress: Callable[[str], None] | None = None, ledger_dir: Path | None = None,
                    sender_factory: Callable[[], Any] | None = None, mode: str = "best",
                    provider_usage: ProviderUsage | None = None, profile: ReadabilityProfile | None = None,
                    style_reference: SubtitleDocument | None = None) -> dict[str, Any]:
    """Review every cue of ``output``; return a summary. Errors leave the translation untouched."""
    from nyx_ai_translator.reports.bilingual import BilingualReview
    from nyx_ai_translator.reports.review_dispatch import (
        dispatch_status, openrouter_sender, reconsider_receipt, review_step,
    )

    model = best_review_model(cfg)
    parent = ledger_dir or review_ledger_dir()
    parent.mkdir(parents=True, exist_ok=True)
    path = review_ledger_path(parent, source, output)
    effort = best_review_effort(cfg) if mode == "best" else None
    instructions = review_instructions(target_language) if mode == "best" else ""
    label = "Best quality review" if mode == "best" else "Full review"
    summary: dict[str, Any] = {"model": model, "mode": mode, "effort": effort or "low", "ledger": str(path),
                               "state": "not-started"}
    try:
        review = BilingualReview(path, source, output, input_encoding=(cfg.get("general") or {}).get("input_encoding", "auto"))
        before = dispatch_status(review)
        languages = {}
        if source_language and source_language != "auto" and target_language:
            languages = {"source_language": source_language, "target_language": target_language}
        scope = best_review_scope(cfg) if mode == "best" and languages else "all"
        selected = review.setup_selection(scope, profile=profile, style_reference=style_reference, **languages)
        summary["scope"] = scope
        review.set_review_scope(selected if selected is not None else [row["id"] for row in review.rows])
        summary["selected"] = len(review.rows) if selected is None else len(selected)
        max_requests, token_budget = review_allowance(len(review.rows))
        factory = sender_factory or (lambda: openrouter_sender(cfg))
        rechecked = 0
        while True:
            out = review_step(review, model=model, max_requests=max_requests, token_budget=token_budget,
                              sender_factory=factory, selected_ids=selected, effort=effort,
                              instructions=instructions, provider_usage=provider_usage)
            if progress:
                progress(f"{label}: {out['review']['checked']} / {out['review']['eligible']} cues checked")
            if out["review"]["coverage_complete"] or out["state"] == "selection-checked":
                break
            last = dispatch_status(review).get("last") or {}
            if last.get("state") == "blocked" and last.get("note") == "invalid-or-conflicting-receipt" and rechecked < 5:
                # The review table's "Recheck received response without resending": no network,
                # never accepts an edit; contradictory cues become "uncertain" for the user.
                checked = reconsider_receipt(review, int(last["id"]), acknowledge_invalid=False)
                rechecked += 1
                if (checked.get("last") or {}).get("state") == "blocked":
                    break
                continue
            if out["state"] == "routing-rejected":
                summary["error"] = "No matching endpoint. Check model and routing restrictions."
            if out["state"] != "recorded":
                break
        summary["style_rejected"] = review.reject_style_only() if mode == "best" else 0
        status = review.status()
        usage = dispatch_status(review)
        selection_done = summary.get("scope") == "risky" and review.scope_checked()
        summary.update(
            state="complete" if status["coverage_complete"] or selection_done else "incomplete",
            eligible=status["eligible"], checked=status["checked"],
            suggestions=sum(p["decision"] is None for p in status["proposals"]),
            uncertain=len(status["uncertain_ids"]), receipts_rechecked=rechecked,
            requests=usage["requests"] - before["requests"],
            reported_tokens=(None if usage["unknown_usage_requests"] > before["unknown_usage_requests"] else
                             usage["reported_tokens"] - before["reported_tokens"]),
            reported_usd=(None if usage["unknown_cost_requests"] > before["unknown_cost_requests"] else
                          (usage["reported_usd"] or 0) - (before["reported_usd"] or 0)),
            ledger_requests=usage["requests"], last=usage.get("last"),
        )
    except (AgentExchangePending, control.JobStopped):
        raise
    except Exception as exc:  # the translation is already valid and saved; report, never discard it
        summary.update(state="failed", error=f"{type(exc).__name__}: {str(exc)[:300]}")
    if progress:
        if summary.get("requests"):
            tokens, cost = summary["reported_tokens"], summary["reported_usd"]
            fee = f"${cost:.12g}" if cost is not None else "unknown"
            progress(f"{label} usage: {summary['requests']} request(s), "
                     f"{tokens if tokens is not None else 'unknown'} tokens, cost {fee}")
        if summary["state"] == "complete":
            kept = (f" {summary['uncertain']} line(s) with no clear evidence were kept as translated."
                    if summary["uncertain"] else "")
            progress(f"{label} complete: {summary['suggestions']} suggestion(s) to check in Review.{kept}")
        else:
            progress(f"Best quality review {summary['state']}; the translated subtitle is saved unchanged. "
                     f"Continue the review from the Review table. {summary.get('error', '')}".strip())
    return summary
