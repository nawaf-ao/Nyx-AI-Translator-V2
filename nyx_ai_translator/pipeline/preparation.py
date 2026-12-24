"""Local input preparation shared by translation and offline estimates."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, NamedTuple

from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline import sentence_style
from nyx_ai_translator.pipeline.checkpoint import (
    RetiredCheckpoint, checkpoint_path_for, provider_model_name, resume_slot,
)
from nyx_ai_translator.pipeline.context import ContextState, context_state_from_config
from nyx_ai_translator.pipeline.memory import TranslationMemory, context_fingerprint as tm_context_fingerprint, deduplicate_units, normalize_memory_text
from nyx_ai_translator.pipeline.profiles import (
    configured_profile, profile_generation_enforced,
    with_arabic_gender_mode, with_character_name_rule,
)
from nyx_ai_translator.pipeline.qa import (
    FORBIDDEN_CONTROL_RE, RTL_INLINE_STYLE_CLEANUP_MODES, strip_rtl_inline_style_placeholders, target_is_arabic,
)
from nyx_ai_translator.pipeline.quality import REFINED_PATH_MODES, quality_settings
from nyx_ai_translator.pipeline.review_progress import ReviewProgress
from nyx_ai_translator.pipeline.source_language import resolve_source_language
from nyx_ai_translator.providers.routing import normalize_provider_alias
from nyx_ai_translator.subtitles.credits import dialogue_document, export_credit


def inline_style_mode(cfg):
    mode = str((cfg.get("general") or {}).get("rtl_inline_style_cleanup", "remove")).strip().casefold()
    if mode not in RTL_INLINE_STYLE_CLEANUP_MODES:
        raise ValueError(f"Unsupported RTL inline style cleanup mode: {mode}")
    return mode


def prepare_source(doc, cfg, target, *, shared=False, preview=False, progress=None, trace=None):
    """Apply the target policy before mutating units or deriving context, plans and QA."""
    from nyx_ai_translator.subtitles.emphasis import prepare_document
    from nyx_ai_translator.subtitles.speaker_context import apply_speaker_context

    prepared = prepare_document(dialogue_document(doc, translating=True), target, inline_style_mode(cfg))
    if shared and prepared is doc:
        prepared = copy.deepcopy(doc)
    if preview and (cfg.get("_runtime") or {}).get("ocr_unresolved"):
        prepared.units[:] = [unit for unit in prepared.units if unit.original_text.strip()]
    clean_source(prepared, progress, trace)
    speaker_count = apply_speaker_context(prepared, (cfg.get("general") or {}).get("confirmed_srt_speakers", ""))
    if speaker_count and progress:
        progress(f"Moved confirmed speaker labels to context in {speaker_count} SRT cue(s)")
    return prepared


def request_units_for(units, target_language, provider, cfg):
    request_units = units
    rtl_cleanup = inline_style_mode(cfg)
    if target_is_arabic(target_language) and rtl_cleanup == "emphasis":
        # Do not ask a provider to preserve controls that Nyx intentionally
        # removes for RTL output. Requiring those placeholders first made one
        # dropped italic span capable of aborting an otherwise valid cue. Line
        # breaks and every non-emphasis structural control remain protected.
        request_units = []
        for unit in units:
            request_unit = copy.deepcopy(unit)
            request_unit.text = strip_rtl_inline_style_placeholders(
                unit, unit.text, target_language, rtl_cleanup,
            )
            request_units.append(request_unit)
    plans = {u.id:p for u in request_units if (p:=sentence_style.plan(u))}
    if plans:
        prompt_route = profile_generation_enforced(provider)
        prepared = [sentence_style.plain_unit(u, plans[u.id], prompt_route)
                    if u.id in plans else u for u in request_units]
    else:
        prepared = request_units
    return request_units, plans, prepared


def clean_source(doc, progress=None, trace=None):
    from nyx_ai_translator.pipeline.output_guards import strip_source_controls
    controls_removed = 0
    for unit in doc.units:
        sentence_style.expose_leading_span(unit)
        # Phase 24 Gate 6: bidi overrides/isolates and zero-width spaces in the SOURCE are never sent
        # (they can hide or reorder text); ZWJ/ZWNJ stay because Persian and Indic scripts need them.
        cleaned = strip_source_controls(unit.text)
        if cleaned != unit.text and cleaned.strip():
            unit.text = cleaned
            controls_removed += 1
    if trace is not None and controls_removed:
        trace["source_controls_removed_cues"] = controls_removed
    if progress and controls_removed:
        progress(f"Removed invisible direction/zero-width controls from {controls_removed} source cue(s) before sending")


def configure_target(doc, path, provider, cfg, source_language, target_language, *,
                     metadata_language=None, progress=None, trace=None, preview=False):
    from nyx_ai_translator.core import source_language_from_filename

    if ".ocr." in path.name.casefold():
        from nyx_ai_translator.media.folder_sources import is_ocr_review
        if is_ocr_review(path) and any(not u.original_text.strip() for u in doc.units):
            raise ValueError("Fill blank OCR cues in the review copy before translation.")
    general = cfg.get("general") or {}
    visible, note = export_credit(general)
    if visible and "_credit_contributor" not in general:
        if not isinstance(note, str) or "\n" in note.strip() or "\r" in note.strip() or FORBIDDEN_CONTROL_RE.search(note):
            raise ValueError("translator credit must be a single line of text")
        note.encode("utf-8")
    filename_language = source_language_from_filename(path)
    source_resolution = resolve_source_language(
        source_language, doc.units,
        metadata_language=metadata_language or filename_language,
    )
    target_profile = configured_profile(general, target_language)
    requested_arabic_gender_mode = str(general.get("arabic_gender_mode", "off")).strip().casefold()
    normalized_source = normalize_language(source_resolution.provider_source).casefold()
    gender_mode_applicable = (
        target_profile.name == "arabic-media"
        and normalized_source.split("-")[0] == "en"
        and not source_resolution.mixed
        and profile_generation_enforced(provider)
    )
    if not gender_mode_applicable and target_profile.arabic_gender_mode != "off":
        target_profile = with_arabic_gender_mode(target_profile, "off")
    name_mode = cfg["general"].get("character_name_style", "auto")
    if name_mode == "auto":
        # Owner default (2026-12-11): names in parentheses for every target language.
        name_mode = "model-parentheses" if profile_generation_enforced(provider) else "off"
    model_names = name_mode in {"model-quotes", "model-parentheses"}
    if not preview and model_names and not all(profile_generation_enforced(p) for p in
                               (provider, *(cfg["general"].get("fallback_providers") or []))):
        raise ValueError("Model name formatting requires a prompt-capable provider and fallback routes; use script formatting otherwise.")
    target_profile = with_character_name_rule(target_profile, name_mode)
    mode = inline_style_mode(cfg)
    # Only legacy Arabic cleanup runs after parsing. All other policies now
    # use the prepared document as the structural reference, including retries.
    rtl_inline_style_cleanup = "emphasis" if mode == "emphasis" and target_is_arabic(target_language) else "off"
    if (
        progress
        and requested_arabic_gender_mode != "off"
        and not gender_mode_applicable
    ):
        progress(
            "Arabic gender handling is not used for this route; it applies only "
            "to English-to-Arabic prompt-capable providers."
        )
    run_cfg = dict(cfg)
    run_cfg["general"] = dict(cfg.get("general") or {})
    run_cfg["general"]["rtl_inline_style_cleanup"] = mode
    run_cfg["_runtime"] = dict(cfg.get("_runtime") or {})
    if mode in {"remove", "automatic"}:
        # Bind the contract to the effective cue payload, independently of the
        # original input digest. Never hash randomized literal placeholders.
        payload = json.dumps([(u.id, u.original_text) for u in doc.units], ensure_ascii=False)
        run_cfg["_runtime"]["inline_style_revision"] = "v1:" + hashlib.sha256(payload.encode()).hexdigest()
    run_cfg["_runtime"]["target_profile"] = target_profile
    if not preview:
        from nyx_ai_translator.pipeline.control import IsolationBudget
        run_cfg["_runtime"]["isolation_budget"] = IsolationBudget()
        run_cfg["_runtime"]["gemini_recovery"] = {}
    if run_cfg["general"].get("fallback_providers"):
        run_cfg["_runtime"]["fallback_events"] = []
        if trace is not None:
            trace["provider_fallback_events"] = run_cfg["_runtime"]["fallback_events"]
    quality = quality_settings(str(run_cfg["general"].get("default_quality", "balanced")))
    explicit_quality = set(run_cfg["_runtime"].get("explicit_quality_controls") or [])
    if "batch_token_budget" not in explicit_quality:
        run_cfg["general"]["batch_token_budget"] = quality.batch_token_budget
    if "context_memory" not in explicit_quality:
        preset_context = quality.context_memory
        if quality.name == "balanced" and not profile_generation_enforced(provider):
            # No prompt carries context for Free/DeepL/auto; keep their parallel speed.
            preset_context = "none"
        run_cfg["general"]["context_memory"] = preset_context
    if "qa_mode" not in explicit_quality:
        run_cfg["general"]["qa_mode"] = quality.qa_mode
    return run_cfg, source_resolution, quality, name_mode, rtl_inline_style_cleanup, requested_arabic_gender_mode, gender_mode_applicable


def _parser_revision_needed(doc):
    """Only invalidate progress when the old parser could see different dialogue."""
    if any(u.tags.get("__ass_suffix__") and "," in u.original_text for u in doc.units):
        return True
    if not any(re.search(r"[\v\f\x1c-\x1e\x85\u2028\u2029]", line) for line in doc.original_lines):
        return False
    if doc.format != "ass":
        return True
    # Old splitlines() could even reveal a Dialogue: inside a comment. Reuse the
    # ASS parser on this rare path, ignoring line numbers and literal-token nonces.
    from nyx_ai_translator.subtitles.ass import parse_ass
    old_lines = (part for line in doc.original_lines for part in line.splitlines())
    previous = parse_ass("\n".join(old_lines), doc.input_ext)

    def records(document):
        return [(u.tags["__ass_prefix__"], u.original_text, u.tags["__ass_suffix__"]) for u in document.units]

    return records(previous) != records(doc)


def prepare_context(doc, path, output_base, provider, run_cfg, source_resolution, target_language,
                    name_mode, *, context_state=None, progress=None,
                    trace=None, preview=False, input_sha256=""):
    normalized_source = normalize_language(source_resolution.provider_source).casefold()
    model_names = name_mode in {"model-quotes", "model-parentheses"}
    from nyx_ai_translator.pipeline.glossary import read_glossary, select_glossary, skipped_notice
    glossary_path = run_cfg["general"].get("glossary")
    diagnostics: dict[str, int] = {}
    selected = select_glossary(read_glossary(glossary_path), normalized_source, target_language, diagnostics)
    if diagnostics:
        if trace is not None:
            trace.update(diagnostics)
        if progress:
            progress(skipped_notice(diagnostics["glossary_pair_skipped"]))
    series_info: dict[str, Any] | None = None
    if bool(run_cfg["general"].get("series_memory")):
        # Phase 24 Gate 4: one show's cast, approved glossary and translation memory, reused across episodes.
        from nyx_ai_translator.projects.series import load_series
        show = str(run_cfg["general"].get("show_name") or "").strip()
        if not show:
            raise ValueError("Series memory needs a show/media name (--show-name).")
        series_info = load_series(show, source=normalized_source, target=target_language)
        if not str(run_cfg["general"].get("translation_memory") or "").strip():
            run_cfg["general"]["translation_memory"] = series_info["memory_path"]
    if context_state is None:
        context_state = context_state_from_config(run_cfg, selected=selected)
    context_mode = str(run_cfg["general"].get("context_memory", "none")).lower()
    from nyx_ai_translator.pipeline.direct_context import bind_deepl_neighbors
    bind_deepl_neighbors(doc, normalize_provider_alias(provider), context_mode)
    if context_state is None and context_mode != "none":
        context_state = ContextState(
            context_token_budget=int(run_cfg["general"].get("context_token_budget", 800)),
            translation_style=str(run_cfg["general"].get("translation_style", "natural")),
            mode=context_mode,
        )
    if series_info and series_info["glossary"]:
        if context_state is None:
            context_state = ContextState(context_token_budget=int(run_cfg["general"].get("context_token_budget", 800)),
                                         mode=context_mode)
        else:
            context_state = copy.deepcopy(context_state)
        context_state.glossary = {**series_info["glossary"], **context_state.glossary}
    if bool(run_cfg["general"].get("nfo_context")):
        from nyx_ai_translator.pipeline.nfo import find_nfo, nfo_context
        nfo = nfo_context(find_nfo(Path(output_base or path)))
        if nfo is not None:
            if context_state is None:
                context_state = ContextState(
                    context_token_budget=int(run_cfg["general"].get("context_token_budget", 800)),
                    translation_style=str(run_cfg["general"].get("translation_style", "natural")),
                    mode=context_mode,
                )
            context_state.user_context = "\n\n".join(p for p in (context_state.user_context, nfo[0]) if p)
            context_state.media_metadata_fields = nfo[1]
        if trace is not None:
            trace["nfo_context"] = {"found": nfo is not None, "fields": list(nfo[1]) if nfo else []}
    if context_state is not None:
        context_state.mode = context_mode
        context_state.document_units = list(doc.units)
    context_fingerprint = context_state.fingerprint() if context_state is not None else ""
    if _parser_revision_needed(doc):
        context_fingerprint += ":physical-lines-v1"
    context_fingerprint += doc.interpretation
    styled_ids = {u.id for u in doc.units if sentence_style.plan(u)}
    layouts: dict[str, set[tuple[str, ...]]] = {}
    run_cfg["_runtime"]["sentence_layouts"] = layouts
    if styled_ids:
        context_fingerprint += ":" + sentence_style.VERSION
    from nyx_ai_translator.pipeline.cue_evidence import reply_allowed
    if (context_mode in {"smart", "nearby", "full"} and reply_allowed(normalized_source, target_language)
            and not source_resolution.mixed and profile_generation_enforced(provider)):
        from nyx_ai_translator.pipeline.listener import TAG, listener_evidence
        evidence = listener_evidence(doc.units, normalized_source, target_language)
        for unit in doc.units:
            if unit.id in evidence:
                unit.tags[TAG] = json.dumps(evidence[unit.id], ensure_ascii=False, sort_keys=True)
        if evidence:
            context_fingerprint += ":source-reply-v1"
    if any("__deepl_context__" in u.tags for u in doc.units):
        context_fingerprint += ":deepl-nearby-v1"
    from nyx_ai_translator.pipeline.scene_terms import bind_scene_terms
    project_path = run_cfg["general"].get("project_path")
    job_cast_file = str(run_cfg["general"].get("cast_file") or "").strip()
    job_cast_rows = run_cfg["general"].get("cast") or []
    cast_sheet: dict[str, Any] = {"cast": []}
    if project_path or job_cast_file or job_cast_rows or (series_info and series_info["cast"]["cast"]):
        from nyx_ai_translator.projects.cast import (
            SCENE_TAG, SCENE_WINDOW, SCENE_WINDOW_OPT_IN, TAG, bind_cast, load_cast_file, merge_sheets,
            normalize_sheet, read_sheet,
        )
        from nyx_ai_translator.projects.store import ProjectStore
        job_sheet = merge_sheets(load_cast_file(job_cast_file) if job_cast_file else None,
                                 normalize_sheet(job_cast_rows)[0] if job_cast_rows else None)
        if not preview and series_info and job_sheet["cast"]:
            from nyx_ai_translator.projects.series import save_cast
            series_info["cast"] = save_cast(series_info["show_name"], job_sheet)
            if progress:
                progress(f"Series memory: cast saved for {series_info['show_name']} ({len(series_info['cast']['cast'])} people)")
        cast_sheet = merge_sheets(
            series_info["cast"] if series_info else None,
            read_sheet(ProjectStore.open(Path(project_path), preview=preview)) if project_path else None,
            job_sheet,
        )
        cast_key = bind_cast(doc.units, cast_sheet, normalize_language(target_language),
                             profile_generation_enforced(provider),
                             scene_window=SCENE_WINDOW_OPT_IN if run_cfg["general"].get("cast_scene_list") else SCENE_WINDOW)
        if cast_key:
            context_fingerprint += ":cast:" + cast_key
        if cast_sheet["cast"]:
            matched = sum(TAG in u.tags for u in doc.units)
            scene = sum(SCENE_TAG in u.tags for u in doc.units)
            if trace is not None:
                trace["project_cast"] = {"matched_cues": matched, "scene_cues": scene, "people": len(cast_sheet["cast"]),
                                         "prompt_capable": profile_generation_enforced(provider)}
            if progress:
                progress(f"Cast sheet: {len(cast_sheet['cast'])} people; named in {matched} cue(s), "
                         f"scene list for {scene} cue(s); nothing sent for other cues.")
    scene_diagnostics: dict[str, Any] = {}
    from nyx_ai_translator.subtitles.character_names import MARKS, approved_pairs
    if name_mode != "off" and not model_names and name_mode not in MARKS:
        raise ValueError("Unknown character name style")
    name_pairs = (approved_pairs(cast_sheet, context_state.glossary if context_state else {},
                                 glossary_path, normalized_source, target_language, selected=selected)
                  if name_mode in MARKS or name_mode == "model-parentheses" else {})
    scene_key = bind_scene_terms(doc, glossary_path, path, normalize_language(target_language), selected=selected,
                                 diagnostics=scene_diagnostics, input_sha256=input_sha256)
    if scene_diagnostics:
        if trace is not None:
            trace["scene_term_scope"] = scene_diagnostics
        if progress:
            progress(f"Skipped {scene_diagnostics['other_source_revision']} approved term scope(s) for a different source file or revision.")
    if scene_key:
        context_fingerprint += ":scene:" + scene_key
        if progress:
            count = sum("__scene_terms__" in u.tags for u in doc.units)
            progress(f"Approved scene terms matched {count} cue(s); only prompt-capable routes receive them")
    return context_state, context_fingerprint, styled_ids, name_pairs


def alignment_requests(doc, styled_ids, quality, provider, rtl_inline_style_cleanup):
    style_requests: list[TranslationUnit] = []
    style_metadata: dict[str, tuple[str, str, str]] = {}
    if (
        quality.name in REFINED_PATH_MODES
        and profile_generation_enforced(provider)
        and rtl_inline_style_cleanup == "off"
    ):
        for unit in doc.units:
            if unit.id in styled_ids:
                continue  # sentence-first already aligns emphasis in context
            for span_index, match in enumerate(
                re.finditer(r"(<TAG_\d+>)([^<>]+?)(<TAG_\d+>)", unit.text),
                start=1,
            ):
                request_id = f"style-{unit.id}-{span_index}"
                source_span = match.group(2).strip()
                if source_span:
                    style_requests.append(TranslationUnit(request_id, source_span, source_span))
                    style_metadata[request_id] = (unit.id, match.group(1), match.group(3))
    return style_requests, style_metadata


class PendingWork(NamedTuple):
    units: list[TranslationUnit]
    translations: dict[str, str]
    aliases: dict[str, str]
    protected: set[str]
    memory_hits: int
    checkpoint_path: Path
    checkpoint_hits: int
    review_progress: ReviewProgress
    memory_counts: dict[str, int]
    memory_context: Callable[[int], str]
    batches: list[list[TranslationUnit]]
    plan: list[dict[str, Any]]

    @property
    def review_passes(self) -> int:
        return len(self.review_progress.outcomes)


def _remaining_batches(batches, plan, translations):
    """Remove completed cues within original batches without joining across holes."""
    from nyx_ai_translator.pipeline.batch_plan import cue_tokens

    if not translations:
        return batches, plan
    remaining = []
    rows = []
    for i, batch in enumerate(batches):
        pending = [unit for unit in batch if unit.id not in translations]
        if not pending:
            continue
        remaining.append(pending)
        if plan:
            row = plan[i]
            row.update(first_id=pending[0].id, last_id=pending[-1].id, cues=len(pending))
            if "estimated_cue_tokens" in row:
                row["estimated_cue_tokens"] = sum(map(cue_tokens, pending))
            rows.append(row)
    return remaining, rows


def progress_metadata(context, values, unresolved, budget):
    kept = list(dict.fromkeys(uid for uid in unresolved if uid in values))
    metadata = context.metadata_snapshot(values, kept) if context else {}
    if kept:
        metadata["unresolved_cue_ids"] = kept
        if blocked := [uid for uid in kept if uid in budget.blocked_ids]:
            metadata["blocked_cue_ids"] = blocked
    return metadata


def pending_work(doc, path, target_language, provider, run_cfg, effective_source_language,
                 context_state, context_fingerprint, contract_fingerprint, name_mode, styled_ids, *,
                 resume=False, checkpoint_dir=None, progress=None, preview=False, unresolved=None, input_sha256="", trace=None) -> PendingWork:
    """Apply compatible progress and approved memory before choosing representative cues."""
    model_names = name_mode in {"model-quotes", "model-parentheses"}
    review_progress = ReviewProgress()
    checkpoint_path = checkpoint_path_for(path, checkpoint_dir, target_language)
    translations: dict[str, str] = {}
    restored: set[str] = set()
    metadata = {}
    if resume:
        preferred = checkpoint_path
        cue_ids = {u.id for u in doc.units}
        try:
            checkpoint_path, state = resume_slot(
                path, checkpoint_dir, preferred, effective_source_language, target_language, provider,
                context_fingerprint, provider_model_name(provider, run_cfg), contract_fingerprint,
                input_sha256=input_sha256, cue_ids=cue_ids, cfg=run_cfg)
            if (run_cfg.get("_runtime") or {}).get("fresh_translation"):
                state = {}
            review_progress = ReviewProgress.restore(state, cue_ids, run_cfg)
        except RetiredCheckpoint as exc:
            if not preview:
                raise
            # Show the cost of an explicit restart, including approved memory,
            # without restoring a single previous automated answer or budget.
            run_cfg["_runtime"].update(resume_blocked=True, checkpoint_notice=str(exc))
            state = {}
        if not state and not run_cfg["_runtime"].get("resume_blocked") and (
                checkpoint_path != preferred or os.path.lexists(checkpoint_path_for(path, checkpoint_dir))):
            notice = ("Previous checkpoint is incompatible with this route or input. "
                      "Preserved it and started fresh. New translation requests may incur charges.")
            if progress:
                progress(notice)
            if preview:
                run_cfg["_runtime"]["checkpoint_notice"] = (
                    "SubNyx will keep incompatible progress separately. New translation requests may incur charges.")
            elif trace is not None:
                trace["checkpoint_notice"] = notice
        translations.update(state.get("translations", {}))
        # A fresh parse gives literal placeholder-like text a new random nonce.
        # Rebind only a complete ordered set from one compatible saved cue.
        for unit in doc.units:
            if unit.id not in translations or "<NYX_LITERAL_" not in unit.text:
                continue
            keys = [k for k in unit.tags if k.startswith("<NYX_LITERAL_")]
            value = translations[unit.id]
            markers = re.findall(r"<NYX_LITERAL_([0-9a-f]{32})_(\d+)>", value)
            if (keys and len({nonce for nonce, _ in markers}) == 1
                    and [i for _, i in markers] == [str(i + 1) for i in range(len(keys))]):
                for key, (nonce, index) in zip(keys, markers):
                    value = value.replace(f"<NYX_LITERAL_{nonce}_{index}>", key)
                translations[unit.id] = value
        metadata = state.get("context_metadata", {})
        kept = metadata.get("unresolved_cue_ids", [])
        if isinstance(kept, list):
            restored = {key for key in kept if isinstance(key, str) and key in translations}
            blocked = metadata.get("blocked_cue_ids", [])
            if not preview and isinstance(blocked, list):
                run_cfg["_runtime"]["isolation_budget"].blocked(uid for uid in blocked if isinstance(uid, str) and uid in restored)
            ordered = [u.id for u in doc.units if u.id in restored]
            if unresolved is not None:
                unresolved.extend(ordered)
            if restored and progress:
                progress("Previously unresolved cues kept for review: " + ", ".join(ordered))
        # Only a compatible checkpoint can reach here (layout version in fingerprint).
        for uid in styled_ids & translations.keys():
            sentence_style.remember(run_cfg, uid, translations[uid])
        if context_state:
            context_state.restore_metadata(metadata, doc.units)
        if progress and translations:
            progress(f"Resuming from checkpoint: {checkpoint_path} ({len(translations)} completed unit(s))")
    saved = translations.copy()
    checkpoint_hits = len(saved)
    approved_memory_ids: set[str] = set()
    memory_path = str(run_cfg["general"].get("translation_memory") or "").strip()
    memory_counts_before: dict[str, int] = {}
    factory_names = model_names and run_cfg["general"].get("character_name_style", "auto") == "auto"

    def memory_context(index, *, legacy=False):
        key = tm_context_fingerprint(doc.units, index)
        if doc.units[index].id in styled_ids:
            key += ":" + sentence_style.VERSION
        if not legacy and len(doc.units) > 1:
            if index == 0:
                key += ":next"
            elif index == len(doc.units) - 1:
                key += ":previous"
        return key + ":" + name_mode if model_names else key

    if memory_path and (not preview or Path(memory_path).is_file()):
        pair = effective_source_language, normalize_language(target_language)
        last = len(doc.units) - 1
        with TranslationMemory(Path(memory_path), read_only=preview, batch_writes=not preview) as memory:
            for index, unit in enumerate(doc.units):
                if "__verbatim__" in unit.tags or unit.id in restored:
                    continue
                fresh = unit.id not in saved
                factory = factory_names and unit.id not in styled_ids
                key = memory_context(index)
                entry = memory.lookup(unit.text, *pair, key, count_use=fresh,
                                      fallback=key.removesuffix(":" + name_mode) if factory else None)
                if entry is None and last and index in (0, last):
                    # Old edges didn't encode the side of their only neighbour. Never
                    # guess which edge a single indistinguishable approval belonged to.
                    other = last - index
                    legacy_key = memory_context(index, legacy=True)
                    if (normalize_memory_text(unit.text) != normalize_memory_text(doc.units[other].text)
                            or legacy_key != memory_context(other, legacy=True)):
                        entry = memory.lookup(unit.text, *pair, legacy_key, count_use=fresh,
                                              fallback=legacy_key.removesuffix(":" + name_mode) if factory else None)
                if entry is not None:
                    from nyx_ai_translator.pipeline.output_guards import leftover_marker
                    if leftover_marker(unit.text, entry.target_text):
                        entry = None  # a saved line with a leaked marker is translated again, never reused
                if entry is not None and (fresh or entry.target_text == saved[unit.id]):
                    translations[unit.id] = entry.target_text
                    if unit.id in styled_ids:
                        sentence_style.remember(run_cfg, unit.id, entry.target_text)
                    approved_memory_ids.add(unit.id)
            if not preview:
                memory_counts_before = memory.status_counts()
    verbatim = {u.id for u in doc.units if "__verbatim__" in u.tags}
    translations.update(dict.fromkeys(verbatim, ""))
    representatives, aliases = deduplicate_units(doc.units, excluded=approved_memory_ids | verbatim)
    aliases = {uid: rep for uid, rep in aliases.items() if uid not in translations}
    from nyx_ai_translator.pipeline.scheduler import request_batches
    plan: list[dict[str, Any]] = []
    batches = request_batches(representatives, run_cfg, plan=plan if preview else None)
    # Route Nearby work as a scheduler batch when authorized backups may need it.
    # DeepL still sends one form per native context. Preview lists those forms.
    batch_backup = run_cfg["general"].get("fallback_providers") and any(
        "__deepl_context__" in u.tags for u in representatives)
    if provider == "deepl" and (preview or not batch_backup):
        from nyx_ai_translator.providers.backends import deepl_groups
        groups, rows = [], []
        for index, batch in enumerate(batches):
            _, _, prepared = request_units_for(batch, target_language, provider, run_cfg)
            offset = 0
            for group, _ in deepl_groups(prepared, effective_source_language, target_language, run_cfg):
                groups.append(batch[offset:offset + len(group)])
                offset += len(group)
                if plan:
                    row = dict(plan[index], first_id=group[0].id, last_id=group[-1].id, cues=len(group))
                    if len(group) != len(batch):
                        row["reason"] = "DeepL context or form limit"
                        row.pop("estimated_cue_tokens", None)
                    rows.append(row)
        batches, plan = groups, rows
    if saved and context_state and context_state.mode.casefold() in {"smart", "full"}:
        valid = context_state.restore_history(metadata.get("history"), batches, saved, restored)
        if not valid and any(u.id not in translations for u in representatives):
            notice = "SubNyx can resume saved translations, but earlier translated history is unavailable."
            if progress:
                progress(notice)
            if preview:
                run_cfg["_runtime"]["history_notice"] = notice
    batches, plan = _remaining_batches(batches, plan, translations)
    units = [unit for batch in batches for unit in batch]
    return PendingWork(units, translations, aliases, approved_memory_ids, len(approved_memory_ids - saved.keys()),
                       checkpoint_path, checkpoint_hits, review_progress, memory_counts_before, memory_context,
                       batches, plan)
