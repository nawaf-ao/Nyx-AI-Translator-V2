"""Chunking, parallel scheduling, adaptive concurrency, and split retries."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import replace
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable

from contextvars import copy_context
from nyx_ai_translator.pipeline import control
from nyx_ai_translator.models import ProviderError, ProviderUsage, ProviderValidationError, RequestBudgetError, TranslationUnit, reported_metric
from nyx_ai_translator.pipeline.context import ContextState, MetadataReply
from nyx_ai_translator.pipeline.batch_plan import pack_units, seconds as _time_seconds
from nyx_ai_translator.pipeline.control import JobControl
from nyx_ai_translator.pipeline.qa import (
    refine_arabic_media_translation, strip_rtl_inline_style_placeholders,
    target_is_arabic,
)
from nyx_ai_translator.providers.routing import OPENAI_COMPATIBLE_PROVIDERS, normalize_provider_alias, resolve_provider
from nyx_ai_translator.providers.protocol import (
    InvalidReplyUnicode, OutputLimitError, PartialTranslationError, require_text,
)

ADAPTIVE_CONCURRENCY_PROVIDERS = OPENAI_COMPATIBLE_PROVIDERS | {"gemini"}

class AdaptiveConcurrencyController:
    """Coordinate provider request concurrency after shared rate-limit signals.

    The executor may keep its original worker count; this gate controls how many
    HTTP attempts may actually be in flight. A rate-limit wave halves the gate,
    applies one global cooldown, and successful attempts restore capacity
    additively without exceeding the scheduler's context-safe maximum.
    """

    def __init__(
        self,
        max_concurrency: int,
        success_threshold: int = 4,
        clock: Callable[[], float] = time.monotonic,
        request_interval: float = 0.0,
    ) -> None:
        self.max_limit = max(1, int(max_concurrency))
        self.current_limit = self.max_limit
        self.minimum_limit = self.max_limit
        self.success_threshold = max(1, int(success_threshold))
        self.active_requests = 0
        self.cooldown_until = 0.0
        self.rate_limit_events = 0
        self.reductions = 0
        self.recoveries = 0
        self.success_streak = 0
        self.global_cooldown_seconds = 0.0
        self._reduction_suppressed_until = 0.0
        self._clock = clock
        self._request_interval = max(0.0, request_interval)
        self._next_request = 0.0
        self._condition = threading.Condition()
        self._trace_target: dict[str, Any] | None = None

    def _snapshot_unlocked(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "initial_limit": self.max_limit,
            "minimum_limit": self.minimum_limit,
            "final_limit": self.current_limit,
            "active_requests": self.active_requests,
            "rate_limit_events": self.rate_limit_events,
            "reductions": self.reductions,
            "recoveries": self.recoveries,
            "success_streak": self.success_streak,
            "global_cooldown_seconds": round(self.global_cooldown_seconds, 6),
        }

    def _publish_unlocked(self) -> None:
        if self._trace_target is not None:
            self._trace_target.clear()
            self._trace_target.update(self._snapshot_unlocked())

    def attach_trace(self, target: dict[str, Any]) -> None:
        """Keep a report dictionary current even if the caller later fails."""
        with self._condition:
            self._trace_target = target
            self._publish_unlocked()

    def acquire(self) -> None:
        announced = False
        while True:
            # Never hold the shared lock across a pause or a progress callback.
            control.checkpoint()
            with self._condition:
                now = self._clock()
                remaining = max(self.cooldown_until, self._next_request) - now
                if remaining > 0:
                    if announced or self.cooldown_until <= now:
                        self._condition.wait(timeout=min(remaining, 1.0))
                        continue
                elif self.active_requests < self.current_limit:
                    self._next_request = now + self._request_interval
                    self.active_requests += 1
                    self._publish_unlocked()
                    return
                else:
                    self._condition.wait(timeout=1.0)
                    continue
            control.rate_limit_notice(remaining)
            announced = True

    def record_success(self) -> None:
        with self._condition:
            self.active_requests = max(0, self.active_requests - 1)
            now = self._clock()
            if now >= self.cooldown_until and self.current_limit < self.max_limit:
                self.success_streak += 1
                if self.success_streak >= self.success_threshold:
                    self.current_limit += 1
                    self.recoveries += 1
                    self.success_streak = 0
            else:
                self.success_streak = 0
            self._publish_unlocked()
            self._condition.notify_all()

    def record_failure(self) -> None:
        """Release an attempt without changing rate-limit capacity."""
        with self._condition:
            self.active_requests = max(0, self.active_requests - 1)
            self.success_streak = 0
            self._publish_unlocked()
            self._condition.notify_all()

    def record_rate_limit(self, delay: float) -> None:
        with self._condition:
            now = self._clock()
            delay = max(0.0, float(delay))
            self.active_requests = max(0, self.active_requests - 1)
            self.rate_limit_events += 1
            self.success_streak = 0

            old_remaining = max(0.0, self.cooldown_until - now)
            new_remaining = max(old_remaining, delay)
            self.cooldown_until = now + new_remaining
            self.global_cooldown_seconds += max(0.0, new_remaining - old_remaining)

            # Several workers can receive 429 from the same provider wave. Only
            # the first signal in that cooldown window reduces global capacity.
            if now >= self._reduction_suppressed_until:
                reduced_limit = max(1, (self.current_limit + 1) // 2)
                if reduced_limit < self.current_limit:
                    self.current_limit = reduced_limit
                    self.minimum_limit = min(self.minimum_limit, reduced_limit)
                    self.reductions += 1
            self._reduction_suppressed_until = max(
                self._reduction_suppressed_until, self.cooldown_until, now + 0.05,
            )
            self._publish_unlocked()
            self._condition.notify_all()

    def as_dict(self) -> dict[str, Any]:
        with self._condition:
            return self._snapshot_unlocked()

def chunk_units(
    units: list[TranslationUnit],
    max_chars: int = 3500,
    *,
    scene_aware: bool = False,
    max_tokens: int | None = None,
    hard_gap_seconds: float = 2.0,
    packed: bool = False,
    plan: list[dict[str, Any]] | None = None,
) -> list[list[TranslationUnit]]:
    if packed:
        return pack_units(units, max_chars, max_tokens, hard_gap_seconds, plan)
    chunks: list[list[TranslationUnit]] = []
    current: list[TranslationUnit] = []
    size = 0

    def finish(reason: str) -> None:
        chunks.append(current)
        if plan is not None:
            oversized = size > max_chars or (max_tokens is not None and (size + 3) // 4 > max_tokens)
            plan.append({"first_id": current[0].id, "last_id": current[-1].id, "cues": len(current),
                         "reason": "oversized single cue — preserved intact" if oversized else reason,
                         "oversized": oversized})

    previous: TranslationUnit | None = None
    for unit in units:
        add = len(unit.text) + 40
        token_limit_hit = max_tokens is not None and (size + add + 3) // 4 > max_tokens
        gap_boundary = False
        soft_boundary = False
        if scene_aware and previous is not None:
            previous_end = _time_seconds(previous.tags.get("__end__", ""))
            current_start = _time_seconds(unit.tags.get("__start__", ""))
            gap_boundary = previous_end is not None and current_start is not None and current_start - previous_end >= hard_gap_seconds
            soft_boundary = size >= max_chars * 0.65 and bool(re.search(r"[.!?…]['\"”’)]?$", previous.text.strip()))
        if current and (size + add > max_chars or token_limit_hit or gap_boundary or soft_boundary):
            finish("scene pause" if gap_boundary else "sentence end" if soft_boundary else "request budget")
            current = []
            size = 0
        current.append(unit)
        size += add
        previous = unit
    if current:
        finish("end of subtitle")
    return chunks

def request_batches(units: list[TranslationUnit], cfg: dict[str, Any], *, max_chars: int = 3500,
                    plan: list[dict[str, Any]] | None = None) -> list[list[TranslationUnit]]:
    return chunk_units(
        units, max_chars=max_chars, plan=plan,
        scene_aware=bool(cfg["general"].get("scene_aware_batching", True)),
        max_tokens=int(cfg["general"].get("batch_token_budget", 900)),
        hard_gap_seconds=float(cfg["general"].get("scene_hard_gap_seconds", 2.0)),
        packed=cfg["general"].get("batch_mode") == "packed",
    )


def effective_parallelism(requested: int, context_mode: str, provider: str) -> int:
    """Apply conservative context-safety limits to user-requested concurrency."""
    requested = max(1, int(requested))
    if normalize_provider_alias(provider) == "agent_assisted":
        return 1
    mode = (context_mode or "none").lower()
    cap = {"none": 4, "nearby": 2, "minimal": 2, "smart": 1, "full": 1}.get(mode, 1)
    return min(requested, cap)

def _unicode_retry(request: Callable[[], dict[str, str]], usage: ProviderUsage | None) -> dict[str, str]:
    try:
        return accepted_text(request())
    except InvalidReplyUnicode:
        if usage is not None:
            usage.same_size_retry_count += 1
        return accepted_text(request())


def accepted_text(mapping: dict[str, str]) -> dict[str, str]:
    """Reject invalid Unicode before a draft reaches context, previews or progress."""
    for text in mapping.values():
        require_text(text)
    return mapping


def translate_units(
    units: list[TranslationUnit],
    source_language: str,
    target_language: str,
    provider: str,
    cfg: dict[str, Any],
    retry_smaller: bool = False,
    progress: Callable[[str], None] | None = None,
    context_state: ContextState | None = None,
    max_chars: int | None = None,
    checkpoint_callback: Callable[[dict[str, str]], None] | None = None,
    usage: ProviderUsage | None = None,
    parallel: int | None = None,
    request_interval: float | None = None,
    context_mode: str | None = None,
    scheduler_trace: dict[str, Any] | None = None,
    translate_adaptive: Callable[..., dict[str, str]] | None = None,
    batches: list[list[TranslationUnit]] | None = None,
) -> dict[str, str]:
    if translate_adaptive is None:
        raise RuntimeError("scheduler translate_adaptive callback not configured")
    provider = resolve_provider(provider or "auto", cfg, require_enabled=True)
    translations: dict[str, str] = {}
    chunk_budget = max_chars if max_chars is not None else (1800 if retry_smaller else 3500)
    requested_parallel = int(parallel if parallel is not None else cfg["general"].get("parallel", 1))
    interval = max(0.0, float(request_interval if request_interval is not None else cfg["general"].get("request_interval", 0.0)))
    mode = str(context_mode if context_mode is not None else cfg["general"].get("context_memory", "none")).lower()
    safe_worker_limit = effective_parallelism(requested_parallel, mode, provider)
    if context_state and (context_state.rolling_summary or context_state.term_proposals):
        # Metadata is accumulated in source order, never raced between workers.
        safe_worker_limit = 1
    if retry_smaller and context_state:
        # A final QA repair never contributes fresh scene evidence.
        context_state = copy.copy(context_state)
        context_state.rolling_summary = context_state.term_proposals = False
        context_state.history_targets = {}
    chunks = batches if batches is not None else request_batches(units, cfg, max_chars=chunk_budget)
    # Worker selection must never change the subtitle's batch boundaries.  The
    # stable cue IDs already make out-of-order completion safe to merge; using
    # more workers simply sends more of those precomputed batches at once.
    # There is no benefit in creating idle executor threads when a short input
    # contains fewer chunks than the user's requested concurrency.
    workers = min(safe_worker_limit, len(chunks)) if chunks else 1
    normalized_provider = normalize_provider_alias(provider)
    if normalized_provider == "gemini" or any(
        normalize_provider_alias(name) == "gemini" for name in cfg["general"].get("fallback_providers") or []
    ):
        # Share model recovery evidence with the file even in a parallel worker copy.
        runtime = cfg.setdefault("_runtime", {})
        runtime.setdefault("provider_model_fallbacks", [])
        runtime.setdefault("provider_notices", [])
    shared = (cfg.get("_runtime") or {}).get("folder_controller")
    concurrency_controller = shared or (
        AdaptiveConcurrencyController(workers)
        if normalized_provider in ADAPTIVE_CONCURRENCY_PROVIDERS else None
    )
    runtime = dict(cfg.get("_runtime") or {})
    job_control = runtime.get("job_control")
    if concurrency_controller is not None:
        runtime["adaptive_concurrency_controller"] = concurrency_controller
    budget = runtime["isolation_budget"] = runtime.get("isolation_budget") or control.IsolationBudget()
    if "provider_model_fallbacks" in runtime:
        runtime["gemini_lock"] = threading.Lock()
    runtime_cfg = {**cfg, "_runtime": runtime}
    blocked_batches = 0

    def check_blocks(batch):
        nonlocal blocked_batches
        if batch and all(unit.id in budget.blocked_ids for unit in batch):
            blocked_batches += 1
            if blocked_batches >= 2:
                raise ProviderError("blocked", "Provider blocked two full batches. Review saved progress before retrying.")

    if scheduler_trace is not None:
        scheduler_trace.update({
            "requested_parallel": requested_parallel,
            "effective_parallel": workers,
            "context_safe_worker_limit": safe_worker_limit,
            "active_workers": workers if chunks else 0,
            "parallelized": workers > 1 and len(chunks) > 1,
            "context_mode": mode,
            "request_interval": interval,
            "chunk_count": len(chunks),
            "chunk_budget_chars": chunk_budget,
            "adaptive_concurrency": (
                concurrency_controller.as_dict() if concurrency_controller is not None else {"enabled": False}
            ),
        })
        if concurrency_controller is not None and shared is None:
            concurrency_controller.attach_trace(scheduler_trace["adaptive_concurrency"])
    if requested_parallel != workers and progress:
        progress(f"parallel scheduler: requested {requested_parallel}, using {workers} for context mode '{mode}'")
    if workers > 1 and len(chunks) > 1:
        if progress:
            progress(f"parallel scheduler: {len(chunks)} chunks, {workers} workers, request interval {interval:g}s")
        last_submission: float | None = None
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="nyx-translate") as executor:
            for wave_start in range(0, len(chunks), workers):
                wave = list(enumerate(chunks[wave_start:wave_start + workers], wave_start))
                contexts: dict[int, ContextState] = {}
                futures: dict[Any, tuple[int, list[TranslationUnit], ProviderUsage | None]] = {}
                for chunk_index, chunk in wave:
                    if isinstance(job_control, JobControl):
                        job_control.checkpoint()
                    if last_submission is not None and interval:
                        remaining = interval - (time.perf_counter() - last_submission)
                        if remaining > 0:
                            time.sleep(remaining)
                    worker_context = copy.deepcopy(context_state) if context_state is not None else None
                    if worker_context is not None:
                        worker_context.pending_pairs = []
                        worker_context.response_context.clear()
                        contexts[chunk_index] = worker_context
                    worker_usage = ProviderUsage() if usage is not None else None
                    future = executor.submit(
                        copy_context().run, translate_adaptive, chunk, source_language, target_language, provider, runtime_cfg,
                        progress=progress, context_state=worker_context, usage=worker_usage,
                    )
                    futures[future] = (chunk_index, chunk, worker_usage)
                    last_submission = time.perf_counter()
                completed: dict[int, tuple[list[TranslationUnit], dict[str, str], ProviderUsage | None]] = {}
                failures: list[tuple[int, BaseException, ProviderUsage | None]] = []
                for future in as_completed(futures):
                    chunk_index, chunk, worker_usage = futures[future]
                    try:
                        mapping = accepted_text(future.result())
                        expected_ids = [unit.id for unit in chunk]
                        if set(mapping) != set(expected_ids):
                            missing = [key for key in expected_ids if key not in mapping]
                            extras = [key for key in mapping if key not in set(expected_ids)]
                            raise ProviderValidationError(f"parallel chunk id mismatch: missing={missing}, extras={extras}")
                        completed[chunk_index] = (chunk, mapping, worker_usage)
                    except BaseException as exc:
                        failures.append((chunk_index, exc, worker_usage))
                    if context_state is not None:
                        context_state.response_context.update(contexts[chunk_index].response_context)
                for chunk_index in sorted(completed):
                    chunk, mapping, worker_usage = completed[chunk_index]
                    expected_ids = [unit.id for unit in chunk]
                    translations.update({unit_id: mapping[unit_id] for unit_id in expected_ids})
                    if usage is not None and worker_usage is not None:
                        usage.merge(worker_usage)
                    if context_state is not None:
                        for sources, targets in contexts[chunk_index].pending_pairs or []:
                            context_state.add_pair(sources, targets)
                if usage is not None:
                    for _chunk_index, _exc, worker_usage in failures:
                        if worker_usage is not None:
                            usage.merge(worker_usage)
                if completed and checkpoint_callback:
                    try:
                        checkpoint_callback(dict(translations))
                    except (OSError, ValueError, TypeError, RecursionError):
                        # A lost reply in the same wave must still prevent automatic retries.
                        if any(isinstance(exc, ProviderError) and exc.category == "delivery-uncertain"
                               for _, exc, _ in failures):
                            raise ProviderError(
                                "delivery-uncertain",
                                "Saving translation progress failed. A parallel request lost its reply "
                                "and may have been billed. Check provider usage and saved progress before retrying.",
                            ) from None
                        raise
                if failures:
                    # Honor cancellation first. A known rejection in an earlier chunk
                    # must not hide a possible charge for a different request.
                    failures.sort(key=lambda item: (
                        isinstance(item[1], Exception) and not isinstance(item[1], control.JobStopped),
                        not (isinstance(item[1], ProviderError) and item[1].category == "delivery-uncertain"),
                        item[0],
                    ))
                    raise failures[0][1]
                for completed_batch, _, _ in completed.values():
                    check_blocks(completed_batch)
                if progress:
                    for chunk_index in sorted(completed):
                        progress(f"parallel scheduler: completed chunk {chunk_index + 1}/{len(chunks)}")
        if scheduler_trace is not None and concurrency_controller is not None:
            scheduler_trace["adaptive_concurrency"] = concurrency_controller.as_dict()
        return translations
    last_request: float | None = None
    for idx, chunk in enumerate(chunks, 1):
        if isinstance(job_control, JobControl):
            job_control.checkpoint()
        if last_request is not None and interval:
            remaining = interval - (time.perf_counter() - last_request)
            if remaining > 0:
                time.sleep(remaining)
        if progress and len(chunks) > 1:
            progress(f"Translating chunk {idx}/{len(chunks)} ({len(chunk)} subtitle text units)")
        last_request = time.perf_counter()
        translations.update(translate_adaptive(chunk, source_language, target_language, provider, runtime_cfg, progress=progress, context_state=context_state, usage=usage))
        if checkpoint_callback:
            checkpoint_callback(dict(translations))
        check_blocks(chunk)
    if scheduler_trace is not None and concurrency_controller is not None:
        scheduler_trace["adaptive_concurrency"] = concurrency_controller.as_dict()
    return translations

def _unresolved(unit, usage, progress, reason):
    if usage is not None:
        usage.unresolved_cue_ids.append(unit.id)
    if progress:
        progress(f"Warning: cue {unit.id}: {reason}; kept source for review")
    return {unit.id: unit.text}


def translate_single_unit_segments(
    unit: TranslationUnit,
    source_language: str,
    target_language: str,
    provider: str,
    cfg: dict[str, Any],
    progress: Callable[[str], None] | None = None,
    context_state: ContextState | None = None,
    usage: ProviderUsage | None = None,
    translate_chunk_func: Callable[..., dict[str, str]] | None = None,
) -> dict[str, str]:
    """Translate around protected placeholders when a provider damages them."""
    if translate_chunk_func is None:
        raise RuntimeError("scheduler translate_chunk callback not configured")
    # Use the same effective controls as core.translate_chunk. Otherwise an
    # intentionally removed italic span can send this fallback down the
    # independent-fragment path and split an idiom that should stay whole.
    from nyx_ai_translator.pipeline.preparation import inline_style_mode
    cleanup = inline_style_mode(cfg)
    if target_is_arabic(target_language) and cleanup == "emphasis":
        unit = copy.deepcopy(unit)
        unit.text = strip_rtl_inline_style_placeholders(unit, unit.text, target_language, cleanup)
    from nyx_ai_translator.pipeline import sentence_style
    from .output_guards import FRAGMENT_PADDING, SOFT_ISSUES, cue_issues

    def recover(part):
        mapping = _unicode_retry(lambda: translate_chunk_func(
            [part], source_language, target_language, provider, cfg, progress=progress,
            context_state=context_state, usage=usage), usage)
        if set(mapping) != {part.id} or not mapping[part.id].strip():
            raise ProviderValidationError("missing recovery text")
        text = mapping[part.id]
        issues = cue_issues(part.text, text, target_language)
        if set(issues) - SOFT_ISSUES - {FRAGMENT_PADDING} or sentence_style.TOKEN.search(text):
            raise ProviderValidationError("invalid recovery text")
        if issues and progress:
            progress(f"Warning: cue {unit.id}: {'; '.join(issues)}")
        return text

    plan = sentence_style.plan(unit)
    if plan:
        plain = sentence_style.plain_unit(unit, plan, False)
        try:
            from .readability import configured_line_width
            text, omitted = sentence_style.restore(plan, recover(plain),
                                                  line_width=configured_line_width(cfg, target_language))
        except (InvalidReplyUnicode, RequestBudgetError):
            raise
        except ValueError:
            return _unresolved(unit, usage, progress, "whole-dialogue retry failed")
        sentence_style.remember(cfg, unit.id, text)
        if progress:
            progress(f"Warning: cue {unit.id}: retried whole dialogue; inline styling omitted ({omitted} spans)")
        return {unit.id: text}
    marker_pattern = r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>"
    parts = re.split(f"({marker_pattern})", unit.text)
    if len(parts) == 1:
        raise ValueError(f"No protected segments available for unit {unit.id}")
    markers = parts[1::2]
    if all(re.fullmatch(r"<ASS_BREAK_\d+>", marker) for marker in markers):
        # Translating individual English lines breaks idioms ("live / up to")
        # and Arabic morphology. For break-only cues, translate the whole cue
        # and then reinsert the unchanged markers at complete-word boundaries.
        source_lines = parts[::2]
        joined = " ".join(line.strip() for line in source_lines)
        whole = TranslationUnit(unit.id, joined, joined,
            tags={key:value for key,value in unit.tags.items() if key.startswith("__")})
        text = recover(whole).strip()
        words = text.split()
        count = len(source_lines)
        if len(words) < count or any(not line.strip() for line in source_lines):
            raise ProviderValidationError(f"Cannot restore {count} nonempty lines for unit {unit.id}")
        total_source = sum(len(line.strip()) for line in source_lines)
        result_parts, offset, cumulative = [], 0, 0
        for index, line in enumerate(source_lines[:-1]):
            cumulative += len(line.strip())
            ideal = round(len(words) * cumulative / max(1,total_source))
            cut = max(offset + 1, min(ideal, len(words) - (count-index-1)))
            result_parts.extend([" ".join(words[offset:cut]), markers[index]])
            offset = cut
        result_parts.append(" ".join(words[offset:]))
        repaired = refine_arabic_media_translation(unit.text, "".join(result_parts), target_language)
        if progress:
            progress(f"translated whole cue and restored {len(markers)} line break(s) for unit {unit.id}")
        return {unit.id: repaired}
    rebuilt: list[str] = []
    segment_number = 0
    for part in parts:
        if re.fullmatch(marker_pattern, part):
            rebuilt.append(part)
        elif part.strip():
            segment_number += 1
            segment_id = f"{unit.id}__segment_{segment_number}"
            segment = TranslationUnit(segment_id, part, part,
                                      tags={"__ass_prefix__": ""} if "__ass_prefix__" in unit.tags else {})
            translated_part = recover(segment)
            # Providers commonly trim isolated fragment boundaries. Rebuilding
            # "<TAG_1>that<TAG_2> title" without its source separator then glues
            # the styled word to the next word. Retain only existing boundary
            # whitespace; never invent spaces around an intra-word style tag.
            leading = part[: len(part) - len(part.lstrip())]
            trailing = part[len(part.rstrip()):]
            if leading:
                translated_part = leading + translated_part.lstrip()
            if trailing:
                translated_part = translated_part.rstrip() + trailing
            rebuilt.append(translated_part)
        else:
            rebuilt.append(part)
    translated = refine_arabic_media_translation(unit.text, "".join(rebuilt), target_language)
    if progress:
        progress(f"translated protected segments independently for unit {unit.id}")
    return {unit.id: translated}

def _record_context_pair(context_state: ContextState | None, chunk: list[TranslationUnit], mapping: dict[str, str]) -> None:
    if not context_state:
        return
    source_texts = [unit.text for unit in chunk]
    translated_texts = [mapping[unit.id] for unit in chunk if unit.id in mapping]
    if len(source_texts) == len(translated_texts):
        context_state.add_pair(source_texts, translated_texts)
        if context_state.mode.casefold() in {"smart", "full"}:
            context_state.history_targets.update((u.id, mapping[u.id]) for u in chunk)

def _retry_copy(unit: TranslationUnit, reason: str, around: list[TranslationUnit] | None) -> TranslationUnit:
    """A copy of ``unit`` carrying the checker's exact reason and, once, its reference-only neighbours."""
    from nyx_ai_translator.pipeline.cue_evidence import REFERENCE_NEIGHBOURS, REJECTED_ANSWER
    from nyx_ai_translator.pipeline.output_guards import visible
    tags = dict(unit.tags)
    tags[REJECTED_ANSWER] = " ".join(str(reason).split())[:240]
    ids = [u.id for u in around or []]
    if REFERENCE_NEIGHBOURS not in tags and unit.id in ids and len(ids) > 1:
        i = ids.index(unit.id)
        assert around is not None
        near = {"before": [visible(u.text) for u in around[max(0, i - 2):i]],
                "after": [visible(u.text) for u in around[i + 1:i + 3]]}
        tags[REFERENCE_NEIGHBOURS] = json.dumps(near, ensure_ascii=False)
    return replace(unit, tags=tags)


