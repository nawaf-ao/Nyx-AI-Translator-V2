"""Deterministic request packing without altering subtitle sequence or timing."""
from __future__ import annotations

import copy
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from nyx_ai_translator.languages import target_is_arabic
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.checkpoint import RETIRED_NOTICE, RetiredCheckpoint
from nyx_ai_translator.pipeline.context import estimate_context_tokens


def cue_tokens(unit: TranslationUnit) -> int:
    return estimate_context_tokens(json.dumps({"id": unit.id, "text": unit.text}, ensure_ascii=False))


def seconds(value: str | None) -> float | None:
    match = re.match(r"(?:(\d+):)?(\d+):(\d+)[,.](\d+)", value or "")
    if not match:
        return None
    return int(match.group(1) or 0) * 3600 + int(match.group(2)) * 60 + int(match.group(3)) + float("0." + match.group(4))


def gap(left: TranslationUnit, right: TranslationUnit) -> float:
    end = seconds(left.tags.get("__end__", ""))
    start = seconds(right.tags.get("__start__", ""))
    return max(0.0, start - end) if start is not None and end is not None else 0.0


def pack_units(units: list[TranslationUnit], max_chars: int, max_tokens: int | None,
               scene_gap: float, plan: list[dict[str, Any]] | None = None) -> list[list[TranslationUnit]]:
    """Fill requests, preferring meaningful gaps when a limit requires a split.

    Small pauses are hints, not inferred scene identities. Gaps >= max(10s,
    4*sensitivity) stay hard boundaries. An oversized atomic cue is explicitly
    reported; protected text is never cut silently to satisfy a heuristic cap.
    """
    chunks: list[list[TranslationUnit]] = []
    token_costs = [cue_tokens(unit) for unit in units]
    start = 0
    while start < len(units):
        end = start
        chars = tokens = 0
        reason = "end of subtitle"
        while end < len(units):
            if end > start and gap(units[end - 1], units[end]) >= max(10.0, scene_gap * 4):
                reason = "long pause"
                break
            addition = len(units[end].text) + 40
            if end > start and (chars + addition > max_chars or (max_tokens is not None and tokens + token_costs[end] > max_tokens)):
                reason = "request budget"
                break
            chars += addition
            tokens += token_costs[end]
            end += 1
        if reason == "request budget":
            candidates = [(gap(units[i - 1], units[i]), i) for i in range(start + 4, end + 1)]
            preferred = max(candidates, default=(0.0, end))
            if preferred[0] >= scene_gap:
                end = preferred[1]
                reason = "pause near request budget"
        chunk = units[start:end]
        chunks.append(chunk)
        estimated = sum(token_costs[start:end])
        oversized = len(chunk) == 1 and (len(chunk[0].text) + 40 > max_chars or (max_tokens is not None and estimated > max_tokens))
        if plan is not None:
            plan.append({"first_id": chunk[0].id, "last_id": chunk[-1].id,
                         "cues": len(chunk), "estimated_cue_tokens": estimated,
                         "reason": "oversized single cue — preserved intact" if oversized else reason,
                         "oversized": oversized})
        start = end
    return chunks


# Phase 23 Gate 10, measured on a full Conan episode (openai/gpt-6-luna, en->ar, Balanced):
# every request repeats ~1,100 tokens of instructions/profile/context, and prompt models
# answer ~90-100 completion tokens per cue (JSON plus reasoning). The old rule (content/4
# + 400 once, output 0.75x) showed 7,084 tokens for a run that used 83,936.
ESTIMATE_PROMPT_OVERHEAD_TOKENS = 1_100
ESTIMATE_OUTPUT_TOKENS_PER_CUE = 100


