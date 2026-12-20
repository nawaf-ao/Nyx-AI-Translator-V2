"""Content-free disclosure of what one translation route may transmit."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Iterable
from urllib.parse import urlsplit

from nyx_ai_translator.models import TranslationUnit
from nyx_ai_translator.pipeline.best_review import best_review_scope, full_review_mode
from nyx_ai_translator.pipeline.context import ContextState
from nyx_ai_translator.pipeline.cue_evidence import DEEPL_CONTEXT, hint_counts
from nyx_ai_translator.providers.capabilities import provider_capabilities
from nyx_ai_translator.providers.routing import resolve_provider


@dataclass(frozen=True)
class PrivacyReceipt:
    provider: str
    destination: str
    network_transfer: bool
    subtitle_text_units: int
    subtitle_characters: int
    sends_cue_ids: bool
    sends_protected_format_tokens: bool
    context_characters: int
    glossary_terms: int
    includes_show_name: bool
    includes_prior_translation_context: bool
    additional_glossary_analysis_call: bool
    fallback_providers: tuple[str, ...]
    remains_local: tuple[str, ...]
    content_retained_in_receipt: bool = False
    reviewer_provider: str = ""
    reviewer_destination: str = ""
    speaker_context_cues: int = 0
    scene_term_cues: int = 0
    cast_cues: int = 0
    reply_evidence_cues: int = 0
    cast_facts_sent: tuple[str, ...] = ()
    media_metadata_fields: tuple[str, ...] = ()

    fallback_destinations: tuple[str, ...] = ()
    full_review_destination: str = ""
    scope: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result.update(result.pop("scope"))
        if not self.fallback_destinations:
            result.pop("fallback_destinations")
        if not self.full_review_destination:
            result.pop("full_review_destination")
        return result

    def summary(self) -> str:
        transfer = (
            f"{self.subtitle_text_units} dialogue unit(s), "
            f"{self.subtitle_characters} character(s)"
        )
        additions: list[str] = []
        if self.context_characters:
            additions.append(f"{self.context_characters} context characters")
        if self.glossary_terms:
            additions.append(f"{self.glossary_terms} glossary term(s)")
        if self.includes_show_name:
            additions.append("show/media name")
        if self.speaker_context_cues:
            additions.append(f"speaker metadata for {self.speaker_context_cues} cue(s)")
        if self.scene_term_cues:
            additions.append(f"scene terminology for {self.scene_term_cues} cue(s)")
        if self.cast_cues:
            additions.append(f"approved cast hints for {self.cast_cues} cue(s)")
        if self.cast_facts_sent:
            additions.append(f"cast names and genders ({', '.join(self.cast_facts_sent)})")
        if self.media_metadata_fields:
            additions.append(f"media details from a local .nfo ({', '.join(self.media_metadata_fields)})")
        if self.reply_evidence_cues:
            additions.append(f"source titles and reply context for {self.reply_evidence_cues} cue(s)")
        extra = f"; plus {', '.join(additions)}" if additions else ""
        review = (f" Optional review may send suspicious cues and nearby source context to {self.reviewer_destination}."
            if self.reviewer_destination else "")
        if self.full_review_destination:
            review += f" Full review may send every source and translated cue to {self.full_review_destination}."
        if self.fallback_destinations:
            review += f" Fallbacks may send dialogue to {', '.join(self.fallback_destinations)}."
        if self.additional_glossary_analysis_call:
            review += " AI glossary analysis can use the whole source."
        if self.scope.get("shortening_candidate_cues"):
            review += " Shortening may send drafts, including reused translations."
        if self.scope.get("alignment_spans"):
            review += f" Alignment may send {self.scope['alignment_spans']} source spans."
        if self.scope.get("may_send_drafts"):
            review += " Repairs may include drafts and nearby dialogue."
        if self.scope.get("authentication_providers"):
            review += " Configured keys authenticate requests to the selected services."
        if "this computer" in self.destination:
            where = "Translation runs on this computer."
        else:
            where = f"Translation may send dialogue to {self.destination}."
        return f"{where} First pass: {transfer}{extra}." + review


def _cast_facts(units: list[TranslationUnit]) -> tuple[str, ...]:
    """What cast facts prompts carry (Phase 24 Gate 4), as counts only: receipts never retain names."""
    import json

    from nyx_ai_translator.pipeline.cue_evidence import CAST
    from nyx_ai_translator.projects.cast import SCENE_TAG
    people: dict[str, str] = {}
    notes: set[str] = set()
    for unit in units:
        hint = json.loads(unit.tags.get(CAST.tag) or "{}")
        for person in [*hint.get("named_people", []),
                       *([hint["speaker_only_not_addressee"]] if hint.get("speaker_only_not_addressee") else [])]:
            name, gender = (person.get("name"), person.get("gender")) if isinstance(person, dict) else person
            people[str(name)] = str(gender)
        for entry in json.loads(unit.tags.get(SCENE_TAG) or "[]"):
            people[entry["name"]] = entry["gender"]
            if entry.get("note"):
                notes.add(entry["name"])
    counts: dict[str, int] = {}
    for gender in people.values():
        counts[gender] = counts.get(gender, 0) + 1
    facts = [f"{gender}: {count}" for gender, count in sorted(counts.items())]
    return tuple(facts + ([f"notes: {len(notes)}"] if notes else []))


def _destination(canonical: str, cfg: dict[str, Any]) -> tuple[str, bool]:
    provider_cfg = (cfg.get("providers") or {}).get(canonical) or {}
    endpoint = str(
        provider_cfg.get("base_url") or provider_cfg.get("endpoint") or ""
    ).strip()
    try:
        endpoint_host = (urlsplit(endpoint).hostname or "").casefold()
    except ValueError:
        endpoint_host = ""
    loopback_endpoint = endpoint_host in {"127.0.0.1", "localhost", "::1"}
    # The picker category is not a transport guarantee. A LAN/NAS or hosted
    # inference server still receives subtitle text outside this computer.
    local = (canonical == "argos" and not endpoint) or (
        canonical in {"argos", "ollama", "libretranslate", "custom_openai"}
        and loopback_endpoint
    )
    if canonical in {"openrouter", "openai", "deepl", "azure"} and loopback_endpoint:
        return f"{canonical} on this computer", False
    if local:
        return "this computer", False
    remote_destinations = {
        "free": "Google Translate (unofficial), with MyMemory as a conditional fallback",
        "agent_assisted": "the connected agent session",
        "google_free": "Google Translate",
        "mymemory": "MyMemory",
        "libretranslate": "the configured LibreTranslate server",
        "ollama": "the configured Ollama server",
        "argos": "the configured Argos server",
        "openrouter": "OpenRouter",
        "openai": "OpenAI",
        "custom_openai": "the configured OpenAI-compatible server",
        "gemini": "Google Gemini",
        "deepl": "DeepL",
        "google_cloud": "Google Cloud Translation",
        "azure": "Microsoft Azure Translator",
    }
    return remote_destinations.get(canonical, canonical), True


def _uses_key(provider: str, cfg: dict[str, Any]) -> bool:
    auth = provider_capabilities(provider).authentication
    return auth == "api-key" or (
        auth == "optional-api-key" and bool(cfg.get("providers", {}).get(provider, {}).get("api_key"))
    )


def build_privacy_receipt(
    provider: str,
    units: Iterable[TranslationUnit],
    cfg: dict[str, Any],
    context_state: ContextState | None = None,
    *, all_units: list[TranslationUnit] | None = None, target_language: str = "",
    alignment_spans: int = 0, memory_hits: int = 0, checkpoint_hits: int = 0,
    duplicate_count: int = 0, pending_files: int = 0,
) -> PrivacyReceipt:
    canonical = resolve_provider(provider, cfg)
    unit_list = list(units)
    general = cfg.get("general") or {}
    reviewer = str(general.get("review_provider") or "").strip()
    if not reviewer and general.get("review_model"):
        reviewer = canonical
    review_destination, review_network = (
        _destination(resolve_provider(reviewer, cfg), cfg) if reviewer else ("", False)
    )
    full = full_review_mode(cfg, str(general.get("default_quality") or ""))
    fallbacks = tuple(
        resolve_provider(str(item), cfg)
        for item in (general.get("fallback_providers") or [])
        if str(item).strip()
    )

    def translation_destination(name: str) -> tuple[str, bool]:
        label, remote = _destination(name, cfg)
        if name == "gemini" and (cfg.get("providers") or {}).get(name, {}).get("allow_model_fallback", True) is True:
            label += " (HTTP 404 may trigger model discovery and substitution)"
        return label, remote

    backups = [translation_destination(name) for name in fallbacks]
    destination, primary_network = translation_destination(canonical)
    full_destination, full_network = _destination("openrouter", cfg) if full else ("", False)
    network = primary_network or review_network or full_network or any(remote for _, remote in backups)
    routes = [canonical, *fallbacks]
    if reviewer:
        routes.append(resolve_provider(reviewer, cfg))
    supports_prompt_context = any(provider_capabilities(name).supports_prompt_context for name in routes)
    prompt_context = context_state is not None and supports_prompt_context
    if full:
        routes.append("openrouter")
    if not network:
        destination = "this computer only"
    has_tokens = any(
        "<TAG_" in unit.text
        or "<ASS_BREAK_" in unit.text
        or "<INLINE_TAG_" in unit.text
        for unit in unit_list
    )
    # Same hint registry as the prompt: a hint the model receives is disclosed here.
    counts = hint_counts(unit_list) if supports_prompt_context else {}
    scope: dict[str, Any] = {}
    if all_units is not None:
        from nyx_ai_translator.pipeline.qa import target_is_arabic
        from nyx_ai_translator.pipeline.quality import REFINED_PATH_MODES

        from nyx_ai_translator.pipeline.style_profile import presentation_kind

        total = len(all_units)
        glossary = general.get("glossary_analysis") == "ai"
        shorten = bool(general.get("shorten_long_dialogue")) and target_is_arabic(target_language) and canonical != "free"
        review = bool(reviewer or general.get("review_model") or general.get("default_quality") in REFINED_PATH_MODES)
        mode = context_state.mode if prompt_context and context_state else "none"
        if canonical == "deepl" and any(u.tags.get(DEEPL_CONTEXT.tag) for u in unit_list):
            mode = "nearby"
        scope = {
            "source_cues": total, "memory_hits": memory_hits, "checkpoint_hits": checkpoint_hits,
            "duplicate_cues": duplicate_count, "pending_files": pending_files,
            "glossary_analysis_cues": total if glossary else 0,
            "full_review_cues": total if full else 0,
            "glossary_destination": destination if glossary else "",
            "review_scope": best_review_scope(cfg) if full else "",
            "primary_network_transfer": primary_network,
            "shortening_candidate_cues": sum(presentation_kind(u) == "dialogue" for u in all_units) if shorten else 0,
            "alignment_spans": alignment_spans,
            "may_send_drafts": bool(full or shorten or supports_prompt_context),
            "may_send_neighbors": mode != "none" or review or bool(full) or supports_prompt_context,
            "context_mode": mode,
            "context_token_budget": context_state.context_token_budget if prompt_context and context_state else 0,
            "may_send_prior_pairs": mode in {"smart", "full"},
            "may_send_scene_summaries": bool(prompt_context and general.get("rolling_summary")),
            "may_send_term_proposals": bool(prompt_context and general.get("term_proposals")),
            "conditional_repairs": True,
            "review_cue_limit": int(general.get("review_max_cues") or 0),
            "authentication_providers": tuple(dict.fromkeys(
                name for name in routes if _uses_key(name, cfg))),
        }
        if (cfg.get("_runtime") or {}).get("ocr_input"):
            scope["ocr_download_authorized"] = bool((cfg.get("ocr") or {}).get("allow_download"))
    return PrivacyReceipt(
        provider=canonical,
        reviewer_provider=reviewer,
        reviewer_destination=review_destination,
        full_review_destination=full_destination, scope=scope,
        fallback_destinations=tuple(label for label, _ in backups),
        destination=destination,
        network_transfer=network,
        subtitle_text_units=len(unit_list),
        subtitle_characters=sum(len(unit.text) for unit in unit_list),
        sends_cue_ids=supports_prompt_context or bool(full),
        sends_protected_format_tokens=has_tokens,
        context_characters=(
            sum(len(u.tags.get(DEEPL_CONTEXT.tag, "")) for u in unit_list) if canonical == "deepl"
            else len(context_state.user_context) if prompt_context and context_state else 0
        ),
        glossary_terms=(
            len(context_state.glossary) if prompt_context and context_state else 0
        ),
        includes_show_name=bool(
            prompt_context and context_state and context_state.show_name
        ),
        speaker_context_cues=counts.get("speaker_context_cues", 0),
        scene_term_cues=counts.get("scene_term_cues", 0),
        cast_cues=counts.get("cast_cues", 0),
        reply_evidence_cues=counts.get("reply_evidence_cues", 0),
        cast_facts_sent=_cast_facts(unit_list) if supports_prompt_context else (),
        media_metadata_fields=(tuple(getattr(context_state, "media_metadata_fields", ()))
                               if prompt_context and context_state else ()),
        includes_prior_translation_context=bool(
            prompt_context and context_state and context_state.previous_pairs
        ),
        additional_glossary_analysis_call=(
            str(general.get("glossary_analysis") or "off") == "ai"
        ),
        fallback_providers=fallbacks,
        remains_local=(
            "media/video bytes",
            "full filesystem paths",
            "cue timestamps",
            "subtitle indices and event shells",
            "ASS/SSA style definitions and positioning fields",
        ),
    )


def combine_receipts(receipts: list[dict[str, Any]], pending_files: int) -> dict[str, Any]:
    """Combine independent input files for one target without retaining content."""
    result = dict(receipts[0], pending_files=pending_files)
    planned = [row["planned_context"] for row in receipts if "planned_context" in row]
    if planned:
        result["planned_context"] = {key: sum(row[key] for row in planned) for key in planned[0]}
    for key in ("source_cues", "subtitle_text_units", "subtitle_characters", "context_characters",
                "speaker_context_cues", "scene_term_cues", "cast_cues", "reply_evidence_cues",
                "memory_hits", "checkpoint_hits", "duplicate_cues", "full_review_cues",
                "glossary_analysis_cues", "shortening_candidate_cues", "alignment_spans",
                "matched_glossary_terms", "glossary_pair_skipped", "translation_batches"):
        if any(key in row for row in receipts):
            result[key] = sum(row.get(key, 0) for row in receipts)
    for key in ("sends_protected_format_tokens", "includes_prior_translation_context", "network_transfer",
                "includes_show_name", "may_send_neighbors", "may_send_prior_pairs"):
        result[key] = any(row[key] for row in receipts)
    result["media_metadata_fields"] = tuple(dict.fromkeys(f for row in receipts for f in row["media_metadata_fields"]))
    result["cast_facts_sent"] = tuple(f for row in receipts for f in row["cast_facts_sent"])
    return result