def _neighbourhood(context_state: ContextState | None, chunk: list[TranslationUnit]) -> list[TranslationUnit] | None:
    """Units to take reference-only neighbours from, or None when the context block already sends them."""
    document = list(getattr(context_state, "document_units", None) or [])
    if document and str(getattr(context_state, "mode", "")).casefold() in {"nearby", "smart", "full"}:
        return None  # the nearby-source context already lists the lines around a re-asked cue
    return document if document and {u.id for u in chunk} <= {u.id for u in document} else chunk


def _named_in(error: str, chunk: list[TranslationUnit]) -> set[str]:
    """IDs a validator message names; a batch-level reason goes only to those cues (or the first one)."""
    words = set(re.findall(r"[\w.-]+", error))
    named = {unit.id for unit in chunk if unit.id in words}
    return named or ({chunk[0].id} if chunk else set())


def _fragment_groups(chunk, flagged, mapping):
    """Only join consecutive, visibly linked fragments already in this editable batch."""
    from nyx_ai_translator.pipeline.output_guards import FRAGMENT_PADDING, visible

    def linked(a, b):
        if a.tags.get("__speaker__", "") != b.tags.get("__speaker__", ""):
            return False
        if not (a.id.isdecimal() and b.id.isdecimal() and int(b.id) == int(a.id) + 1):
            return False
        end, start = _time_seconds(a.tags.get("__end__")), _time_seconds(b.tags.get("__start__"))
        if end is not None and start is not None and not -0.1 <= start - end <= 2:
            return False
        dots = ("...", "…")
        return visible(a.text).endswith(dots) and visible(b.text).startswith(dots)

    start = 0
    for end in range(1, len(chunk) + 1):
        if end < len(chunk) and linked(chunk[end-1], chunk[end]):
            continue
        group = chunk[start:end]
        start = end
        if not 2 <= len(group) <= 6:
            continue
        if not any(FRAGMENT_PADDING in flagged.get(u.id, ()) for u in group):
            continue
        if all(u.id in mapping and not (set(flagged.get(u.id, ())) - {FRAGMENT_PADDING})
               and not u.tags.get("__verbatim__") and not u.tags.get("__effect__")
               and not u.tags.get("__leading__") and "<" not in u.text
               and u.tags.get("__style__", "").casefold() in
               {"", "default", "dialogue", "main", "internal", "flashback", "flashback italics", "normal"}
               for u in group):
            yield group