def _direct_requests(chunk, provider, source, target, cfg):
    from nyx_ai_translator.pipeline.preparation import request_units_for
    from nyx_ai_translator.providers.free import single_break

    if provider in {"google_cloud", "azure"}:
        return 1
    _, _, prepared = request_units_for(chunk, target, provider, cfg)
    if provider == "deepl":
        from nyx_ai_translator.providers.backends import deepl_groups
        return sum(int(any(u.text.strip() for u in group)) + int(any(single_break(u.text) for u in group))
                   for group, _ in deepl_groups(prepared, source, target, cfg))
    active = [u for u in prepared if u.text.strip()]
    breaks = sum(single_break(u.text) is not None for u in active)
    return len(active) + breaks


def _prompt_rows(chunk, row, source, target, provider, run, context):
    """Mirror the scheduler's local bisection without changing its checkpoint boundaries."""
    from nyx_ai_translator import core
    from nyx_ai_translator.models import RequestBudgetError
    from nyx_ai_translator.pipeline.preparation import request_units_for
    from nyx_ai_translator.pipeline.request_budget import check_request_budget
    from nyx_ai_translator.providers import backends

    _, _, request = request_units_for(chunk, target, provider, run)
    profile = run["_runtime"]["target_profile"]
    limit = int(run["general"].get("request_token_limit") or 0)
    if provider in {"openai", "openrouter", "custom_openai"}:
        payload = backends.openai_prompt_payload(
            request, source, target, provider, run, context, profile, core.translation_prompt, {})
        prompt = payload["messages"]
        schema = payload.get("response_format")
    else:
        prompt = core.translation_prompt(request, source, target, context_state=context, target_profile=profile)
        schema = backends.ollama_schema(request, context) if provider == "ollama" else None
    if limit:
        try:
            check_request_budget(prompt, request, limit)
        except RequestBudgetError:
            if len(chunk) > 1:
                mid = len(chunk) // 2
                for half in (chunk[:mid], chunk[mid:]):
                    child = dict(row, first_id=half[0].id, last_id=half[-1].id, cues=len(half),
                                 reason="whole-request limit")
                    if "estimated_cue_tokens" in child:
                        child["estimated_cue_tokens"] = sum(map(cue_tokens, half))
                    yield from _prompt_rows(half, child, source, target, provider, run, context)
                return
            row["request_limit_exceeded"] = True
    if provider == "openrouter":
        backends.mark_cache_breakpoint(provider, payload["model"], prompt)
    text = ("\n\n".join(m["content"] for m in prompt) if provider == "gemini"
            else json.dumps(prompt, ensure_ascii=False))
    row["estimated_input_tokens"] = estimate_context_tokens(text)
    if schema:
        row["estimated_input_tokens"] += estimate_context_tokens(json.dumps(schema, ensure_ascii=False))
    if context:
        row["planned_context"] = context.last_selection
    yield row


def runtime_estimate(units, cfg, provider, batches, source, target, context):
    """Compare a first pass with observed translation work, excluding glossary and full review."""
    from nyx_ai_translator.providers.capabilities import provider_capabilities
    general = cfg["general"]
    requests = len(batches)
    if not provider_capabilities(provider).supports_prompt_context:
        requests = sum(_direct_requests(chunk, provider, source, target, cfg) for chunk in batches)
    elif general.get("request_token_limit"):
        preview = copy.deepcopy(context)
        requests = sum(not row.get("request_limit_exceeded") for chunk in batches
                       for row in _prompt_rows(chunk, {}, source, target, provider, cfg, preview))
    return estimate_translation(units, general.get("price_input_per_million"),
                                general.get("price_output_per_million"), first_pass_requests=requests,
                                provider=provider, cfg=cfg)


def report_comparison(run_estimate, usage, usage_before, trace, progress):
    actual = usage.translation_delta(usage_before)
    if run_estimate is not None and actual is not None:
        estimated = {key: run_estimate["estimated_" + key] for key in ("requests", "input_tokens", "output_tokens")}
        retries = usage.retry_count - usage_before["retry_count"]
        if trace is not None:
            trace["estimate_vs_actual"] = {"estimated": estimated, "actual": actual, "transport_retries": retries,
                                           "estimate_basis": run_estimate["estimate_basis"]}
        if progress:
            progress(f"Estimate vs actual: requests {estimated['requests']} first pass -> {actual['requests']} including repairs "
                     f"and selective review, plus {retries} transport retries, fixed-rule input tokens "
                     f"{estimated['input_tokens']} -> {actual['input_tokens']} "
                     f"({actual['cached_input_tokens'] if actual['cached_input_tokens'] is not None else 'unknown'} cached), output tokens "
                     f"{estimated['output_tokens']} -> {actual['output_tokens'] if actual['output_tokens'] is not None else 'unknown'}"
                     + (f", cost ${actual['cost']:.4f}" if actual["cost"] is not None else ""))


def _fee(provider, cfg, review, inputs, outputs, input_price, output_price, *, selective):
    from nyx_ai_translator.providers.routing import fee_free_route, normalize_provider_alias
    general = cfg.get("general", {})
    providers = cfg.get("providers", {})
    model = providers.get(provider, {}).get("model")
    reviewer = normalize_provider_alias(general.get("review_provider") or provider)
    other_model = general.get("review_model")
    if (general.get("fallback_providers")
            or (selective and (reviewer != provider or (other_model and other_model != model)))
            or (review and (provider != "openrouter" or not model or model != review["review_model"]))):
        return None, "Independent review or backup routes may have separate charges."
    if fee_free_route(provider, local_argos=not providers.get("argos", {}).get("base_url")):
        return 0.0, "No provider fee. Infrastructure costs are excluded."
    if provider not in {"openrouter", "openai", "custom_openai", "gemini", "ollama"}:
        return None, "Token prices do not apply to this route."
    rates = (input_price, output_price)
    if all(type(v) in (int, float) and 0 <= v <= sys.float_info.max for v in rates):
        amount = inputs / 1_000_000 * input_price + outputs / 1_000_000 * output_price
        if math.isfinite(amount):
            return amount, "user-entered current prices"
    return None, "price not entered; token estimate remains available"