def _translate_chunk_adaptive(
    chunk: list[TranslationUnit],
    source_language: str,
    target_language: str,
    provider: str,
    cfg: dict[str, Any],
    progress: Callable[[str], None] | None = None,
    context_state: ContextState | None = None,
    usage: ProviderUsage | None = None,
    translate_chunk_func: Callable[..., dict[str, str]] | None = None,
    _asked_again: bool = False,
    _unicode_retried: bool = False,
    _targeted: bool = False,
    _split: bool = False,
) -> dict[str, str]:
    """Translate ``chunk`` with the Phase 24 retry ladder.

    A rejected batch is asked again once at the same size with the validator's exact reason, then
    split in halves down to single cues. A cue flagged by the output checks is re-asked once on its own
    (reason + reference-only neighbours); if it is still flagged Nyx fails closed: the source text is
    kept untranslated, the cue is reported, and nothing the provider said for it is saved. Only cues
    accepted on their first answer enter the earlier-translation history.
    A single word reduced to punctuation is a warning. Retry linked fragments
    as one editable group or retain the original draft for human review.
    """
    if translate_chunk_func is None:
        raise RuntimeError("scheduler translate_chunk callback not configured")
    from nyx_ai_translator.pipeline.output_guards import FRAGMENT_PADDING, batch_issues, cue_issues
    filtered = False

    def isolate(parts):
        budget = control.isolation.get() or (cfg.get("_runtime") or {}).get("isolation_budget") or control.IsolationBudget()
        token = control.isolation.set(budget)
        result = {}
        try:
            for part in parts:
                if part and budget.remaining:
                    try:
                        result.update(_translate_chunk_adaptive(
                            part, source_language, target_language, provider, cfg, progress=progress,
                            context_state=context_state, usage=usage, translate_chunk_func=translate_chunk_func,
                            _targeted=True, _asked_again=True, _split=True))
                        continue
                    except control.IsolationExhausted:
                        pass
                budget.blocked(u.id for u in part)
                for unit in part:
                    result.update(_unresolved(unit, usage, progress, "content isolation limit reached"))
        finally:
            control.isolation.reset(token)
        return result

    try:
        try:
            control.checkpoint()
            mapping = translate_chunk_func(
                chunk, source_language, target_language, provider, cfg,
                progress=progress, context_state=context_state, usage=usage,
            )
        except PartialTranslationError as partial:
            # The adapter has validated IDs and each survivor's protected text.
            # Reuse these results; the existing bounded missing-ID path repairs
            # only the remainder and reconstructs the original ordering.
            if progress and "output limit" in str(partial):
                progress("Reply reached the output limit; keeping validated cues")
            filtered = partial.blocked
            mapping = dict(partial.valid_mapping)
        accepted_text(mapping)
        expected = {unit.id for unit in chunk}
        extras = set(mapping) - expected
        if extras:
            raise ProviderValidationError("provider returned unexpected cue IDs")
        if not mapping and chunk:
            raise ProviderValidationError("provider returned no requested cue IDs")
    except ProviderError as exc:
        if _targeted and exc.category == "malformed-response":
            return {u.id: _unresolved(u, usage, progress, "malformed targeted reply")[u.id] for u in chunk}
        if exc.category == "blocked":
            if len(chunk) == 1:
                budget = control.isolation.get() or (cfg.get("_runtime") or {}).get("isolation_budget")
                if budget is not None:
                    budget.blocked([chunk[0].id])
                return _unresolved(chunk[0], usage, progress, "provider blocked this cue")
            if usage is not None:
                usage.record_validation_split()
            mid = len(chunk) // 2
            return isolate((chunk[:mid], chunk[mid:]))
        if exc.category != "request-size" or len(chunk) <= 1 or exc.reason == "single-text":
            raise
        mid = len(chunk) // 2
        if usage is not None:
            usage.record_validation_split()
        if progress:
            progress(f"Reducing batch of {len(chunk)} cues after a provider size rejection")
        result = {}
        for half in (chunk[:mid], chunk[mid:]):
            result.update(_translate_chunk_adaptive(
                half, source_language, target_language, provider, cfg,
                progress=progress, context_state=context_state, usage=usage,
                translate_chunk_func=translate_chunk_func, _targeted=_targeted, _asked_again=True))
        return result
    except ValueError as exc:
        if isinstance(exc, RequestBudgetError) and len(chunk) <= 1:
            raise
        if isinstance(exc, InvalidReplyUnicode) and len(chunk) == 1:
            if _unicode_retried:
                if _targeted:
                    return _unresolved(chunk[0], usage, progress, "invalid Unicode after retry")
                raise
            if usage is not None:
                usage.same_size_retry_count += 1
            return _translate_chunk_adaptive(
                chunk, source_language, target_language, provider, cfg, progress=progress,
                context_state=context_state, usage=usage, translate_chunk_func=translate_chunk_func,
                _asked_again=True, _unicode_retried=True, _targeted=_targeted,
            )
        if len(chunk) <= 1:
            from nyx_ai_translator.pipeline.sentence_style import plan as sentence_plan
            if chunk and (sentence_plan(chunk[0]) or any(
                marker in str(exc).lower()
                for marker in ("lost placeholder", "reordered placeholder", "invalid whole-cue reply")
            )):
                if usage is not None:
                    usage.record_protected_segment_fallback()
                try:
                    return translate_single_unit_segments(
                        chunk[0], source_language, target_language, provider, cfg,
                        progress=progress, context_state=context_state,
                        usage=usage, translate_chunk_func=translate_chunk_func,
                    )
                except RequestBudgetError:
                    raise
                except ProviderError as error:
                    if not _targeted or error.category != "malformed-response":
                        raise
                    return _unresolved(chunk[0], usage, progress, "malformed protected reply")
                except ValueError as error:
                    if isinstance(error, InvalidReplyUnicode) and not _targeted:
                        raise
                    return _unresolved(chunk[0], usage, progress, "protected recovery failed")
            if _targeted and chunk:
                reason = "reply reached the output limit" if isinstance(exc, OutputLimitError) else "targeted reply failed validation"
                return _unresolved(chunk[0], usage, progress, reason)
            raise
        if not _asked_again and not isinstance(exc, (OutputLimitError, RequestBudgetError)):
            # Phase 24 Gate 3 ladder: the same batch once more, with the validator's exact reason, before halving.
            if usage is not None:
                usage.same_size_retry_count += 1
            if progress:
                progress(f"asking again once for the same {len(chunk)} subtitle text units after: {exc}")
            around = _neighbourhood(context_state, chunk) if len(chunk) <= 3 else None
            named = _named_in(str(exc), chunk)
            return _translate_chunk_adaptive(
                [_retry_copy(unit, str(exc), around) if unit.id in named else unit for unit in chunk],
                source_language, target_language, provider, cfg, progress=progress, context_state=context_state,
                usage=usage, translate_chunk_func=translate_chunk_func, _asked_again=True,
                _targeted=_targeted,
            )
        mid = len(chunk) // 2
        if usage is not None:
            usage.record_validation_split()
        if progress:
            progress(f"splitting failed chunk of {len(chunk)} subtitle text units after provider/validation error: {exc}")
        result = {}
        for half in (chunk[:mid], chunk[mid:]):
            result.update(_translate_chunk_adaptive(
                half, source_language, target_language, provider, cfg, progress=progress,
                context_state=context_state, usage=usage, translate_chunk_func=translate_chunk_func,
                _asked_again=_asked_again or not isinstance(exc, RequestBudgetError), _targeted=_targeted, _split=True))
        return result

    metadata = mapping.content if (isinstance(mapping, MetadataReply) and set(mapping) == expected
                                   and not _split and not _asked_again and not _targeted) else None
    # A child failure must never re-enter the parent's batch retry ladder.
    flagged: dict[str, list[str]] = {}
    if len(chunk) > 1:
        # Phase 24 Gate 2: lines that slid, merged, or came back as chatter, errors or foreign letters
        # are asked again (never deleted); only accepted lines reach the context history and memory.
        flagged = batch_issues(
            [(unit.id, unit.text, mapping[unit.id]) for unit in chunk if unit.id in mapping],
            target_language,
        )
    elif chunk and chunk[0].id in mapping:
        unit = chunk[0]
        single_issues = cue_issues(unit.text, mapping[unit.id], target_language)
        if single_issues == [FRAGMENT_PADDING]:
            # No editable neighbour. A solo retry could duplicate its words.
            if progress:
                progress(f"Warning: cue {unit.id}: {FRAGMENT_PADDING}")
            return {unit.id: mapping[unit.id]}
        if single_issues:
            from nyx_ai_translator.pipeline.cue_evidence import REJECTED_ANSWER
            from nyx_ai_translator.pipeline.output_guards import SOFT_ISSUES
            if unit.tags.get(REJECTED_ANSWER) and set(single_issues) <= SOFT_ISSUES:
                # A small punctuation slip that survived its one retry: keep the translation (better than
                # showing the English line) and leave a visible QA warning for review.
                if progress:
                    progress(f"Warning: cue {unit.id}: {'; '.join(single_issues)} after one retry; "
                             "kept the translation for review")
                return {unit.id: mapping[unit.id]}
            if unit.tags.get(REJECTED_ANSWER):
                return _unresolved(unit, usage, progress, "; ".join(single_issues))
            if usage is not None:
                usage.output_guard_retry_cue_count += 1
            if progress:
                progress(f"output check: asking again for cue {unit.id} ({'; '.join(single_issues)})")
            return _translate_chunk_adaptive(
                [_retry_copy(unit, "; ".join(single_issues), _neighbourhood(context_state, chunk))],
                source_language, target_language, provider, cfg, progress=progress,
                context_state=context_state, usage=usage, translate_chunk_func=translate_chunk_func,
                _asked_again=True, _targeted=True,
            )
    fragment_ids = {uid for uid, issues in flagged.items() if issues == [FRAGMENT_PADDING]}
    touched = set(fragment_ids)
    if fragment_ids and not filtered and not _asked_again and normalize_provider_alias(provider) in ADAPTIVE_CONCURRENCY_PROVIDERS:
        for group in _fragment_groups(chunk, flagged, mapping):
            ids = {u.id for u in group}
            touched.update(ids)
            if usage is not None:
                usage.output_guard_retry_cue_count += len(group)
            if progress:
                progress("Reviewing connected fragments together: " + ", ".join(u.id for u in group))
            reason = "Restore the meaning across this group once. Keep meaningful text in each fragment."
            # One atomic attempt. A partial response must never replace only half a sentence.
            try:
                answer = translate_chunk_func(
                    [_retry_copy(u, reason, None) for u in group],
                    source_language, target_language, provider, cfg,
                    progress=progress, context_state=context_state, usage=usage,
                )
                accepted_text(answer)
            except RequestBudgetError:
                raise
            except ValueError:
                answer = {}
            if (set(answer) == ids and all(isinstance(v, str) and v.strip() for v in answer.values())
                    and not batch_issues([(u.id, u.text, answer[u.id]) for u in group], target_language)):
                mapping.update(answer)
                fragment_ids.difference_update(ids)
    for uid in touched:
        flagged.pop(uid, None)
    if fragment_ids and progress:
        progress(f"Warning: {FRAGMENT_PADDING}: {', '.join(sorted(fragment_ids))}")
    if flagged and _targeted:
        for unit in chunk:
            if unit.id in flagged:
                mapping.update(_unresolved(unit, usage, progress, "; ".join(flagged[unit.id])))
        flagged.clear()
    if flagged:
        for unit_id in flagged:
            mapping.pop(unit_id, None)
        if usage is not None:
            usage.output_guard_retry_cue_count += len(flagged)
        if progress:
            reasons = sorted({reason for found in flagged.values() for reason in found})
            progress(f"output check: asking again for {len(flagged)} cue(s) ({'; '.join(reasons)}): "
                     f"{', '.join(sorted(flagged))}")
    first_answer_ids = set(mapping) - touched
    missing_units = [unit for unit in chunk if unit.id not in mapping]
    if filtered and missing_units:
        mapping.update(isolate((missing_units,)))
    elif missing_units:
        if progress and len(missing_units) != len(flagged):
            progress(f"targeted retry: {len(missing_units)} missing cue ID(s): {', '.join(unit.id for unit in missing_units)}")
        around = _neighbourhood(context_state, chunk)
        retry_units = [
            _retry_copy(unit, "; ".join(flagged.get(unit.id) or ["missing from your answer"]), around)
            for unit in missing_units
        ]
        if flagged and len(retry_units) > 1:
            repaired = {}
            for retry_unit in retry_units:
                repaired.update(_translate_chunk_adaptive(
                    [retry_unit], source_language, target_language, provider, cfg, progress=progress,
                    context_state=context_state, usage=usage, translate_chunk_func=translate_chunk_func,
                    _asked_again=True, _targeted=True))
        else:
            repaired = _translate_chunk_adaptive(
                retry_units, source_language, target_language, provider, cfg,
                progress=progress, context_state=context_state, usage=usage,
                translate_chunk_func=translate_chunk_func, _asked_again=True, _targeted=True,
            )
        mapping = {**mapping, **repaired}
    mapping = {
        unit.id: refine_arabic_media_translation(unit.text, mapping[unit.id], target_language)
        for unit in chunk
    }
    if not _targeted and not _asked_again:
        accepted = [unit for unit in chunk if unit.id in first_answer_ids]
        _record_context_pair(context_state, accepted, mapping)
        if context_state and metadata and accepted:
            context_state.accept_metadata(metadata, accepted, accepted={u.id: mapping[u.id] for u in accepted})
    return mapping

def estimate_actual_comparison(estimate: dict[str, Any], usage: dict[str, Any]) -> dict[str, Any]:
    estimated_input = estimate.get("estimated_input_tokens")
    estimated_output = estimate.get("estimated_output_tokens")
    actual_input = reported_metric(usage, "prompt_tokens")
    actual_output = reported_metric(usage, "completion_tokens")
    return {
        **({"estimate_basis": estimate["estimate_basis"]} if "estimate_basis" in estimate else {}),
        "estimated_input_tokens": estimated_input,
        "actual_input_tokens": actual_input,
        "input_token_delta": actual_input - estimated_input if isinstance(actual_input, int) and isinstance(estimated_input, int) else None,
        "estimated_output_tokens": estimated_output,
        "actual_output_tokens": actual_output,
        "output_token_delta": actual_output - estimated_output if isinstance(actual_output, int) and isinstance(estimated_output, int) else None,
        "estimated_cost": estimate.get("estimated_cost"),
        "actual_cost": reported_metric(usage, "cost"),
    }