def estimate_translation(
    units: list[TranslationUnit], input_price: float | None = None, output_price: float | None = None,
    context_overhead_tokens: int = ESTIMATE_PROMPT_OVERHEAD_TOKENS, *, batch_token_budget: int | None = None,
    quality: str | None = None, cfg: dict[str, Any] | None = None,
    planned: dict[str, Any] | None = None, first_pass_requests: int | None = None, provider: str = "openai",
    skip_full_review: bool = False,
) -> dict[str, Any]:
    """Cost one target. Bare units have no prepared prompts, so use the measured overhead."""
    from nyx_ai_translator.pipeline.scheduler import chunk_units
    from nyx_ai_translator.pipeline.quality import quality_settings
    from nyx_ai_translator.pipeline.best_review import full_review_mode, review_estimate

    characters = sum(len(unit.text) for unit in units)
    if planned is None:
        budget = batch_token_budget or quality_settings(quality or "balanced").batch_token_budget
        requests = first_pass_requests if first_pass_requests is not None else max(
            1, len(chunk_units(units, scene_aware=True, max_tokens=budget)))
        input_tokens = max(1, (characters + 3) // 4) + requests * context_overhead_tokens
        output_tokens = max(1, int(input_tokens * 0.75), len(units) * ESTIMATE_OUTPUT_TOKENS_PER_CUE)
        result: dict[str, Any] = {"estimate_basis": "fixed-rule"}
    else:
        result = planned
        result["estimate_basis"] = "request-plan"
        requests = sum(result["components"].values())
        input_tokens = result.pop("input_tokens")
        output_tokens = result.pop("output_tokens")
    result.update(units=len(units), characters=characters, estimated_requests=requests)
    mode = full_review_mode(cfg or {}, quality or "balanced") if first_pass_requests is None else ""
    if mode:
        best = review_estimate(0 if skip_full_review else len(units), cfg or {}, mode=mode)
        result["full_review"] = best
        if mode == "best":
            result["best_quality"] = best
        if planned is not None:
            result["components"]["best_quality_full_review_requests"] = best["review_requests"]
        result["estimated_requests"] += best["review_requests"]
        input_tokens += best["review_input_tokens"]
        output_tokens += best["review_output_tokens"]
    # Balanced Arabic Smart Check can still send address suspects to the reviewer.
    from nyx_ai_translator.pipeline.profiles import profile_generation_enforced
    profile = ((cfg or {}).get("_runtime") or {}).get("target_profile")
    preset = quality_settings(quality or (cfg or {}).get("general", {}).get("default_quality") or "balanced")
    selective = preset.selective_semantic_review or (
        getattr(profile, "name", "") == "arabic-media" and target_is_arabic(getattr(profile, "language", "") or "ar")
        and profile_generation_enforced(provider))
    cost, result["price_basis"] = _fee(provider, cfg or {}, result.get("full_review"), input_tokens,
                                      output_tokens, input_price, output_price, selective=selective)
    result.update(estimated_input_tokens=input_tokens, estimated_output_tokens=output_tokens, estimated_cost=cost)
    return result


def _estimate_document(doc, path, cfg, provider, source, target, *, media_path, metadata_language,
                       resume, checkpoint_dir, input_price, output_price, file_index, input_sha256):
    from nyx_ai_translator import core
    from nyx_ai_translator.pipeline import preparation, scheduler
    from nyx_ai_translator.pipeline.glossary import glossary_analysis_prompt
    from nyx_ai_translator.pipeline.privacy import build_privacy_receipt
    from nyx_ai_translator.providers.capabilities import provider_capabilities

    run, resolution, quality, names, cleanup, _, _ = preparation.configure_target(
        doc, path, provider, cfg, source, target, metadata_language=metadata_language, preview=True)
    general = run["general"]
    diagnostics = {}
    context, fingerprint, styled, _ = preparation.prepare_context(
        doc, path, media_path, provider, run, resolution, target, names, preview=True, trace=diagnostics, input_sha256=input_sha256)
    source = resolution.provider_source
    contract = core.translation_contract_fingerprint(
        run, provider, source, target, context_fingerprint=fingerprint) if resume else ""
    work = preparation.pending_work(
        doc, path, target, provider, run, source, context, fingerprint, contract, names, styled,
        resume=resume, checkpoint_dir=checkpoint_dir, preview=True, input_sha256=input_sha256)
    units = work.units
    spans, _ = preparation.alignment_requests(doc, styled, quality, provider, cleanup)
    receipt = build_privacy_receipt(
        provider, units, run, context, all_units=doc.units, target_language=target,
        alignment_spans=len(spans), memory_hits=work.memory_hits, duplicate_count=len(work.aliases),
        checkpoint_hits=work.checkpoint_hits).as_dict()

    prompt_route = provider_capabilities(provider).supports_prompt_context
    mode = general["context_memory"]
    content = sum(estimate_context_tokens(u.text) for u in units)
    tokens = requests = 0
    plan = []
    planned_context: Counter[str] = Counter()
    if context is not None:
        context.matched_terms = set()
    for row, chunk in zip(work.plan, work.batches, strict=True):
        row.update(file_index=file_index, estimated_input_tokens=None)
        if not prompt_route:
            requests += _direct_requests(chunk, provider, source, target, run)
            plan.append(row)
            continue
        for part in _prompt_rows(chunk, row, source, target, provider, run, context):
            plan.append(part)
            if part.get("request_limit_exceeded"):
                continue
            requests += 1
            planned_context.update(part.get("planned_context", {}))
            tokens += part["estimated_input_tokens"]
            # Only unused context space can be filled with future replies.
            if requests > 1 and mode in {"smart", "full"} and context:
                tokens += max(0, context.context_token_budget - context._last_estimated_tokens)
    if "glossary_pair_skipped" in diagnostics:
        receipt["glossary_pair_skipped"] = diagnostics["glossary_pair_skipped"]
    receipt["translation_batches"] = len(plan)
    if planned_context:
        receipt["planned_context"] = dict(planned_context)
    if context and context.matched_terms is not None and prompt_route:
        receipt["matched_glossary_terms"] = len(context.matched_terms)
    if not prompt_route:
        tokens = content + sum(estimate_context_tokens(batch[0].tags["__deepl_context__"])
                               for batch in work.batches if "__deepl_context__" in batch[0].tags)
    output = max(len(units) * (ESTIMATE_OUTPUT_TOKENS_PER_CUE if prompt_route else 1), math.ceil(content * 0.80))
    output += len(plan) * (200 * bool(general.get("rolling_summary")) + 700 * bool(general.get("term_proposals")))
    # A selective pass asks about individual cues. This is a planning allowance, not a cap.
    review = math.ceil(len(units) * .10) if quality.selective_semantic_review and prompt_route else 0
    if general.get("review_max_cues"):
        review = min(review, max(0, int(general["review_max_cues"]) - work.review_passes))
    reviews = work.review_progress
    if reviews.retry:
        # A complete primary has no batch tokens to scale. Allow for the
        # explicitly requested pass over the rejected cue and its saved draft.
        uid, _ = reviews.retry
        unit = next(u for u in doc.units if u.id == uid)
        review = 1
        tokens += ESTIMATE_PROMPT_OVERHEAD_TOKENS + cue_tokens(unit) + estimate_context_tokens(work.translations[uid])
        output += ESTIMATE_OUTPUT_TOKENS_PER_CUE
    elif review:
        tokens += math.ceil(tokens * .10)
        output += math.ceil(output * .10)
    glossary = int(general.get("glossary_analysis") == "ai" and not reviews.stopped)
    if glossary:
        tokens += estimate_context_tokens(glossary_analysis_prompt(doc.units, target))
        output += min(1200, max(80, len(doc.units) * 10))
    parallel = scheduler.effective_parallelism(32, mode, provider)
    if general.get("rolling_summary") or general.get("term_proposals"):
        parallel = 1
    return estimate_translation(doc.units, input_price, output_price, quality=quality.name, cfg=run, provider=provider,
                                skip_full_review=bool(reviews.stopped and not reviews.retry), planned={
        **({"history_notice": run["_runtime"]["history_notice"]} if "history_notice" in run["_runtime"] else {}),
        **({"checkpoint_notice": run["_runtime"]["checkpoint_notice"]} if "checkpoint_notice" in run["_runtime"] else {}),
        **({"resume_blocked": True} if run["_runtime"].get("resume_blocked") else {}),
        "privacy_receipt": receipt, "batch_plan": plan, "uses_prompt_instructions": prompt_route,
        "maximum_parallel_workers": parallel, "input_tokens": tokens, "output_tokens": output,
        "components": {"translation_requests": requests,
                       "ai_glossary_requests": glossary, "possible_semantic_review_requests": review,
                       "best_quality_full_review_requests": 0},
    })


def _sum_estimates(parts):
    """Add per-file or per-target costs without batching across file boundaries."""
    result = copy.deepcopy(parts[0])
    if len(parts) == 1:
        return result
    for key in ("units", "characters", "estimated_input_tokens", "estimated_output_tokens",
                "estimated_requests", "estimated_cost"):
        result[key] = sum(item[key] for item in parts) if all(item[key] is not None for item in parts) else None
    if result["estimated_cost"] is None:
        result["price_basis"] = next(item["price_basis"] for item in parts if item["estimated_cost"] is None)
    for key in result["components"]:
        result["components"][key] = sum(item["components"][key] for item in parts)
    if result.get("full_review"):
        for key in ("review_requests", "review_input_tokens", "review_output_tokens", "estimated_review_seconds"):
            result["full_review"][key] = sum(item["full_review"][key] for item in parts)
    return result


def preflight_resume_targets(path, cfg, provider, source_language, targets, *, checkpoint_dir=None,
                             media_path=None, metadata_language=None):
    """Check later targets before a first target can start an irreversible request."""
    targets = tuple(targets)
    if len(targets) < 2 or (cfg.get("_runtime") or {}).get("fresh_translation"):
        return
    # The first target is checked at normal dispatch. Use the already prepared
    # subtitle for embedded tracks and OCR, never a second extraction.
    # The inline formatting policy can retire progress in any language.
    later = targets[1:]
    directory = Path(checkpoint_dir) if checkpoint_dir else Path(media_path or path).parent / ".nyx-progress"
    if not later or not directory.is_dir():
        return
    estimate = estimate_paths([path], cfg, provider, source_language, later, resume=True,
                              checkpoint_dir=directory, media_path=media_path, metadata_language=metadata_language)
    if estimate.get("resume_blocked"):
        raise RetiredCheckpoint(estimate.get("checkpoint_notice") or RETIRED_NOTICE)


def estimate_paths(paths: list[Path], cfg: dict[str, Any], provider: str, source_language: str,
                   targets: tuple[str, ...], *, input_price=None, output_price=None, input_encoding=None,
                   quality=None, batch_token_budget=None, resume=False, checkpoint_dir=None, media_path=None,
                   metadata_language=None, pending_files=0, aggregate=False, folder=False) -> dict[str, Any]:
    """One offline plan for CLI, agent jobs and the GUI. Keep machine totals per first target."""
    from nyx_ai_translator import core
    from nyx_ai_translator.pipeline import preparation
    from nyx_ai_translator.pipeline.privacy import build_privacy_receipt, combine_receipts
    from nyx_ai_translator.providers.routing import resolve_provider
    from nyx_ai_translator.subtitle_encoding import reading_config

    cfg = {**cfg, "general": dict(cfg["general"]), "_runtime": dict(cfg.get("_runtime") or {})}
    general = cfg["general"]
    if input_encoding:
        general["input_encoding"] = input_encoding
    provider = resolve_provider(provider, cfg)
    if quality:
        general["default_quality"] = quality
    if batch_token_budget:
        general["batch_token_budget"] = batch_token_budget
        supplied = cfg["_runtime"].get("explicit_quality_controls", ())
        if "batch_token_budget" not in supplied:
            cfg["_runtime"]["explicit_quality_controls"] = [*supplied, "batch_token_budget"]
    if not paths:
        receipt = build_privacy_receipt(provider, [], cfg, all_units=[], pending_files=pending_files,
                                        target_language=targets[0]).as_dict()
        return {"status": "pending-extraction", "files": pending_files, "unavailable_files": pending_files,
                "privacy_receipt": receipt, "estimated_cost": None, "estimated_cost_all_targets": None,
                "price_basis": "Some inputs still require extraction or OCR.",
                "message": "Counts require local extraction or OCR. No translation provider is contacted."}

    if cfg["_runtime"].get("ocr_input") and source_language.casefold() == "auto":
        from nyx_ai_translator.ocr.languages import resolve_ocr_language
        # Standalone SUP has no track language, matching translate_external_image_subtitle.
        external = media_path and Path(media_path).suffix.casefold() in core.IMAGE_SUBTITLE_EXTENSIONS
        source_language = resolve_ocr_language(
            (cfg.get("ocr") or {}).get("language"), "und" if external else metadata_language).code
    if media_path and checkpoint_dir is None:
        checkpoint_dir = Path(media_path).parent / ".nyx-progress"
    by_target: list[list[dict[str, Any]]] = [[] for _ in targets]
    encoding = {}
    warnings: list[str] = []
    for index, path in enumerate(paths, 1):
        decision = core.read_subtitle_text(path, override=general.get("input_encoding"), fallback=folder)
        file_cfg = reading_config(cfg, decision)
        if index == 1:
            encoding = {key: getattr(decision, key) for key in ("encoding", "confidence", "method", "bom", "candidates")}
        doc = core.checked_document(decision, path.suffix, encoding_bound=True)
        warnings.extend(doc.parse_warnings[:10-len(warnings)])
        for target, parts in zip(targets, by_target):
            prepared = preparation.prepare_source(doc, file_cfg, target, shared=len(targets) > 1, preview=True)
            if not prepared.units:
                raise ValueError("no translatable text cues were found")
            parts.append(_estimate_document(
                prepared, path, file_cfg, provider, source_language, target,
                media_path=media_path, metadata_language=metadata_language, resume=resume, checkpoint_dir=checkpoint_dir,
                input_price=input_price, output_price=output_price, file_index=index, input_sha256=decision.source_sha256))

    estimates = []
    for parts in by_target:
        subtotal = _sum_estimates(parts)
        subtotal["privacy_receipt"] = combine_receipts([p["privacy_receipt"] for p in parts], pending_files)
        subtotal["batch_plan"] = [row for p in parts for row in p["batch_plan"]]
        if subtotal.get("full_review"):
            subtotal["full_review"]["eligible_cues_per_target"] = sum(
                p["full_review"]["eligible_cues_per_target"] for p in parts)
        estimates.append(subtotal)
    first = estimates[0]
    total = _sum_estimates(estimates)
    result = total if aggregate else first
    batches = len(first["batch_plan"])
    maximum = max(1, min(batches, first["maximum_parallel_workers"]))
    workers = min(maximum, max(1, int(general.get("parallel", 1))))
    if warnings:
        result["warnings"] = warnings
    result.update(status="estimated", files=len(paths), units=first["units"], cues=first["units"],
                  characters=first["characters"], target_count=len(targets), input_encoding=encoding,
                  translation_batches_per_target=batches, maximum_parallel_workers=maximum,
                  selected_parallel_workers=workers, estimated_parallel_waves_per_target=math.ceil(batches / workers),
                  estimated_total_tokens=result["estimated_input_tokens"] + result["estimated_output_tokens"],
                  estimated_input_tokens_all_targets=total["estimated_input_tokens"],
                  estimated_output_tokens_all_targets=total["estimated_output_tokens"],
                  note="First-pass estimate. Context, provider batching, retries, repairs and draft-dependent review can change usage.")
    if any(p["privacy_receipt"].get("planned_context") for parts in by_target for p in parts):
        result["note"] += " Planned context excludes future replies. Later requests may fill the context budget."
    skipped = sum(p["privacy_receipt"].get("glossary_pair_skipped", 0) for parts in by_target for p in parts)
    if skipped:
        from nyx_ai_translator.pipeline.glossary import skipped_notice
        result["glossary_pair_skipped"] = skipped
        result["note"] += " " + skipped_notice(skipped)
    blocked = next((part for parts in by_target for part in parts if part.get("resume_blocked")), None)
    if blocked:
        result.update(resume_blocked=True, checkpoint_notice=blocked.get("checkpoint_notice") or RETIRED_NOTICE)
    for key in ("checkpoint_notice", "history_notice"):
        notice = result.get(key) or next((part[key] for parts in by_target for part in parts if part.get(key)), None)
        if notice:
            result[key] = notice
            result["note"] += " " + notice
    result["estimated_cost_all_targets"] = total["estimated_cost"]
    if total["estimated_cost"] is None:
        result["price_basis"] = total["price_basis"]
    if pending_files or any(row.get("request_limit_exceeded") for parts in by_target for p in parts for row in p["batch_plan"]):
        result["estimated_cost"] = result["estimated_cost_all_targets"] = None
        result["price_basis"] = ("Some inputs still require extraction or OCR." if pending_files else
                                 "A cue exceeds the whole-request limit.")
    unresolved = (cfg.get("_runtime") or {}).get("ocr_unresolved")
    if unresolved:
        result["ocr_unresolved"] = unresolved
        result["estimated_cost"] = result["estimated_cost_all_targets"] = None
        result["price_basis"] = f"Incomplete OCR ({unresolved} unresolved). Recognized dialogue only."
        result["note"] = result["price_basis"] + " " + result["note"]
    if len(targets) > 1:
        result["target_receipts"] = {target: est["privacy_receipt"] for target, est in zip(targets, estimates)}
    if aggregate:
        result.setdefault("best_quality", None)
        result.setdefault("full_review", None)
    return result
