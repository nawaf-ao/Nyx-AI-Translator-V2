#!/usr/bin/env python3
"""SubNyx preserves subtitle structure during AI translation.

Single-file v1 CLI. It extracts only subtitle text, translates that text, then
rebuilds the original subtitle timing/style shell.
"""
from __future__ import annotations

import argparse
import copy
import getpass
import hashlib
import importlib.util
import json
import logging
import os
import platform
import re
import shutil
import stat
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import warnings
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import replace as dataclass_replace
from functools import partial
from itertools import count
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence


def _prepend_bundled_windows_tools() -> None:
    """Expose tools installed beside Nyx without changing the user's PATH."""
    if os.name != "nt":
        return
    try:
        install_root = Path(sys.executable).resolve().parents[2]
    except (IndexError, OSError):
        return
    tool_dirs = [
        install_root / "tools" / "ffmpeg",
        install_root / "tools" / "mkvtoolnix",
    ]
    available = [str(path) for path in tool_dirs if path.is_dir()]
    if not available:
        return
    current = os.environ.get("PATH", "")
    os.environ["PATH"] = os.pathsep.join(available + ([current] if current else []))


_prepend_bundled_windows_tools()

from nyx_ai_translator.models import (
    ProviderError as PackageProviderError,
    ProviderUsage as PackageProviderUsage,
    RequestBudgetError,
    BatchResult,
    failure_category,
    SubtitleDocument,
    SubtitleTrack,
    TrackScore,
    TrackSelection,
    TranslationUnit,
    ValidationResult,
)
from nyx_ai_translator.agent.exchange import (
    AGENT_BATCH_PUBLIC_CONTEXT_CHARACTERS, AgentExchangeCancelled, AgentExchangePending,
    AgentTranslationExchange, bounded_cue_notes,
)
from nyx_ai_translator.ocr.config import OcrSettings
from nyx_ai_translator.languages import LANGUAGE_ALIASES, LANG_CODE_RE, normalize_language
from nyx_ai_translator.providers import backends as provider_backends
from nyx_ai_translator.providers import free as free_providers
from nyx_ai_translator.providers import http as provider_http
from nyx_ai_translator.providers import protocol as provider_protocol
from nyx_ai_translator.providers import routing as provider_routing
from nyx_ai_translator.providers import capabilities as provider_capability_registry
from nyx_ai_translator.providers import discovery as provider_discovery
from nyx_ai_translator.providers.fallback import route_with_fallback
from nyx_ai_translator.providers.glossary_analysis import analyze_glossary_with_provider
from nyx_ai_translator.pipeline.batch_plan import (
    ESTIMATE_OUTPUT_TOKENS_PER_CUE, ESTIMATE_PROMPT_OVERHEAD_TOKENS, estimate_translation, estimate_paths,
    preflight_resume_targets, report_comparison, runtime_estimate,
)
from nyx_ai_translator.pipeline.checkpoint import (
    RETIRED_NOTICE, affected_resume, checkpoint_path_for, compatible_checkpoint,
    file_sha256, load_checkpoint, resume_slot,
    provider_model_name, save_checkpoint, translation_contract_fingerprint,
)
from nyx_ai_translator.pipeline.context import ContextState, context_state_from_config
from nyx_ai_translator.pipeline.source_language import (
    SourceLanguageResolution,
    resolve_source_language,
)
from nyx_ai_translator.pipeline.profiles import (
    ARABIC_GENDER_MODES,
    TargetProfile,
    profile_generation_enforced,
    configured_profile,
    with_character_name_rule,
)
from nyx_ai_translator.pipeline.qa import (
    RTL_TARGET_LANGUAGES, finalize_output, target_texts,
    ProfessionalQaIssue,
    add_translator_note_to_output, arabic_ambiguous_gender_issue,
    NYX_TRANSLATION_METADATA,
    arabic_bound_morphology_issue_ids, arabic_letter_ratio,
    ass_required_tag_values,
    evaluate_multilingual_qa,
    free_translation_leftover_score, refine_arabic_media_translation,
    normalize_rtl_terminal_punctuation, stabilize_rtl_bidi_presentation,
    RTL_INLINE_STYLE_CLEANUP_MODES,
    strip_rtl_ass_inline_emphasis,
    strip_rtl_inline_style_placeholders,
    align_protected_style_translation,
    professional_subtitle_qa,
    semantic_media_quality_issues, suspicious_english_leftovers,
    target_is_arabic, unit_review_severity, unit_time_bounds,
    validate_output, write_review_csv,
)
from nyx_ai_translator.pipeline import preparation, quality as pipeline_quality, qa as pipeline_qa, scheduler as pipeline_scheduler
from nyx_ai_translator.pipeline.control import JobStopped as PipelineJobStopped, checkpoint as job_boundary
from nyx_ai_translator.pipeline.memory import TranslationMemory, context_fingerprint as tm_context_fingerprint, deduplicate_units
from nyx_ai_translator.pipeline.cue_evidence import (
    REVIEW_ADDRESS,
    REVIEW_ARABIC_GENDER,
    reply_evidence_by_id,
    retry_unit,
)
from nyx_ai_translator.pipeline.glossary import analyze_glossary_local, job_candidates
from nyx_ai_translator.pipeline.best_review import (
    full_review_mode, keep_review_source, require_best_review_route, run_full_review,
)
from nyx_ai_translator.pipeline.quality import REFINED_PATH_MODES, quality_settings, selective_review_candidates
from nyx_ai_translator.pipeline.readability import (
    reflow_translations,
    resolve_readability_profile,
    configured_line_width,
)
from nyx_ai_translator.pipeline.privacy import build_privacy_receipt
from nyx_ai_translator.pipeline.work_progress import AcceptedWork
from nyx_ai_translator.pipeline.review_policy import METADATA_PROVIDERS, review_policy
from nyx_ai_translator.pipeline.output_modes import bilingual_translations, normalize_targets
from nyx_ai_translator.media import extract as media_extract
from nyx_ai_translator.media import probe as media_probe
from nyx_ai_translator.media.folder_sources import VIDEO_EXTENSIONS, EpisodePlan, FolderIndex, content_language, plan_episode_sources
from nyx_ai_translator.media import tools as media_tools
from nyx_ai_translator.reports.artifacts import batch_report_data, write_batch_reports
from nyx_ai_translator.reports.manifest import BatchManifest
from nyx_ai_translator.reports.review_server import ReviewSession, serve_review
from nyx_ai_translator.storage import abandoned, ownership, publication, recovery, removal
from nyx_ai_translator.ocr.managed import settings as managed_ocr_settings
from nyx_ai_translator.security import (
    SENSITIVE_CONFIG_KEYS, collect_secret_values, is_sensitive_key,
    redact_text, redact_value,
)
from nyx_ai_translator.diagnostics import (
    activate_diagnostic_context,
    configure_diagnostics,
    default_log_directory,
    new_run_id,
    configured_paths as configured_diagnostic_paths,
    configuration_error as diagnostics_configuration_error,
    diagnostic_paths,
    export_support_bundle,
    record_event,
    record_exception,
    support_bundle_preview,
)
from nyx_ai_translator import credentials as credential_store
from nyx_ai_translator.subtitles import credits
from nyx_ai_translator.subtitles.credits import DEFAULT_TRANSLATOR_NOTE, LEGACY_DEFAULT_TRANSLATOR_NOTES
from nyx_ai_translator.subtitles import (
    ass_text_is_vector_drawing, parse_ass, parse_ass_dialogue_parts, parse_ass_dialogue_text,
    parse_ass_event_format, parse_srt, parse_srt_timestamp, parse_subtitle_text, parse_vtt,
    protect_ass_tags, rebuild_subtitle, restore_tags, srt_time_to_vtt, vtt_time_to_srt,
    checked_document, subtitle_preflight,
)
from nyx_ai_translator.subtitle_encoding import (
    SubtitleEncodingError,
    SubtitleEncodingUncertain, menu_translation,
    read_subtitle_text, reading_config,
)

# Existing profiles and automation depend on this identifier.
APP_NAME = "Nyx-AI-Translator"
DISPLAY_NAME = "SubNyx — AI Subtitle Translator"
VERSION = "0.22.0"
RECOMMENDED_OPENROUTER_MODEL = "openai/gpt-6-luna"
SUPPORTED_SUBTITLES = {".srt", ".ass", ".ssa", ".vtt", ".webvtt"}
IMAGE_SUBTITLE_EXTENSIONS = {".sup"}
FILENAME_SUBTITLE_MARKERS = {"sdh", "cc", "hi", "forced", "force", "hearing", "hearingimpaired"}
ASS_TAG_RE = re.compile(r"\{[^{}]*\}")
ASS_CONTROL_RE = re.compile(r"\\[Nnh]")


class BatchControlSignal(PipelineJobStopped):
    """Control-flow signal that folder jobs must not downgrade to a file failure."""


def estimate_file(
    path: Path,
    input_price: float | None = None,
    output_price: float | None = None,
    input_encoding: str | None = None,
    *,
    quality: str | None = None,
    batch_token_budget: int | None = None,
    cfg: dict[str, Any] | None = None,
    provider: str = "auto", source_language: str = "auto", targets: tuple[str, ...] = (),
    resume: bool = False, checkpoint_dir: Path | None = None, media_path: Path | None = None,
    metadata_language: str | None = None,
) -> dict[str, Any]:
    return estimate_paths(
        [path], cfg or default_config(), provider, source_language, targets or ("ar",),
        input_price=input_price, output_price=output_price, input_encoding=input_encoding,
        quality=quality, batch_token_budget=batch_token_budget, resume=resume, checkpoint_dir=checkpoint_dir,
        media_path=media_path, metadata_language=metadata_language,
    )


@dataclass(frozen=True)
class PreparedEstimateInput:
    path: Path
    origin: str
    input_encoding: str
    workspace: Path | None = None
    language: str | None = None
    ocr_unresolved: int = 0


def _collect_workspace(work: ownership.Workspace) -> removal.Outcome:
    return removal.collect(work.id, work.plan.root, work.category, work.operation)


@contextmanager
def _private_workspace(stage: str) -> Iterator[Path]:
    """Lease from before selection until the last reader releases its input."""
    import secrets

    operation = secrets.token_hex(16)
    path = Path(tempfile.gettempdir()).resolve() / f"nyx-{stage}-{operation}"
    work = ownership.Workspace(path, "preparation", operation)
    try:
        with ownership.producing_in(work):
            yield path
    finally:
        work.close()
        for delay in (0.0, 0.05, 0.15):
            if delay:
                time.sleep(delay)
            try:
                if ownership.binding(path) != work.plan.parents:
                    break
                if _collect_workspace(work).status == "ok":
                    break
            except FileNotFoundError:
                break
            except (OSError, ValueError):
                continue
        else:
            record_event(
                "pipeline", f"{stage}.cleanup.failed", stage=stage,
                status="warning", level=logging.WARNING,
            )


@contextmanager
def prepare_estimate_input(
    input_path: Path,
    cfg: dict[str, Any],
    *,
    source_language: str = "auto",
    track_choice: str = "auto",
    preferred_languages: list[str] | None = None,
    progress: Callable[[str], None] | None = None,
) -> Iterator[PreparedEstimateInput]:
    """The caller must consume derived text before leaving this scope."""
    suffix = input_path.suffix.casefold()
    if suffix in SUPPORTED_SUBTITLES:
        override = str((cfg.get("general") or {}).get("input_encoding") or "auto")
        yield PreparedEstimateInput(input_path, "external", override)
        return
    if suffix not in IMAGE_SUBTITLE_EXTENSIONS and suffix not in VIDEO_EXTENSIONS:
        raise ValueError(f"Unsupported input file for estimation: {input_path}")

    # Own track-selection samples, extraction and OCR output together. Never
    # infer ownership from an extension, an output filename or a cache hit.
    with _private_workspace("estimate") as workspace:
        ocr = cfg.get("ocr") or {}
        if suffix in IMAGE_SUBTITLE_EXTENSIONS:
            if not ocr.get("enabled"):
                raise RuntimeError(
                    "needs-ocr: estimating an external PGS/SUP subtitle requires Standard SubNyx OCR; "
                    "enable OCR and identify the visible image language"
                )
            if str(ocr.get("language") or "auto").casefold() in {"", "auto", "und", "unknown"}:
                raise RuntimeError(
                    "External image subtitles have no reliable language metadata; identify the visible "
                    "OCR language before estimating or translating"
                )
            selected = SubtitleTrack(
                global_index=0, subtitle_ordinal=0, matroska_track_id=None,
                codec="hdmv_pgs_subtitle", language="und", title="External PGS/SUP",
            )
            extracted = input_path
        else:
            ensure_embedded_dependencies(offer_install=False)
            tracks = ffprobe_subtitle_tracks(input_path)
            if not tracks:
                raise ValueError("No embedded subtitle tracks found")
            selected = media_extract.choose_track(
                input_path, tracks, workspace, source_language, track_choice, preferred_languages,
                auto_select_subtitle_track, progress=progress,
            )
            if selected.kind == "image":
                _require_pgs(selected, ocr)
            extracted, encoding = media_extract.prepare_track(extract_embedded_subtitle, input_path, selected, workspace, cfg)
            if selected.kind == "text":
                # Extraction can preserve legacy bytes. Detect the track's own
                # encoding, independent of the external subtitle override.
                yield PreparedEstimateInput(extracted, "embedded", encoding, workspace, getattr(selected, "language", None))
                return

        from nyx_ai_translator.ocr.pipeline import run_native_pgs_ocr

        if progress:
            progress("Preparing local OCR text for estimation")
        # The normal OCR progress callback advertises a retained SRT. This
        # estimate has no such artifact, including when restoring from cache.
        result = run_native_pgs_ocr(extracted, workspace / input_path.name, selected,
                                    managed_ocr_settings(ocr, cfg, config_dir()))
        yield PreparedEstimateInput(result.artifacts["source_srt"], "ocr", "utf-8-sig", workspace,
                                    getattr(selected, "language", None), getattr(result, "unresolved_count", 0))


def _require_pgs(selected: SubtitleTrack, ocr: dict) -> None:
    if not media_probe.usable(selected):
        raise RuntimeError(f"Unsupported embedded subtitle codec: {selected.codec[:64]}. "
                           "Standard SubNyx currently supports PGS/SUP; DVD/VobSub remains deferred.")
    if not ocr.get("enabled"):
        raise RuntimeError(needs_ocr_message(selected))


def needs_ocr_message(track: SubtitleTrack) -> str:
    return (
        f"needs-ocr: selected subtitle is image-based (codec={track.codec}, language={track.language}, "
        f"{track.display_identifiers()}). Standard SubNyx OCR is optional; rerun with --ocr and confirm the "
        f"source image language using --ocr-language (for example: --ocr-language English)."
    )



# --------------------------- config ---------------------------------------

CONFIG_SCHEMA_VERSION = 2


class FutureConfigVersionError(ValueError):
    """A newer Nyx config must not be silently downgraded."""


def config_dir() -> Path:
    if platform.system().lower() == "windows":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / APP_NAME
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "nyx-ai-translator"


def config_path() -> Path:
    return config_dir() / "config.json"


def config_backup_path(path: Path | None = None) -> Path:
    selected = path or config_path()
    return selected.with_name(selected.name + ".bak")


def default_config() -> dict[str, Any]:
    return {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "general": {
            "default_provider": "free",
            "default_quality": "balanced",
            "default_source_language": "auto",
            "default_target_language": "ar",
            "input_encoding": "auto",
            "default_review_csv": False,
            "default_review_html": False,
            "default_report_json": True,
            "default_artifact_directory": "",
            "overwrite_existing": False,
            "add_translator_note": True,
            "character_name_style": "auto",
            "translator_note_text": DEFAULT_TRANSLATOR_NOTE,
            "parallel": 1,
            "episode_workers": 2,
            "request_interval": 0.0,
            "context_memory": "none",
            "target_profile": "auto",
            "arabic_gender_mode": "off",
            "rtl_inline_style_cleanup": "remove",
            "confirmed_srt_speakers": "",
            "context": "",
            "context_file": "",
            "glossary": "",
            "show_name": "",
            "cast_file": "",
            "cast": [],
            "series_memory": False,
            "translation_style": "natural",
            "domain_pack": "none",
            "context_token_budget": 800,
            "price_input_per_million": None,
            "price_output_per_million": None,
            "preserve_format": True,
            "qa_mode": "normal",
            "readability_profile": "auto",
            "readability_config": {},
            "reflow_target": False,
            "style_profile": "off",
            "rtl_ass_auto_direction": True,
            "formality": "default",
            "nfo_context": False,
            "cast_scene_list": False,
            "shorten_long_dialogue": False,
            "full_review": False,
            "best_review_model": "",
            "scene_aware_batching": True,
            "batch_token_budget": 900,
            "scene_hard_gap_seconds": 2.0,
            "fallback_providers": [],
            "translation_memory": "",
            "glossary_analysis": "off",
            "bilingual_output": False,
        },
        "ocr": OcrSettings().as_dict(),
        "projects": {"recent": []},
        "providers": {
            "free": {"enabled": True, "provider": "nyx-free-http", "fallback_provider": "mymemory"},
            "agent_assisted": {"enabled": True},
            "openrouter": {"enabled": False, "api_key": "", "credential_mode": "system", "model": RECOMMENDED_OPENROUTER_MODEL, "base_url": "https://openrouter.ai/api/v1"},
            "openai": {"enabled": False, "api_key": "", "credential_mode": "system", "model": "gpt-4o-mini", "base_url": "https://api.openai.com/v1"},
            "gemini": {"enabled": False, "api_key": "", "credential_mode": "system", "model": "gemini-flash-lite-latest"},
            "deepl": {"enabled": False, "api_key": "", "credential_mode": "system", "endpoint": "https://api-free.deepl.com/v2/translate"},
            "google_cloud": {"enabled": False, "api_key": "", "credential_mode": "system"},
            "azure": {"enabled": False, "api_key": "", "credential_mode": "system", "endpoint": "", "region": ""},
            "libretranslate": {"enabled": False, "api_key": "", "credential_mode": "system", "base_url": "http://localhost:5000"},
            "argos": {"enabled": True, "base_url": ""},
            "ollama": {"enabled": False, "base_url": "http://localhost:11434", "model": "qwen2.5:3b"},
            "custom_openai": {"enabled": False, "api_key": "", "credential_mode": "system", "base_url": "", "model": ""},
        },
    }


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_readability_config(value: str) -> dict[str, Any]:
    """Load a small numeric readability object from JSON text or a JSON file."""
    raw = value.strip()
    candidate = Path(raw).expanduser()
    if candidate.suffix.casefold() == ".json" or candidate.exists():
        if not candidate.is_file():
            raise ValueError(f"Readability config file not found: {candidate}")
        if candidate.stat().st_size > 64 * 1024:
            raise ValueError("Readability config must be 64 KB or smaller")
        raw = candidate.read_text(encoding="utf-8-sig")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid readability JSON: {exc.msg}") from exc
    if not isinstance(payload, dict):
        raise ValueError("Readability config must be a JSON object")
    # Resolution performs bounded numeric/type validation.
    resolve_readability_profile("und", "custom", payload)
    return payload


# Only output preferences may inherit a true default after a type error.
# A malformed permission (especially allow_download) never grants consent.
_OUTPUT_SWITCHES = frozenset({
    "general.preserve_format", "general.rtl_ass_auto_direction",
    "general.add_translator_note", "general.default_report_json",
    "general.scene_aware_batching", "ocr.keep_intermediate",
})


def _validate_settings(data: dict[str, Any], *, stored: bool) -> list[str]:
    """Reject bad transfers or apply safe in-memory fallbacks to a loaded file."""
    defaults = default_config()
    affected: list[str] = []

    def check_switch(section: str, values: dict, key: str) -> None:
        if key in values and type(values[key]) is not bool:
            name = f"{section}.{key}"
            if not stored:
                raise ValueError(f"{name} must be a boolean")
            affected.append(name)
            values[key] = defaults[section][key] if name in _OUTPUT_SWITCHES else False

    for section in ("general", "ocr"):
        values = data.get(section, {})
        if not isinstance(values, dict):
            if not stored:
                raise ValueError(f"{section} settings must be an object")
            affected.append(section)
            data[section] = defaults[section]
            if section == "ocr":
                data[section]["allow_download"] = False
            continue
        switches = {key for key, value in defaults[section].items() if type(value) is bool}
        if section == "general":
            switches.update({"reviewer_consent", "rolling_summary", "term_proposals"})
        for key in sorted(switches.intersection(values)):
            check_switch(section, values, key)
    providers = data.get("providers", {})
    if not isinstance(providers, dict):
        if not stored:
            raise ValueError("providers must be an object")
        affected.append("providers")
        data["providers"] = defaults["providers"]
        for settings in data["providers"].values():
            settings["enabled"] = False
    else:
        for provider, settings in providers.items():
            # Do not reflect arbitrary keys from an imported document.
            label = provider if provider in defaults["providers"] or provider in {"google_free", "mymemory"} else "*"
            if not isinstance(settings, dict):
                if not stored:
                    raise ValueError(f"providers.{label} must be an object")
                affected.append(f"providers.{label}")
                providers[provider] = {**defaults["providers"].get(provider, {}), "enabled": False}
                continue
            check_switch(f"providers.{label}", settings, "enabled")
    ocr = data.get("ocr", {})
    for key, reason in OcrSettings.field_errors(ocr).items():
        if not stored:
            raise ValueError(f"ocr.{key} {reason}")
        affected.append(f"ocr.{key}")
        # Non-image jobs also read these fields. Keep them usable, but do
        # not authorize OCR at a substituted location or with changed limits.
        ocr[key] = defaults["ocr"][key]
        ocr.update(enabled=False, allow_download=False, install_confirmed=False)
    return affected


def _validated_saved_config(path: Path) -> tuple[dict[str, Any], int]:
    saved = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(saved, dict):
        raise TypeError("the top-level JSON value must be an object")
    try:
        version = int(saved.get("schema_version", 1))
    except (TypeError, ValueError) as exc:
        raise TypeError("schema_version must be an integer") from exc
    if version > CONFIG_SCHEMA_VERSION:
        raise FutureConfigVersionError(
            f"configuration schema {version} is newer than supported "
            f"schema {CONFIG_SCHEMA_VERSION}"
        )
    if version < 1:
        raise TypeError("configuration schema must be at least 1")
    migrated = copy.deepcopy(saved)
    migrated.pop("_runtime", None)  # Runtime diagnostics never come from disk.
    if isinstance(migrated.get("general"), dict):
        migrated["general"].pop("_credit_contributor", None)
        migrated["general"].pop("contributor_opt_in", None)
    if version < CONFIG_SCHEMA_VERSION:
        migrated["schema_version"] = CONFIG_SCHEMA_VERSION
    return migrated, version


def _stored_defaults() -> dict[str, Any]:
    # Keep missing credits absent during schema, backup and vault migrations.
    cfg = default_config()
    del cfg["general"]["translator_note_text"]
    return cfg


def load_config() -> dict[str, Any]:
    p = config_path()
    cfg = _stored_defaults()
    if p.exists():
        try:
            saved, source_version = _validated_saved_config(p)
            cfg = deep_merge(cfg, saved)
            try:
                migrated, names = credential_store.migrate_plaintext_credentials(
                    cfg, saved
                )
                if names:
                    cfg = deep_merge(_stored_defaults(), migrated)
                    _save_config_pair(p, cfg)
                    cfg.setdefault("_runtime", {})["credential_migration"] = {
                        "providers": list(names),
                        "status": "migrated-to-system-vault",
                    }
                elif source_version != CONFIG_SCHEMA_VERSION:
                    _write_config_payload(p, cfg)
            except credential_store.CredentialStoreError as exc:
                cfg.setdefault("_runtime", {})["credential_warning"] = str(exc)
        except FutureConfigVersionError as exc:
            message = (
                f"SubNyx refused newer configuration at {p}: {exc}. "
                "Upgrade SubNyx or restore a compatible configuration manually."
            )
            cfg.setdefault("_runtime", {})["config_warning"] = message
            cfg["_runtime"]["config_status"] = "future-version-refused"
            warnings.warn(message, RuntimeWarning, stacklevel=2)
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError) as exc:
            backup = config_backup_path(p)
            try:
                recovered, _source_version = _validated_saved_config(backup)
                cfg = deep_merge(_stored_defaults(), recovered)
                _save_config_pair(p, cfg)
                message = (
                    f"SubNyx recovered invalid configuration at {p} from "
                    f"the last atomic backup."
                )
                cfg.setdefault("_runtime", {})["config_warning"] = message
                cfg["_runtime"]["config_status"] = "recovered-from-backup"
            except (
                OSError,
                UnicodeError,
                json.JSONDecodeError,
                TypeError,
                FutureConfigVersionError, credential_store.CredentialStoreError,
            ):
                message = f"SubNyx ignored invalid configuration at {p}: {exc}"
                cfg.setdefault("_runtime", {})["config_warning"] = message
                cfg["_runtime"]["config_status"] = "invalid-no-recovery"
            warnings.warn(message, RuntimeWarning, stacklevel=2)
    # Keep raw settings through automatic version, backup and vault migrations.
    # Subsequent GUI loads must still see the warning until settings are saved.
    affected = _validate_settings(cfg, stored=True)
    _resolve_saved_credit(cfg)
    migrated_defaults = provider_routing.migrate_automatic_default(cfg)
    if affected or migrated_defaults:
        message = "Invalid saved settings. Affected permissions disabled. " if affected else ""
        if migrated_defaults:
            message += "Legacy Automatic default uses free online without saved backups. "
        affected.extend(migrated_defaults)
        message += "Review before saving: " + ", ".join(affected)
        cfg.setdefault("_runtime", {}).update(settings_warning=message, settings_warning_keys=affected)
        warnings.warn(message, RuntimeWarning, stacklevel=2)
    credential_warnings = credential_store.hydrate_credentials(cfg)
    if credential_warnings:
        cfg.setdefault("_runtime", {})["credential_warning"] = "; ".join(
            dict.fromkeys(credential_warnings)
        )
    apply_env_overrides(cfg)
    return cfg


def _resolve_saved_credit(cfg: dict[str, Any]) -> None:
    general = cfg["general"]
    if "translator_note_text" not in general:
        general["translator_note_text"] = DEFAULT_TRANSLATOR_NOTE
        return
    raw = general["translator_note_text"]
    general["translator_note_text"] = credits.saved_credit_text(raw)
    if general["translator_note_text"] == DEFAULT_TRANSLATOR_NOTE:
        cfg.setdefault("_runtime", {})["stored_translator_note"] = raw


LEGACY_CREDIT_NOTICE = (
    "Saved off or custom credit settings are ignored. New translations use Translated by SubNyx. "
    "Add a contributor separately for each job."
)


def has_legacy_credit(cfg: dict[str, Any]) -> bool:
    general = cfg.get("general") or {}
    return (general.get("add_translator_note") is False
            or credits.saved_credit_text(general.get("translator_note_text", DEFAULT_TRANSLATOR_NOTE))
            != DEFAULT_TRANSLATOR_NOTE)


def with_run_credit(
    cfg: dict[str, Any], *, contributor: str = "", cli_off: bool = False, previous_text: str | None = None,
) -> dict[str, Any]:
    """Bind validated export choices to this run. Keep old labels only for exact resume checks."""
    general = dict(cfg["general"])
    runtime = dict(cfg.get("_runtime") or {})
    runtime["credit_profile"] = (general.get("add_translator_note", True),
                                 general.get("translator_note_text", DEFAULT_TRANSLATOR_NOTE))
    runtime["credit_request_text"] = previous_text
    general.update(add_translator_note=not cli_off, translator_note_text=DEFAULT_TRANSLATOR_NOTE,
                   _credit_contributor=contributor)
    return {**cfg, "general": general, "_runtime": runtime}


def _write_config_payload(
    p: Path,
    persisted: dict[str, Any],
    *,
    backup_existing: bool = True,
) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    versioned = copy.deepcopy(persisted)
    versioned["schema_version"] = CONFIG_SCHEMA_VERSION
    payload = json.dumps(versioned, ensure_ascii=False, indent=2) + "\n"
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=p.parent,
            prefix=f".{p.name}.", suffix=".tmp", delete=False,
        ) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
            temporary = Path(handle.name)
        if backup_existing and p.is_file():
            backup = config_backup_path(p)
            backup_temporary = backup.with_name(f".{backup.name}.tmp")
            try:
                shutil.copyfile(p, backup_temporary)
                os.replace(backup_temporary, backup)
            finally:
                backup_temporary.unlink(missing_ok=True)
        os.replace(temporary, p)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _save_config_pair(path: Path, cfg: dict[str, Any]) -> None:
    persisted = credential_store.prepare_for_persistence(cfg)
    for target in (config_backup_path(path), path):
        _write_config_payload(target, persisted, backup_existing=False)


def save_config(cfg: dict[str, Any]) -> None:
    runtime = cfg.get("_runtime", {})
    general = cfg.get("general")
    if isinstance(general, dict) and "_credit_contributor" in general:
        general = general.copy()
        general.pop("_credit_contributor")
        if "credit_profile" in runtime:
            general["add_translator_note"], general["translator_note_text"] = runtime["credit_profile"]
        cfg = {**cfg, "general": general}
    if isinstance(general, dict) and general.get("translator_note_text") == DEFAULT_TRANSLATOR_NOTE:
        # Restore the exact spelling for older versions. Fresh profiles inherit
        # the installed version's default by leaving the preference absent.
        general = general.copy()
        if "stored_translator_note" in runtime:
            general["translator_note_text"] = runtime["stored_translator_note"]
        else:
            general.pop("translator_note_text")
        cfg = {**cfg, "general": general}
    if not runtime.get("refresh_config_backup"):
        return _write_config_payload(config_path(), credential_store.prepare_for_persistence(cfg))
    _save_config_pair(config_path(), cfg)
    cfg["_runtime"].pop("refresh_config_backup")


def export_transferable_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    """Return portable settings without credentials or machine-specific vault refs."""
    persisted = credential_store.saved_settings(cfg)
    general = copy.deepcopy(persisted.get("general") or {})
    for key in ("add_translator_note", "translator_note_text", "_credit_contributor", "contributor_opt_in"):
        general.pop(key, None)
    providers: dict[str, Any] = {}
    for name, raw in (persisted.get("providers") or {}).items():
        providers[str(name)] = {
            key: copy.deepcopy(value)
            for key, value in dict(raw).items()
            if key not in {
                "api_key",
                "api_key_present",
                "credential_ref",
                "credential_mode",
                "credential_source",
                "_session_api_key",
            }
        }
    return {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "kind": "nyx-transferable-settings",
        "general": general,
        "ocr": copy.deepcopy(persisted.get("ocr") or {}),
        "providers": providers,
    }


def import_transferable_settings(
    payload: dict[str, Any],
    current: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and merge a secret-free settings transfer object."""
    if not isinstance(payload, dict):
        raise TypeError("settings import must be a JSON object")
    if payload.get("kind") != "nyx-transferable-settings":
        raise ValueError("not a SubNyx transferable settings file")
    version = int(payload.get("schema_version", 0))
    if version > CONFIG_SCHEMA_VERSION:
        raise FutureConfigVersionError(
            f"settings schema {version} is newer than supported "
            f"schema {CONFIG_SCHEMA_VERSION}"
        )
    if version < 1:
        raise ValueError("unsupported settings schema")
    forbidden = (
        "api_key",
        "credential_ref",
        "credential_mode",
        "credential_source",
        "_session_api_key",
    )
    encoded = json.dumps(payload, ensure_ascii=False).casefold()
    if any(name in encoded for name in forbidden):
        raise ValueError("credentials and vault references cannot be imported")
    _validate_settings(payload, stored=False)
    if {"_credit_contributor", "contributor_opt_in"}.intersection(payload.get("general", {})):
        raise ValueError("A contributor can only be supplied for a single job")
    imported: dict[str, Any] = {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "general": copy.deepcopy(payload.get("general") or {}),
        "ocr": copy.deepcopy(payload.get("ocr") or {}),
        "providers": copy.deepcopy(payload.get("providers") or {}),
    }
    cfg = copy.deepcopy(current or default_config())
    credential_store.validate_import_endpoints(cfg, imported["providers"])
    result = deep_merge(cfg, imported)
    if "translator_note_text" in imported["general"]:
        _resolve_saved_credit(result)
    return result


def apply_env_overrides(cfg: dict[str, Any]) -> None:
    cfg.setdefault("ocr", OcrSettings().as_dict())
    credential_store.apply_env_overrides(cfg)


# --------------------------- subtitle parsing -----------------------------































# --------------------------- checkpoint/resume ------------------------------













# --------------------------- translator note --------------------------------



# --------------------------- validation/output -----------------------------

















def strip_known_language_suffix(stem: str) -> str:
    parts = stem.split(".")
    candidate = parts[-1] if len(parts) > 1 else ""
    folded = candidate.casefold()
    normalized = normalize_language(candidate)
    known = (
        folded not in FILENAME_SUBTITLE_MARKERS
        and (
            folded in LANGUAGE_ALIASES
            or normalized.casefold() in set(LANGUAGE_ALIASES.values())
        )
    )
    if len(parts) > 1 and known:
        return ".".join(parts[:-1])
    return stem


def source_language_from_filename(path: Path) -> str | None:
    """Return a conventional language suffix such as ``en`` in ``show.en.srt``."""
    parts = path.stem.split(".")
    if len(parts) < 2:
        return None
    candidate = parts[-1]
    folded = candidate.casefold()
    normalized = normalize_language(candidate)
    if folded in FILENAME_SUBTITLE_MARKERS:
        return None
    if not (
        folded in LANGUAGE_ALIASES
        or normalized.casefold() in set(LANGUAGE_ALIASES.values())
    ):
        return None
    return None if normalized == "auto" else normalized


def write_subtitle_text(path: Path, text: str) -> None:
    """Write a player-compatible UTF-8 subtitle with an explicit BOM."""
    path.parent.mkdir(parents=True, exist_ok=True)
    publication.publish(text.encode("utf-8-sig"), [path], replacement=publication.Destination.capture(path))


_aliases_source = publication.aliases


def _check_review_path(review: bool | str | Path, *sources: Path) -> None:
    if isinstance(review, (str, Path)) and _aliases_source(Path(review), sources):
        raise ValueError("Review CSV cannot replace a source file or the translated subtitle")


def _preflight_review(review: bool | str | Path, source: Path, target: str, cfg: dict[str, Any],
                      overwrite: bool | None, *other: Path) -> None:
    if not isinstance(review, (str, Path)):
        return
    path = Path(review)
    if path == publication.result().generated_review:
        return
    extensions = SUPPORTED_SUBTITLES if source.suffix.lower() in VIDEO_EXTENSIONS else {
        source.suffix.lower() if source.suffix.lower() in SUPPORTED_SUBTITLES else ".srt"
    }
    replace = cfg["general"].get("overwrite_existing", False) if overwrite is None else overwrite
    outputs = [make_output_path(source, target, suffix, replace)
               for ext in extensions for suffix in (ext, ".failed" + ext)]
    protected = (*_protected_inputs(source, source, cfg), *other, *outputs,
                 *(output.with_suffix(".glossary.json") for output in outputs))
    if os.path.lexists(path) or publication.protected_path(path, protected):
        raise ValueError("Review CSV requires a new path separate from inputs, outputs and protected files.")


def _output_names(source: Path, target_language: str, output_ext: str) -> Iterator[Path]:
    code = normalize_language(target_language)
    stem = strip_known_language_suffix(source.stem)
    yield source.with_name(f"{stem}.{code}{output_ext}")
    for number in count(2):
        yield source.with_name(f"{stem}.{code}.{number}{output_ext}")


def make_output_path(source: Path, target_language: str, output_ext: str, overwrite: bool = False) -> Path:
    names = _output_names(source, target_language, output_ext)
    first = next(names)
    if not _aliases_source(first, (source,)) and (overwrite or not os.path.lexists(first)):
        return first
    return next(path for path in names if not os.path.lexists(path))


def _protected_inputs(source: Path, base: Path, cfg: dict[str, Any]) -> tuple[Path, ...]:
    general = cfg.get("general") or {}
    inputs = (source,) if base is source else (source, base)
    return (*inputs, config_path(), config_backup_path(),
            *(Path(general[key]).expanduser() for key in
              ("glossary", "translation_memory", "context_file", "cast_file", "project_path")
              if general.get(key)))


def _translation_intent(source: Path, base: Path, target: str, extension: str,
                        cfg: dict[str, Any]) -> publication.Destination | None:
    first = next(_output_names(base, target, extension))
    if publication.protected_path(first, _protected_inputs(source, base, cfg)):
        return None
    recovery.reconcile(first, base, target, extension, config_dir)
    return publication.Destination.capture(first)


def _publish_translation(
    source: Path, base: Path, target_language: str, extension: str, text: str, overwrite: bool,
    progress: Callable[[str], None] | None, cfg: dict[str, Any],
    intents: dict[str, publication.Destination | None] | None = None,
    parent: os.stat_result | None = None,
) -> Path:
    pipeline_scheduler.accepted_text({"output": text})
    data = text.encode("utf-8-sig")
    with recovery.completed(base, target_language, extension, data, cfg, config_dir, parent) as stage:
        names = _output_names(base, target_language, extension)
        first = next(names)
        protected = _protected_inputs(source, base, cfg)
        collision = publication.protected_path(first, protected)
        replacement = None
        if overwrite:
            replacement = (intents[extension] if intents is not None
                           else _translation_intent(source, base, target_language, extension, cfg))
            # A previously protected destination never acquires replacement
            # authority just because the alias disappeared during translation.
            collision = collision or replacement is None
            if collision and replacement is not None:
                raise OSError("Translation destination became a protected file")
        if collision:
            candidates = names
        else:
            from itertools import chain
            candidates = chain((first,), names)
        chosen = publication.promote(stage, data, candidates, replacement=replacement,
                                     numbered=True, protected=protected)
    publication.translated(chosen, data, extension, cfg.get("general", {}), progress)
    if collision:
        message = redact_text(f"Warning: preserved the source file. Saved output to {chosen}", collect_secret_values(cfg))
        if progress:
            progress(message)
        else:
            warnings.warn(message, RuntimeWarning, stacklevel=2)
    return chosen


# --------------------------- providers -------------------------------------



































































# ---------------- package media compatibility adapters --------------------

find_executable = media_tools.find_executable
run_command = media_tools.run_command
codec_to_ext = media_probe.codec_to_ext
normalize_language_preferences = media_probe.normalize_language_preferences
score_subtitle_track = media_probe.score_subtitle_track
content_score_for_subtitle = media_probe.content_score_for_subtitle
select_subtitle_track = media_probe.select_subtitle_track
validate_extracted_subtitle = media_extract.validate_extracted_subtitle
media_temp_stem = media_extract.media_temp_stem


def matroska_subtitle_track_ids(video: Path) -> list[int]:
    return media_probe.matroska_subtitle_track_ids(
        video, find_executable_func=find_executable,
        run_command_func=run_command,
    )


def ffprobe_subtitle_tracks(video: Path) -> list[SubtitleTrack]:
    return media_probe.ffprobe_subtitle_tracks(
        video, find_executable_func=find_executable,
        run_command_func=run_command,
    )


def extract_embedded_subtitle(video: Path, track: SubtitleTrack, temp_dir: Path, *, choice: str | None = None) -> Path:
    return media_extract.extract_embedded_subtitle(
        video, track, temp_dir, choice=choice, find_executable_func=find_executable,
        run_command_func=run_command,
    )


def auto_select_subtitle_track(
    video: Path, tracks: list[SubtitleTrack], temp_dir: Path,
    preferred_languages: list[str] | tuple[str, ...] | None = None,
    mode: str = "dialogue",
    *,
    require_clear_choice: bool = False,
) -> TrackSelection:
    return media_extract.auto_select_subtitle_track(
        video, tracks, temp_dir, preferred_languages, mode, extract_func=extract_embedded_subtitle,
        require_clear_choice=require_clear_choice,
    )


# ---------------- package pipeline compatibility adapters -----------------

AdaptiveConcurrencyController = pipeline_scheduler.AdaptiveConcurrencyController
chunk_units = pipeline_scheduler.chunk_units
effective_parallelism = pipeline_scheduler.effective_parallelism
_record_context_pair = pipeline_scheduler._record_context_pair
estimate_actual_comparison = pipeline_scheduler.estimate_actual_comparison


def translate_single_unit_segments(
    unit: TranslationUnit, source_language: str, target_language: str,
    provider: str, cfg: dict[str, Any],
    progress: Callable[[str], None] | None = None,
    context_state: ContextState | None = None,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    return pipeline_scheduler.translate_single_unit_segments(
        unit, source_language, target_language, provider, cfg,
        progress=progress, context_state=context_state, usage=usage,
        translate_chunk_func=translate_chunk,
    )


def recover_break_only_morphology(
    doc: SubtitleDocument, translations: dict[str, str], source_language: str,
    target_language: str, provider: str, cfg: dict[str, Any],
    progress: Callable[[str], None] | None = None,
    context_state: ContextState | None = None,
    usage: ProviderUsage | None = None,
    excluded: frozenset[str] | set[str] = frozenset(),
) -> dict[str, str]:
    """Bounded whole-cue recovery; never translate styled fragments separately."""
    cleanup = preparation.inline_style_mode(cfg)
    output = rebuild_subtitle_for_target(doc, translations, target_language, cleanup)
    failing = set(arabic_bound_morphology_issue_ids(doc, output))
    recovered = dict(translations)
    for unit in doc.units:
        if unit.id not in failing or unit.id in excluded:
            continue
        effective = strip_rtl_inline_style_placeholders(
            unit, unit.text, target_language, cleanup,
        )
        markers = re.findall(r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>", effective)
        if not markers or not all(re.fullmatch(r"<ASS_BREAK_\d+>", m) for m in markers):
            continue
        # The ordinary strict retry can repeatedly map English "put / us"
        # to an Arabic verb/suffix split. The existing break-only branch sends
        # one complete unmarked cue and restores the same breaks between words.
        if usage is not None:
            usage.record_protected_segment_fallback()
        try:
            candidate = translate_single_unit_segments(
                unit, source_language, target_language, provider, cfg,
                progress=progress, context_state=context_state, usage=usage,
            )
            if candidate.get(unit.id) == unit.text and recovered.get(unit.id) != unit.text:
                continue  # A source-text fallback is not a successful correction to an existing translation.
            trial = {**recovered, **candidate}
            trial_output = rebuild_subtitle_for_target(doc, trial, target_language, cleanup)
            if unit.id not in arabic_bound_morphology_issue_ids(doc, trial_output):
                recovered[unit.id] = candidate[unit.id]
        except (ValueError, ProviderError) as exc:
            # Keep the previous mapping and let final QA remain blocking.
            # Never bypass QA or replace it with translated fragments.
            if progress:
                progress(f"Whole-cue morphology recovery failed for {unit.id}: {type(exc).__name__}")
    return recovered


def shorten_long_dialogue(
    doc: SubtitleDocument, translations: dict[str, str], source_language: str, target_language: str,
    provider: str, cfg: dict[str, Any], *, progress: Callable[[str], None] | None = None,
    usage: ProviderUsage | None = None, protected_terms: tuple[str, ...] = (), glossary=None,
    excluded: frozenset[str] | set[str] = frozenset(),
) -> tuple[dict[str, str], dict[str, Any]]:
    """Optional, off by default: ONE request per over-long dialogue line (batched, never retried).

    Signs, songs, titles and notes are never asked. A shorter answer replaces the line only when it is
    strictly shorter and keeps every name, number, negation and marker; otherwise the full line stays.
    """
    from collections import Counter as _Counter
    from dataclasses import replace as _replace

    from nyx_ai_translator.pipeline.cue_evidence import SHORTEN_DRAFT
    from nyx_ai_translator.pipeline.style_profile import (
        CHARS_PER_LINE, CHARS_PER_SECOND, MAX_LINES, _seconds, accept_shorter, needs_shortening, visible,
    )
    asked: list[TranslationUnit] = []
    for unit in doc.units:
        draft = translations.get(unit.id)
        if not draft or unit.id in excluded:
            continue
        start, end = _seconds(unit.tags.get("__start__", "")), _seconds(unit.tags.get("__end__", ""))
        duration = end - start if start is not None and end is not None and end > start else None
        if not needs_shortening(unit, draft, duration):
            continue
        limit = CHARS_PER_LINE * MAX_LINES
        if duration:
            limit = min(limit, int(CHARS_PER_SECOND * duration))
        limit = max(1, min(limit, len(visible(draft)) - 1))
        asked.append(_replace(unit, tags={**unit.tags, SHORTEN_DRAFT: json.dumps(
            {"draft": draft, "limit": limit}, ensure_ascii=False)}))
    rejected: _Counter[str] = _Counter()
    report: dict[str, Any] = {"asked": len(asked), "accepted": 0, "requests": 0, "failed_requests": 0}
    shortened = dict(translations)
    for offset in range(0, len(asked), 20):
        batch = asked[offset:offset + 20]
        report["requests"] += 1
        try:
            answers = translate_chunk(batch, source_language, target_language, provider, cfg,
                                      progress=progress, context_state=None, usage=usage)
        except (AgentExchangeCancelled, AgentExchangePending, PipelineJobStopped):
            raise
        except (ValueError, ProviderError, RuntimeError) as exc:
            report["failed_requests"] += 1
            if progress:
                progress(f"Optional shortening request failed ({type(exc).__name__}); lines kept in full")
            continue
        for unit in batch:
            terms = (*protected_terms, *pipeline_quality.protected_names(unit, glossary))
            ok, why = accept_shorter(translations[unit.id], answers.get(unit.id, ""), terms)
            if ok:
                shortened[unit.id] = answers[unit.id]
                report["accepted"] += 1
                report.setdefault("accepted_ids", []).append(unit.id)
            else:
                rejected[why] += 1
    report["kept_in_full"] = dict(rejected)
    return shortened, report


def _translate_chunk_adaptive(
    chunk: list[TranslationUnit], source_language: str, target_language: str,
    provider: str, cfg: dict[str, Any],
    progress: Callable[[str], None] | None = None,
    context_state: ContextState | None = None,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    return pipeline_scheduler._translate_chunk_adaptive(
        chunk, source_language, target_language, provider, cfg,
        progress=progress, context_state=context_state, usage=usage,
        translate_chunk_func=translate_chunk,
    )


LEGACY_PACK_NOTICE = (
    "The fantasy-rpg setting is deprecated and ignored. SubNyx no longer applies its built-in terminology changes."
)


def warn_legacy_pack(cfg: dict[str, Any], progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Keep the historical setting for checkpoint identity. Scope the notice to this job."""
    runtime = cfg.get("_runtime") or {}
    pack = (cfg.get("general") or {}).get("domain_pack")
    if runtime.get("pack_notified") or str(pack).casefold() != "fantasy-rpg":
        return cfg
    if progress is None:
        print(LEGACY_PACK_NOTICE, file=sys.stderr, flush=True)
    else:
        progress(LEGACY_PACK_NOTICE)
    return {**cfg, "_runtime": {**runtime, "pack_notified": True}}


def translate_units(
    units: list[TranslationUnit], source_language: str, target_language: str,
    provider: str, cfg: dict[str, Any], retry_smaller: bool = False,
    progress: Callable[[str], None] | None = None,
    context_state: ContextState | None = None,
    max_chars: int | None = None,
    checkpoint_callback: Callable[[dict[str, str]], None] | None = None,
    usage: ProviderUsage | None = None, parallel: int | None = None,
    request_interval: float | None = None, context_mode: str | None = None,
    scheduler_trace: dict[str, Any] | None = None, batches: list[list[TranslationUnit]] | None = None,
) -> dict[str, str]:
    cfg = warn_legacy_pack(cfg, progress)
    return pipeline_scheduler.translate_units(
        units, source_language, target_language, provider, cfg,
        retry_smaller=retry_smaller, progress=progress,
        context_state=context_state, max_chars=max_chars,
        checkpoint_callback=checkpoint_callback, usage=usage,
        parallel=parallel, request_interval=request_interval,
        context_mode=context_mode, scheduler_trace=scheduler_trace,
        translate_adaptive=_translate_chunk_adaptive, batches=batches,
    )


# ---------------- package provider compatibility adapters -----------------
#
# Provider behavior now lives in nyx_ai_translator.providers. These adapters
# intentionally keep the legacy script's public names and dependency-injection
# seams, so existing callers can still monkeypatch json_http/translate_* while
# both entry points execute the package implementations. Imports in this facade
# also preserve the public names exported by the historical single-file script.

ProviderError = PackageProviderError
ProviderUsage = PackageProviderUsage
OPENAI_COMPATIBLE_PROVIDERS = provider_routing.OPENAI_COMPATIBLE_PROVIDERS
PROVIDER_ALIASES = provider_routing.PROVIDER_ALIASES
normalize_provider_alias = provider_routing.normalize_provider_alias
provider_routing_summary = provider_routing.provider_routing_summary
provider_language_decision = provider_routing.provider_language_decision
provider_language_code = provider_routing.provider_language_code
deep_translator_language = free_providers.deep_translator_language
translate_preserving_ass_breaks = free_providers.translate_preserving_ass_breaks
repair_invalid_json_escapes = provider_protocol.repair_invalid_json_escapes
extract_json_candidate = provider_protocol.extract_json_candidate
tolerant_json_loads = provider_protocol.tolerant_json_loads
normalize_translation_items = provider_protocol.normalize_translation_items
parse_json_mapping = provider_protocol.parse_json_mapping
translation_prompt = provider_protocol.translation_prompt


def active_target_profile(cfg: dict[str, Any], target_language: str) -> TargetProfile:
    runtime_profile = (cfg.get("_runtime") or {}).get("target_profile")
    if isinstance(runtime_profile, TargetProfile):
        return runtime_profile
    general = cfg.get("general") or {}
    mode = general.get("character_name_style", "auto")
    return with_character_name_rule(configured_profile(general, target_language),
                                    "model-parentheses" if mode == "auto" else mode)


def json_http(
    url: str,
    payload: dict[str, Any] | list[Any],
    headers: dict[str, str] | None = None,
    timeout: int = 120,
    max_retries: int = 2,
    sleeper: Callable[[float], None] = time.sleep,
    on_retry: Callable[[ProviderError, float], None] | None = None,
    concurrency_controller: AdaptiveConcurrencyController | None = None,
) -> dict[str, Any] | list[Any]:
    return provider_http.json_http(
        url, payload, headers=headers, timeout=timeout, max_retries=max_retries,
        sleeper=sleeper, on_retry=on_retry,
        concurrency_controller=concurrency_controller,
    )


def translate_free(
    units: list[TranslationUnit], source_language: str, target_language: str,
    progress: Callable[[str], None] | None = None,
    usage: ProviderUsage | None = None,
    *, optional_review: bool = False,
) -> dict[str, str]:
    return free_providers.translate_free(
        units, source_language, target_language,
        normalize_language=normalize_language,
        leftover_score=free_translation_leftover_score,
        refine_translation=refine_arabic_media_translation,
        progress=progress, usage=usage, optional_review=optional_review,
    )


def translate_deep_translator_backend(
    units: list[TranslationUnit], source_language: str, target_language: str,
    backend: str, progress: Callable[[str], None] | None = None,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    return free_providers.translate_deep_translator_backend(
        units, source_language, target_language, backend,
        normalize_language=normalize_language, progress=progress, usage=usage,
    )


def translate_openai_compatible(
    units: list[TranslationUnit], source_language: str, target_language: str,
    provider: str, cfg: dict[str, Any], context_state: ContextState | None = None,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    return provider_backends.translate_openai_compatible(
        units, source_language, target_language, provider, cfg,
        json_http=json_http, translation_prompt=translation_prompt,
        parse_json_mapping=parse_json_mapping, context_state=context_state,
        usage=usage, target_profile=active_target_profile(cfg, target_language),
    )


def translate_gemini(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], context_state: ContextState | None = None,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    return provider_backends.translate_gemini(
        units, source_language, target_language, cfg, json_http=json_http,
        json_get=provider_http.json_get,
        translation_prompt=translation_prompt, parse_json_mapping=parse_json_mapping,
        context_state=context_state, usage=usage,
        target_profile=active_target_profile(cfg, target_language),
    )


def translate_deepl(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], usage: ProviderUsage | None = None,
) -> dict[str, str]:
    return provider_backends.translate_deepl(
        units, source_language, target_language, cfg,
        normalize_language=normalize_language, usage=usage,
    )


def translate_ollama(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], context_state: ContextState | None = None,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    return provider_backends.translate_ollama(
        units, source_language, target_language, cfg, json_http=json_http,
        translation_prompt=translation_prompt, parse_json_mapping=parse_json_mapping,
        context_state=context_state, usage=usage,
        target_profile=active_target_profile(cfg, target_language),
    )


def translate_google_cloud(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], usage: ProviderUsage | None = None,
) -> dict[str, str]:
    return provider_backends.translate_google_cloud(
        units, source_language, target_language, cfg, json_http=json_http,
        normalize_language=normalize_language, usage=usage,
    )


def translate_azure(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], usage: ProviderUsage | None = None,
) -> dict[str, str]:
    return provider_backends.translate_azure(
        units, source_language, target_language, cfg, json_http=json_http,
        normalize_language=normalize_language, usage=usage,
    )


def translate_libretranslate(
    units: list[TranslationUnit], source_language: str, target_language: str,
    cfg: dict[str, Any], progress: Callable[[str], None] | None = None,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    return provider_backends.translate_libretranslate(
        units, source_language, target_language, cfg, json_http=json_http,
        normalize_language=normalize_language, progress=progress, usage=usage,
    )


def translate_argos(
    units: list[TranslationUnit], source_language: str, target_language: str,
    progress: Callable[[str], None] | None = None,
    usage: ProviderUsage | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, str]:
    return provider_backends.translate_argos(
        units, source_language, target_language,
        normalize_language=normalize_language, progress=progress, usage=usage,
        cfg=cfg, json_http=json_http,
    )


def translate_agent_assisted(
    units: list[TranslationUnit],
    source_language: str,
    target_language: str,
    cfg: dict[str, Any],
    progress: Callable[[str], None] | None = None,
    context_state: ContextState | None = None,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    """Exchange one bounded cue batch with an already authenticated local agent."""
    runtime = cfg.setdefault("_runtime", {})
    exchange_config = runtime.get("agent_exchange")
    if not isinstance(exchange_config, dict):
        raise RuntimeError(
            "agent assistance required: start a durable Agent-assisted job from "
            "the Web GUI or `subnyx agent start`, then let a connected "
            "agent fetch and submit its cue batches"
        )
    job_id = str(exchange_config.get("job_id") or "").strip()
    db_value = exchange_config.get("db_path")
    if not job_id or not isinstance(db_value, (str, Path)):
        raise RuntimeError("agent-assisted durable exchange is not configured")
    fingerprint = hashlib.sha256(
        json.dumps(
            {
                "source_language": source_language,
                "target_language": target_language,
                "units": [{"id": unit.id, "text": unit.text} for unit in units],
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    attempts = runtime.setdefault("agent_exchange_attempts", {})
    if not isinstance(attempts, dict):
        raise RuntimeError("agent-assisted attempt state is invalid")
    attempt = int(attempts.get(fingerprint, 0)) + 1
    attempts[fingerprint] = attempt
    profile = active_target_profile(cfg, target_language)
    general = cfg.get("general") or {}
    guidance = {
        "translation_style": str(general.get("translation_style") or "natural"),
        "target_profile": profile.name,
        "arabic_gender_mode": profile.arabic_gender_mode,
        "arabic_gender_strategy": {
            "off": "standard-context",
            "targeted": "smart-contextual-check",
            "strict": "strict-masculine-fallback",
        }.get(profile.arabic_gender_mode, "standard-context"),
        "arabic_gender_scope": (
            "This optional safeguard applies only to English-to-Arabic work; "
            "other language pairs use the universal context-based translation policy."
        ),
        "show_name": str(general.get("show_name") or ""),
        "context": (
            context_state.build_context_block(
                arabic_gender_safety=profile.arabic_gender_mode == "strict",
                current_units=units,
            )
            if context_state is not None
            else ""
        ),
    }
    replies = reply_evidence_by_id(units)
    if replies:
        guidance["context"] += ("\nCheck whom the reply answers; use the explicit source title only for that listener: "
                                + json.dumps(replies, ensure_ascii=False))
    # The API prompt places the optional scene list outside its editable cue JSON.
    if general.get("cast_scene_list"):
        from nyx_ai_translator.projects.cast import scene_cast_block

        if scene := scene_cast_block(units):
            context = guidance["context"]
            combined = f"{context}\n\n{scene}" if context else scene
            if len(combined) > AGENT_BATCH_PUBLIC_CONTEXT_CHARACTERS:
                raise RequestBudgetError(
                    "Agent context and scene cast exceed the character limit. "
                    "Reduce the context or disable the optional scene cast list."
                )
            guidance["context"] = combined
    # Same rules and per-cue evidence as an API model: speaker, project cast,
    # scene terms and, on a retry, why QA rejected the draft.
    agent_rules = provider_protocol.agent_guidance_from_prompt(
        translation_prompt(units, source_language, target_language, None, profile)
    )
    guidance["instructions"] = agent_rules["instructions"]
    if "cue_notes" in agent_rules:
        notes = bounded_cue_notes(agent_rules["cue_notes"], 60_000)
        if notes != "{}":
            guidance["cue_notes"] = notes
    checkpoint = runtime.get("agent_exchange_wait_checkpoint")
    if checkpoint is not None and not callable(checkpoint):
        raise RuntimeError("agent-assisted wait checkpoint is invalid")
    started = time.perf_counter()
    with AgentTranslationExchange(Path(db_value)) as exchange:
        batch = exchange.create_batch(
            job_id=job_id,
            units=units,
            source_language=source_language,
            target_language=target_language,
            attempt=attempt,
            guidance=guidance,
        )
        if progress:
            progress(
                f"Agent-assisted batch {batch.sequence} is waiting for a connected "
                f"agent ({len(units)} subtitle text units)"
            )
        if (
            batch.status == "pending"
            and bool(runtime.get("agent_exchange_park_on_pending", False))
        ):
            raise AgentExchangePending(f"Waiting for a connected agent to submit batch {batch.sequence}")
        try:
            mapping = exchange.wait_for_submission(batch.batch_id, checkpoint=checkpoint)
        except Exception:
            exchange.cancel_batch(batch.batch_id)
            raise
    elapsed = time.perf_counter() - started
    if context_state:
        context_state.record_response()
    if usage is not None:
        usage.record("agent-assisted", "connected-agent", elapsed)
    if progress:
        progress(
            f"Agent-assisted batch {batch.sequence} received "
            f"({len(mapping)} subtitle text units)"
        )
    return mapping


def translate_chunk(
    units: list[TranslationUnit], source_language: str, target_language: str,
    provider: str, cfg: dict[str, Any],
    progress: Callable[[str], None] | None = None,
    context_state: ContextState | None = None,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    from nyx_ai_translator.pipeline import sentence_style
    from nyx_ai_translator.models import PartialTranslationError
    job_boundary()
    provider = provider_routing.resolve_provider(provider, cfg, require_enabled=True)
    original, plans, request_units = preparation.request_units_for(units, target_language, provider, cfg)
    optional_review = bool((cfg.get("_runtime") or {}).get("optional_review"))
    backends: dict[str, Callable[[], dict[str, str]]] = {
        "free": lambda: translate_free(request_units, source_language, target_language, progress=progress, usage=usage,
                                       optional_review=optional_review),
        "agent_assisted": lambda: translate_agent_assisted(
            request_units, source_language, target_language, cfg,
            progress=progress, context_state=context_state, usage=usage),
        "google_free": lambda: translate_deep_translator_backend(request_units, source_language, target_language, "google_free", progress=progress, usage=usage),
        "mymemory": lambda: translate_deep_translator_backend(request_units, source_language, target_language, "mymemory", progress=progress, usage=usage),
        "openrouter": lambda: translate_openai_compatible(request_units, source_language, target_language, "openrouter", cfg, context_state=context_state, usage=usage),
        "openai": lambda: translate_openai_compatible(request_units, source_language, target_language, "openai", cfg, context_state=context_state, usage=usage),
        "custom_openai": lambda: translate_openai_compatible(request_units, source_language, target_language, "custom_openai", cfg, context_state=context_state, usage=usage),
        "gemini": lambda: translate_gemini(request_units, source_language, target_language, cfg, context_state=context_state, usage=usage),
        "deepl": lambda: translate_deepl(request_units, source_language, target_language, cfg, usage=usage),
        "ollama": lambda: translate_ollama(request_units, source_language, target_language, cfg, context_state=context_state, usage=usage),
        "google_cloud": lambda: translate_google_cloud(request_units, source_language, target_language, cfg, usage=usage),
        "azure": lambda: translate_azure(request_units, source_language, target_language, cfg, usage=usage),
        "libretranslate": lambda: translate_libretranslate(request_units, source_language, target_language, cfg, progress=progress, usage=usage),
        "argos": lambda: translate_argos(request_units, source_language, target_language, progress=progress, usage=usage, cfg=cfg),
    }
    request_limit = int((cfg.get("general") or {}).get("request_token_limit") or 0)
    if request_limit:
        from nyx_ai_translator.pipeline.request_budget import check_request_budget

        def budgeted(name: str, backend: Callable[[], dict[str, str]]) -> Callable[[], dict[str, str]]:
            def invoke() -> dict[str, str]:
                if profile_generation_enforced(name):
                    messages = translation_prompt(request_units, source_language, target_language,
                        context_state=context_state, target_profile=active_target_profile(cfg, target_language))
                    check_request_budget(messages, request_units, request_limit)
                return backend()
            return invoke
        backends = {name: budgeted(name, backend) for name, backend in backends.items()}
    fallbacks = list((cfg.get("general") or {}).get("fallback_providers") or [])
    from nyx_ai_translator.pipeline.control import request_progress
    try:
        with request_progress(progress, (cfg.get("_runtime") or {}).get("job_control")):
            if fallbacks:
                for fallback in fallbacks:
                    provider_routing.check_provider_switch(provider_routing.normalize_provider_alias(fallback), cfg)
                events = cfg.setdefault("_runtime", {}).setdefault("fallback_events", [])
                request_units = list(request_units)  # Fallback may narrow this private dispatch list.
                result = route_with_fallback(provider, fallbacks, backends, provenance=events,
                                             request_units=request_units, providers=cfg["providers"],
                                             optional_review=optional_review)
            else:
                result = provider_routing.route_translation(provider, cfg, backends)
    except PartialTranslationError as exc:
        valid = sentence_style.finish(original, plans, exc.valid_mapping, cfg, target_language, progress)
        raise PartialTranslationError(str(exc), valid, blocked=exc.blocked) from exc
    return sentence_style.finish(original, plans, result, cfg, target_language, progress)


# --------------------------- video helpers --------------------------------

REQUIRED_EMBEDDED_TOOLS = ("ffprobe", "ffmpeg")
OPTIONAL_TOOLS = ("mkvextract",)


def system_dependency_commands(include_optional: bool = False, system: str | None = None) -> list[list[str]]:
    """Return install commands for required external binaries on this OS (or on ``system`` when given)."""
    sysname = (system or platform.system()).lower()
    commands: list[list[str]] = []
    if sysname == "windows":
        winget = find_executable("winget") or "winget"
        commands.append([winget, "install", "--id", "Gyan.FFmpeg", "-e"])
        if include_optional:
            commands.append([winget, "install", "--id", "MoritzBunkus.MKVToolNix", "-e"])
    elif sysname == "darwin":
        brew = find_executable("brew") or "brew"
        commands.append([brew, "install", "ffmpeg"])
        if include_optional:
            commands.append([brew, "install", "mkvtoolnix"])
    else:
        # Debian/Ubuntu friendly default. Other Linux users can copy/adapt the printed command.
        commands.append(["sudo", "apt", "update"])
        commands.append(["sudo", "apt", "install", "-y", "ffmpeg"])
        if include_optional:
            commands.append(["sudo", "apt", "install", "-y", "mkvtoolnix"])
    return commands


def system_dependency_help(include_optional: bool = False) -> str:
    commands = system_dependency_commands(include_optional=include_optional)
    return "\n".join(" ".join(cmd) for cmd in commands)


def install_system_dependencies(assume_yes: bool = False, include_optional: bool = False) -> None:
    """Install required external binaries via the OS package manager when available."""
    commands = system_dependency_commands(include_optional=include_optional)
    print("External binary dependencies needed for embedded subtitle mode:")
    print("- ffprobe (required)")
    print("- ffmpeg  (required)")
    if include_optional:
        print("- mkvextract (optional, from MKVToolNix)")
    print("\nInstall commands:")
    for cmd in commands:
        print("  " + " ".join(cmd))
    if not assume_yes:
        answer = prompt("Run these install commands now?", "n").lower()
        if answer not in {"y", "yes"}:
            print("Install skipped.")
            return
    for cmd in commands:
        print("\nRunning: " + " ".join(cmd))
        cp = run_command(cmd, timeout=600)
        if cp.stdout.strip():
            print(cp.stdout.strip())
        if cp.stderr.strip():
            print(cp.stderr.strip())
        if cp.returncode != 0:
            raise RuntimeError(f"Install command failed ({cp.returncode}): {' '.join(cmd)}")
    print("\nInstall commands finished. Close/reopen PowerShell/Terminal so PATH updates apply, then run --check.")


def check_requirements() -> dict[str, Any]:
    tools = {name: find_executable(name) for name in [*REQUIRED_EMBEDDED_TOOLS, *OPTIONAL_TOOLS]}
    try:
        from nyx_ai_translator.ocr.components import (
            find_language_model, find_system_language_model, find_tesseract_runtime,
        )
        from nyx_ai_translator.ocr.config import default_component_dir
        from nyx_ai_translator.ocr.languages import resolve_ocr_language

        components_dir = default_component_dir()
        tesseract = find_tesseract_runtime(components_dir)
        english_language = resolve_ocr_language("English", "eng")
        english_model = (
            find_language_model(english_language, components_dir)
            or find_system_language_model(english_language, tesseract)
        )
        tools["tesseract"] = str(tesseract.executable) if tesseract else None
        tools["tesseract_english_model"] = str(english_model.path) if english_model else None
    except Exception:
        tools["tesseract"] = None
        tools["tesseract_english_model"] = None
    packages: dict[str, bool] = {}
    return {"python": sys.version.split()[0], "python_ok": sys.version_info >= (3, 11), "tools": tools, "packages": packages}


def embedded_dependency_error(missing: list[str]) -> str:
    missing_text = ", ".join(missing)
    return (
        f"Embedded subtitle mode requires missing external tool(s): {missing_text}.\n"
        "Install FFmpeg/ffprobe, then close and reopen your terminal.\n\n"
        "Recommended command:\n"
        f"{system_dependency_help(include_optional=False)}"
    )


def ensure_embedded_dependencies(offer_install: bool = False) -> None:
    req = check_requirements()
    missing = [tool for tool in REQUIRED_EMBEDDED_TOOLS if not req["tools"].get(tool)]
    if not missing:
        return
    if offer_install:
        install_system_dependencies(assume_yes=False, include_optional=False)
        req = check_requirements()
        missing = [tool for tool in REQUIRED_EMBEDDED_TOOLS if not req["tools"].get(tool)]
        if not missing:
            return
    raise RuntimeError(embedded_dependency_error(missing))


def _terminal_display_name() -> str:
    # Redirected output can use a legacy code page without an em dash.
    try:
        DISPLAY_NAME.encode(getattr(sys.stdout, "encoding", None) or "utf-8")
    except UnicodeEncodeError:
        return DISPLAY_NAME.replace("—", "-")
    return DISPLAY_NAME


def print_requirement_report() -> None:
    req = check_requirements()
    print(f"{_terminal_display_name()} requirement check\n")
    print(f"Python: {req['python']} {'OK' if req['python_ok'] else 'missing/too old (requires 3.11+)'}")
    for pkg, ok in req["packages"].items():
        print(f"{pkg}: {'OK' if ok else 'missing'}")
    print()
    for tool in REQUIRED_EMBEDDED_TOOLS:
        path = req["tools"].get(tool)
        print(f"{tool}: {'OK - ' + path if path else 'missing REQUIRED for embedded mode'}")
    for tool in OPTIONAL_TOOLS:
        path = req["tools"].get(tool)
        print(f"{tool}: {'OK - ' + path if path else 'missing optional'}")
    tesseract = req["tools"].get("tesseract")
    english_model = req["tools"].get("tesseract_english_model")
    print(f"tesseract: {'OK - ' + tesseract if tesseract else 'missing for image-subtitle OCR'}")
    print(
        "tesseract English model: "
        + (f"OK - {english_model}" if english_model else "missing; allow a verified OCR model download or install native English language data")
    )
    print("\nModes:")
    print("external subtitle: available")
    embedded_ok = all(req["tools"].get(tool) for tool in REQUIRED_EMBEDDED_TOOLS)
    print(f"embedded subtitle: {'available' if embedded_ok else 'unavailable (needs ffprobe + ffmpeg)'}")
    print(
        "image subtitle OCR (default English): "
        + (
            "available"
            if tesseract and english_model
            else "unavailable (needs Tesseract 5 and verified eng.traineddata)"
        )
    )
    if not embedded_ok:
        print("\nInstall embedded-mode dependencies:")
        print(system_dependency_help(include_optional=False))
























# --------------------------- workflow --------------------------------------

def rebuild_subtitle_for_target(
    doc: SubtitleDocument, translations: dict[str, str], target_language: str, cleanup: str = "off",
    *, expected: dict[str, str] | None = None,
) -> str:
    """Keep RTL presentation and emphasis changes confined to dialogue."""
    return rebuild_subtitle(doc, target_texts(doc, translations, target_language), expected=expected,
                            transform=lambda text: strip_rtl_ass_inline_emphasis(text, target_language, cleanup))


def _publication_failure(exc: OSError, completed_cues: int | None) -> dict[str, Any] | None:
    """Only storage can attest to a failed save. A later callback can also raise OSError."""
    passed = getattr(exc, "validation_passed", None)
    if type(passed) is not bool or getattr(exc, "source_verified", None) is not False:
        return None
    if not passed:
        return {"reason": "validation-failed", "validation_passed": False, "source_verified": False}
    operation = getattr(exc, "recovery_operation", None)
    if not isinstance(operation, str) or not re.fullmatch(r"[0-9a-f]{32}", operation):
        operation = None
    return {
        "reason": "publication-failed", "validation_passed": True, "source_verified": False,
        "recovery_operation": operation,
        "completed_cues": completed_cues if type(completed_cues) is int and completed_cues >= 0 else None,
    }


def preflight_file_targets(
    path: Path, cfg: dict[str, Any], provider: str, source: str, targets: Sequence[str],
    checkpoint_dir: Path | None,
) -> None:
    if len(targets) < 2:
        return
    if path.suffix.casefold() in SUPPORTED_SUBTITLES:
        preflight_resume_targets(path, cfg, provider, source, targets, checkpoint_dir=checkpoint_dir)
    else:
        # Reuse the first target's extracted text instead of extracting or running OCR again.
        cfg.setdefault("_runtime", {})["resume_targets"] = tuple(targets)


def translate_subtitle_file(
    path: Path,
    source_language: str,
    target_language: str,
    provider: str,
    cfg: dict[str, Any],
    output_base: Path | None = None,
    overwrite: bool | None = None,
    progress: Callable[[str], None] | None = None,
    resume: bool = False,
    checkpoint_dir: Path | None = None,
    context_state: ContextState | None = None,
    review_csv: bool | Path = False,
    usage: ProviderUsage | None = None,
    trace: dict[str, Any] | None = None,
    metadata_language: str | None = None,
) -> Path:
    provider = provider_routing.resolve_provider(provider, cfg, require_enabled=True)
    cfg = warn_legacy_pack(cfg, progress)
    base = output_base or path
    targets = (cfg.get("_runtime") or {}).get("resume_targets")
    if resume and targets and target_language == targets[0]:
        preflight_resume_targets(
            path, cfg, provider, source_language, targets, checkpoint_dir=checkpoint_dir,
            media_path=output_base, metadata_language=metadata_language,
        )
    _preflight_review(review_csv, base, target_language, cfg, overwrite, path)
    ext = path.suffix.lower()
    if ext not in SUPPORTED_SUBTITLES:
        raise ValueError(f"Unsupported subtitle file: {path}")
    if progress:
        progress(f"Reading subtitle file: {base}")
    decision = read_subtitle_text(path, override=(cfg.get("general") or {}).get("input_encoding"),
                                  fallback=output_base is None and (cfg.get("_runtime") or {}).get("folder_input", False))
    cfg = reading_config(cfg, decision)
    if trace is not None:
        trace["input_encoding"] = decision.public(preview=False)
    if progress and decision.encoding in {"cp1256", "cp1252"}:
        label = "Windows-1256 (legacy Arabic)" if decision.encoding == "cp1256" else "Windows-1252 (legacy Western)"
        progress(f"Warning: source read as {label} encoding and converted; the translated file is saved as UTF-8. "
                 "If letters look wrong, choose the source encoding explicitly.")
    doc = checked_document(decision, ext, encoding_bound=True)
    from nyx_ai_translator.pipeline import sentence_style
    doc = preparation.prepare_source(doc, cfg, target_language, progress=progress, trace=trace)
    if bool((cfg.get("general") or {}).get("preserve_format", True)) and doc.format == "vtt":
        doc.output_ext = ext
    base.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    output_parent = base.parent.stat()
    replace_output = cfg["general"].get("overwrite_existing", False) if overwrite is None else overwrite
    intents = {
        extension: _translation_intent(path, base, target_language, extension, cfg)
        for extension in (doc.output_ext, f".failed{doc.output_ext}")
    } if replace_output else None
    if progress:
        for warning in doc.parse_warnings:
            progress(f"Preflight warning: {warning}")
    (run_cfg, source_resolution, quality, name_mode, rtl_inline_style_cleanup,
     requested_arabic_gender_mode, gender_mode_applicable) = preparation.configure_target(
        doc, path, provider, cfg, source_language, target_language,
        metadata_language=metadata_language, progress=progress, trace=trace)
    model_names = name_mode in {"model-quotes", "model-parentheses"}
    target_profile = run_cfg["_runtime"]["target_profile"]
    reviewer = review_policy(run_cfg, provider)
    reviewer.config["_runtime"]["optional_review"] = True
    if (run_cfg["general"].get("rolling_summary") or run_cfg["general"].get("term_proposals")):
        if normalize_provider_alias(provider) not in METADATA_PROVIDERS:
            raise ValueError("Rolling summaries and batch term proposals require OpenRouter, OpenAI, custom OpenAI, Gemini, or Ollama")
        if run_cfg["general"].get("fallback_providers"):
            raise ValueError("Disable provider fallbacks when using rolling summaries or batch term proposals")
    review_mode = full_review_mode(run_cfg, quality.name)
    if review_mode:
        # Fail before any translation request if the full review cannot run.
        require_best_review_route(run_cfg, review_mode)
    strict_script_qa = (
        quality.name in REFINED_PATH_MODES
        or str(run_cfg["general"].get("qa_mode", "normal")).lower() == "pro"
    )
    # Phase 23 F8: a prompt-capable model always gets one targeted repair for
    # target-script leakage (e.g. Latin glued into Arabic). Only Refined/Pro
    # fail the job if leakage survives; other modes keep it as a warning.
    script_repair = strict_script_qa or profile_generation_enforced(provider)
    from nyx_ai_translator.subtitles.character_names import MARKS, format_names
    context_state, context_fingerprint, styled_ids, name_pairs = preparation.prepare_context(
        doc, path, output_base, provider, run_cfg, source_resolution, target_language, name_mode,
        context_state=context_state, progress=progress, trace=trace, input_sha256=decision.source_sha256)
    context_mode = run_cfg["general"]["context_memory"]
    layouts = run_cfg["_runtime"]["sentence_layouts"]
    contract_fingerprint = translation_contract_fingerprint(
        run_cfg, provider, source_resolution.provider_source, target_language,
        context_fingerprint=context_fingerprint,
    )
    effective_source_language = source_resolution.provider_source
    source_resolution_data = source_resolution.as_dict()
    if trace is not None:
        trace["language_resolution"] = source_resolution_data
        trace["target_profile"] = target_profile.as_dict(
            generation_enforced=profile_generation_enforced(provider),
        )
        trace["arabic_gender_handling"] = {
            "requested_mode": requested_arabic_gender_mode,
            "effective_mode": target_profile.arabic_gender_mode,
            "applicable": gender_mode_applicable,
            "scope": "English-to-Arabic prompt-capable providers only",
        }
        trace["rtl_inline_style_cleanup"] = {
            "mode": run_cfg["general"]["rtl_inline_style_cleanup"],
            "scope": "ASS/SSA/SRT/WebVTT inline emphasis only; structural controls preserved",
        }
        trace["context"] = context_state.report_summary() if context_state is not None else {
            "fingerprint": "", "enabled": False,
        }
        trace["routing"] = provider_routing_summary(
            provider, run_cfg, effective_source_language, target_language,
        )
        trace["source_units"] = len(doc.units)
        trace["quality_mode"] = quality.as_dict()
    usage = usage or ProviderUsage()
    unresolved_start = len(usage.unresolved_cue_ids)
    memory_path = str(run_cfg["general"].get("translation_memory") or "").strip()
    work = preparation.pending_work(
        doc, path, target_language, provider, run_cfg, effective_source_language, context_state,
        context_fingerprint, contract_fingerprint, name_mode, styled_ids,
        resume=resume, checkpoint_dir=checkpoint_dir, progress=progress, unresolved=usage.unresolved_cue_ids,
        input_sha256=decision.source_sha256, trace=trace)
    remaining_units, translations, duplicate_aliases = work.units, work.translations, work.aliases
    sink = run_cfg["_runtime"].get("work_progress")
    counter = AcceptedWork(doc.units, sink) if callable(sink) else None
    if counter:
        counter.merge(translations, usage.unresolved_cue_ids[unresolved_start:])
    reviewer.used_cues = work.review_passes
    reviews = work.review_progress
    style_requests, style_metadata = preparation.alignment_requests(
        doc, styled_ids, quality, provider, rtl_inline_style_cleanup)
    run_estimate = (runtime_estimate(remaining_units, run_cfg, provider, work.batches,
                                     effective_source_language, target_language, context_state)
                    if remaining_units and (trace is not None or progress) else None)
    if trace is not None:
        trace["estimate"] = run_estimate
    privacy_receipt = build_privacy_receipt(
        provider, remaining_units, run_cfg, context_state, all_units=doc.units,
        target_language=target_language, alignment_spans=len(style_requests), checkpoint_hits=work.checkpoint_hits,
        memory_hits=work.memory_hits, duplicate_count=len(duplicate_aliases),
    )
    if trace is not None:
        trace["privacy_receipt"] = privacy_receipt.as_dict()
    glossary_mode = str(run_cfg["general"].get("glossary_analysis", "off"))
    glossary_candidates: list[Any] = []
    if trace is not None:
        trace["translation_memory"] = {
            "enabled": bool(memory_path),
            "hits": work.memory_hits,
            "proposed": 0,
            "status_counts_before": work.memory_counts,
        }
        trace["deduplication"] = {"saved_requests": len(duplicate_aliases), "aliases": dict(duplicate_aliases)}
    if progress:
        progress(f"Parsed {len(doc.units)} subtitle text unit(s) from {path.name}")
        progress(
            "Input encoding: "
            f"{decision.encoding} ({decision.method}, {decision.confidence:.0%} confidence)"
        )
        progress(f"Translating {len(remaining_units)} subtitle text unit(s) with provider '{provider}'")
        enforced = "prompt+QA" if profile_generation_enforced(provider) else "QA/repair only"
        progress(f"Target profile: {target_profile.name} ({enforced})")
        resolved_label = source_resolution.resolved or "unresolved"
        mixed_label = ", mixed-language" if source_resolution.mixed else ""
        progress(
            f"Source language: requested={source_resolution.requested}, "
            f"resolved={resolved_label}, method={source_resolution.method}, "
            f"confidence={source_resolution.confidence:.0%}{mixed_label}"
        )
        for warning in source_resolution.warnings:
            progress(f"Warning: {warning}")
        progress("Privacy receipt: " + privacy_receipt.summary())
    if glossary_mode == "local":
        glossary_candidates = [
            candidate.as_dict() for candidate in analyze_glossary_local(doc.units)
        ]
    elif glossary_mode == "ai" and not reviews.stopped:
        if progress:
            progress(
                "AI glossary analysis: requesting proposed terminology "
                "(additional provider usage)"
            )
        glossary_candidates = analyze_glossary_with_provider(
            doc.units, target_language, provider, run_cfg,
            json_http=json_http, usage=usage,
        )
    if trace is not None:
        trace["glossary_candidates"] = glossary_candidates
    usage_before = usage.as_dict()

    def save_progress(values, warnings=None):
        metadata = preparation.progress_metadata(context_state, values, usage.unresolved_cue_ids[unresolved_start:],
                                                 run_cfg["_runtime"]["isolation_budget"])
        metadata["rtl_inline_style_cleanup"] = run_cfg["general"]["rtl_inline_style_cleanup"]
        if start := run_cfg["_runtime"].get("fresh_start_slot"):
            metadata["fresh_start_slot"] = start
        if reviews.outcomes:
            metadata["review_outcomes"] = reviews.outcomes
        try:
            save_checkpoint(work.checkpoint_path, path, effective_source_language, target_language,
                            provider, provider_model_name(provider, run_cfg), values, warnings=warnings,
                            source_resolution=source_resolution_data, context_fingerprint=context_fingerprint,
                            contract_fingerprint=contract_fingerprint, context_metadata=metadata,
                            review_cue_passes=reviewer.used_cues, input_sha256=decision.source_sha256)
        except (OSError, ValueError, TypeError, RecursionError) as error:
            notice = ("Could not save translation progress. Work since the last save may be missing. "
                      "Check provider usage before resuming.")
            error.add_note(notice)
            if progress:
                try:
                    progress("Warning: " + notice)
                except Exception:
                    pass  # Preserve the original storage error if the progress sink also fails.
            raise

    if remaining_units:
        def checkpoint_progress(partial: dict[str, str]) -> None:
            pipeline_scheduler.accepted_text(partial)
            try:
                if counter:
                    counter.merge(partial, usage.unresolved_cue_ids[unresolved_start:])
            finally:
                # Acceptance precedes durability. A stop at the observer still
                # drains this merge to the checkpoint, and save failures propagate.
                if resume:
                    save_progress({**translations, **partial})
            if not callable(run_cfg["_runtime"].get("draft_preview")):
                return
            from nyx_ai_translator.pipeline.preview import publish_draft

            publish_draft(run_cfg.get("_runtime", {}).get("draft_preview"), doc.units,
                          {**translations, **partial}, target=target_language, source_name=path.name)
        translations.update(pipeline_scheduler.accepted_text(translate_units(
            remaining_units, effective_source_language, target_language, provider, run_cfg,
            progress=progress, context_state=context_state, batches=work.batches,
            checkpoint_callback=checkpoint_progress if resume or counter or callable(run_cfg["_runtime"].get("draft_preview")) else None,
            usage=usage,
            parallel=int(run_cfg["general"].get("parallel", 1)),
            request_interval=float(run_cfg["general"].get("request_interval", 0.0)),
            context_mode=context_mode,
            scheduler_trace=trace.setdefault("scheduler", {}) if trace is not None else None,
        )))
        provider_notices = list(run_cfg.get("_runtime", {}).get("provider_notices") or [])
        if progress:
            for notice in provider_notices:
                progress(f"Provider notice: {notice}")
        if trace is not None and run_cfg.get("_runtime", {}).get("provider_model_fallbacks"):
            trace["provider_model_fallbacks"] = run_cfg["_runtime"]["provider_model_fallbacks"]
    unresolved = set(usage.unresolved_cue_ids[unresolved_start:])
    for alias, original in duplicate_aliases.items():
        translations[alias] = translations[original]
        if original in layouts:
            layouts[alias] = set(layouts[original])
        if original in unresolved:
            unresolved.add(alias)
            usage.unresolved_cue_ids.append(alias)
    if counter:
        counter.merge(translations, unresolved, "qa")
    if resume:
        save_progress(translations)
    if unresolved and all(u.id in unresolved for u in doc.units):
        blocked = run_cfg["_runtime"]["isolation_budget"].blocked_ids
        category = "blocked" if all(duplicate_aliases.get(uid, uid) in blocked for uid in unresolved) else "validation"
        raise ProviderError(category, "No translated cues were accepted. Review the source and provider settings.")
    from nyx_ai_translator.pipeline.edge_breaks import repair_plain_srt_wraps
    wrapped_ids = repair_plain_srt_wraps(doc, translations, line_width=configured_line_width(run_cfg, target_language))
    if wrapped_ids:
        if resume:
            save_progress(translations)
        if trace is not None:
            trace["local_srt_wrap_repair"] = {"cue_ids": wrapped_ids, "provider_requests": 0}
        if progress:
            progress(f"Restored a plain SRT line break locally in {len(wrapped_ids)} cue(s); no provider request.")

    def reference(values):
        allowed = {uid for uid in styled_ids if tuple(sentence_style.TOKEN.findall(values.get(uid, "")))
                   in layouts.get(uid, ())}
        return sentence_style.validation_reference(doc, values, allowed)

    readability_profile = resolve_readability_profile(
        target_language,
        str(run_cfg["general"].get("readability_profile") or "auto"),
        run_cfg["general"].get("readability_config") or {},
    )
    review_units: list[TranslationUnit] = []
    unresolved_gender_ids: list[str] = []
    contextually_verified_gender_ids: list[str] = []
    skipped_semantic_review_ids: list[str] = []
    skipped_semantic_review_categories: set[str] = set()
    review_passes_before = reviewer.used_cues
    glossary = context_state.glossary if context_state else {}
    full_selection = quality.selective_semantic_review
    if full_selection or (target_profile.name == "arabic-media" and target_is_arabic(target_language)
                          and profile_generation_enforced(provider)):
        # Smart Check can confirm an existing speaker match with approved terms.
        # Leave broader glossary review to Refined and Best.
        review_glossary = glossary
        if glossary and not full_selection:
            from nyx_ai_translator.pipeline.address_check import known_names_from
            speakers = known_names_from(doc.units)
            review_glossary = {k: v for k, v in glossary.items() if k.casefold() in speakers}
        review_units = selective_review_candidates(
            doc, translations, mode=quality.qa_mode, profile=readability_profile,
            source_language=source_resolution.resolved, target_language=target_language,
            mixed_source=source_resolution.mixed, arabic_gender_mode=target_profile.arabic_gender_mode,
            glossary=review_glossary,
            rtl_inline_style_cleanup=rtl_inline_style_cleanup,
            style_reference=reference(translations) if styled_ids else None,
        )
        if not full_selection:
            # Smart Check only pays for address or requested gender checks.
            review_units = [u for u in review_units if u.tags.get(REVIEW_ADDRESS)
                            or (u.tags.get(REVIEW_ARABIC_GENDER)
                                and target_profile.arabic_gender_mode in {"targeted", "strict"})]
    # Approved memory still has to pass QA, but a failure must not authorize
    # a model rewrite of a human-approved translation.
    review_units = [u for u in review_units if u.id not in work.protected and u.id not in unresolved]
    terms = {**glossary, **name_pairs}
    if review_units:
        if progress:
            count = len(review_units)
            progress(f"Checking {count} {'cue' if count == 1 else 'cues'} for optional review")
        gender_review_units = [
            unit for unit in review_units if unit.tags.get("__review_arabic_gender__")
        ]
        ordinary_review_units = [
            unit for unit in review_units if not unit.tags.get("__review_arabic_gender__")
        ]
        skippable_review_failures = {
            "network", "provider-http", "provider-unavailable", "rate-limit", "malformed-response", "blocked", "request-size",
        }

        unresolved_review: list[TranslationUnit] = []

        def consider(unit, candidate, *, strict):
            draft = translations.get(unit.id, "")
            if pipeline_quality.review_regression(unit, draft, candidate, terms, target_language, rtl_inline_style_cleanup):
                skipped_semantic_review_ids.append(unit.id)
                skipped_semantic_review_categories.add("review-regression")
                if progress:
                    progress(f"Selective semantic review: kept validated draft for cue {unit.id} after a conflicting edit")
                return "skipped"
            visible = restore_tags(candidate, unit.tags)
            severity, _warning = unit_review_severity(
                unit, visible, ValidationResult(True), target_language,
                source_language=source_resolution.resolved, mixed_source=source_resolution.mixed,
                rtl_inline_style_cleanup=rtl_inline_style_cleanup,
            )
            gender = unit.tags.get("__review_arabic_gender__") and arabic_ambiguous_gender_issue(
                unit.text, visible, source_language=source_resolution.resolved)
            if gender and target_profile.arabic_gender_mode == "strict":
                severity = "warning"
            if severity == "ok":
                translations[unit.id] = candidate
                if gender and target_profile.arabic_gender_mode == "targeted":
                    contextually_verified_gender_ids.append(unit.id)
                return "accepted"
            if not strict:
                unresolved_review.append(retry_unit(unit, draft, strict=True))
                return "strict-needed"
            if gender and target_profile.arabic_gender_mode == "strict":
                unresolved_gender_ids.append(unit.id)
            return "skipped"

        def review_answer(unit, mode):
            # A failed optional review keeps the draft. It did not exhaust the primary translation.
            before = len(usage.unresolved_cue_ids)
            answer = translate_units(
                [unit], effective_source_language, target_language, reviewer.provider, reviewer.config,
                progress=progress, context_state=context_state.source_review_copy() if context_state else None,
                usage=usage, parallel=1, context_mode=mode)
            if len(usage.unresolved_cue_ids) > before:
                del usage.unresolved_cue_ids[before:]
                raise ValueError("unresolved review reply")
            return answer

        def review_one(unit: TranslationUnit, *, mode: str, strict: bool = False) -> None:
            phase = "strict" if strict else "ordinary"
            key = unit.id, phase
            previous = reviews.previous.get(key)
            if previous == "strict-needed":
                if reviews.previous.get((unit.id, "strict")) not in {"accepted", "skipped"}:
                    unresolved_review.append(retry_unit(unit, translations[unit.id], strict=True))
                return
            if previous in {"accepted", "skipped"}:
                return
            if reviews.retry == key:
                reviews.stopped = ""
                reviews.retry = None
            job_boundary()  # A pending stop must not reserve an unstarted review.
            if reviews.stopped or not reviewer.reserve():
                skipped_semantic_review_ids.append(unit.id)
                skipped_semantic_review_categories.add(reviews.stopped or "review-budget")
                if progress and not reviews.stopped:
                    progress(f"Review cue budget exhausted; retaining validated draft for cue {unit.id}")
                return
            # Persist each pass and its budget together before dispatch. If
            # saving the reply fails, this reservation still prevents a resend.
            record = {"id": unit.id, "pass": phase, "state": "reserved"}
            if resume:
                reviews.outcomes.append(record)
                save_progress(translations)
            if strict:
                usage.semantic_strict_retry_cue_count += 1
            else:
                usage.semantic_review_cue_count += 1
                if progress:
                    progress(f"Semantic review: checking cue {unit.id}")
            try:
                answer = review_answer(unit, mode)
            except ValueError:
                record["state"] = "skipped"
                skipped_semantic_review_ids.append(unit.id)
                skipped_semantic_review_categories.add("review-validation")
                if progress:
                    progress(f"Review response failed validation; retaining draft for cue {unit.id}")
            except ProviderError as exc:
                if exc.category in {"quota", "delivery-uncertain"}:
                    reviews.stopped = exc.category
                    if exc.category == "quota":
                        record["state"] = "quota"
                elif exc.category in skippable_review_failures:
                    record["state"] = "skipped"
                    if progress:
                        progress(
                            "Selective semantic review warning: retaining validated "
                            f"draft for cue {unit.id} after {exc.category} failure"
                        )
                else:
                    if resume:
                        record["state"] = "rejected"
                        save_progress(translations)
                    raise
                skipped_semantic_review_ids.append(unit.id)
                skipped_semantic_review_categories.add(exc.category)
            else:
                record["state"] = consider(unit, answer.get(unit.id, ""), strict=strict)
            if resume and record["state"] != "reserved":
                save_progress(translations)

        for ordinary_unit in ordinary_review_units:
            review_one(ordinary_unit, mode="smart")
        # Agreement suspects are isolated from translated context. Smart Check
        # passes only a bounded nearby source window inside the review payload.
        for gender_unit in gender_review_units:
            review_one(gender_unit, mode="none")
        if unresolved_review:
            if progress and not reviews.stopped:
                progress(f"Selective semantic review: strict retry for {len(unresolved_review)} cue(s) still failing QA")
            for strict_unit in unresolved_review:
                review_one(strict_unit, mode="smart", strict=True)
    if reviews.stopped:
        # Selection may change once earlier edits are restored. Retain the
        # interrupted cue even when it no longer appears in the new selection.
        if reviews.outcomes and reviews.outcomes[-1]["id"] not in skipped_semantic_review_ids:
            skipped_semantic_review_ids.insert(0, reviews.outcomes[-1]["id"])
        skipped_semantic_review_categories.add(reviews.stopped)
    if trace is not None:
        prior_skips = [uid for (uid, _), state in reviews.previous.items() if state == "skipped"]
        if prior_skips:
            skipped_semantic_review_categories.add("previously-skipped")
        trace["selective_review"] = {
            "review_policy": reviewer.summary(),
            "enabled": quality.selective_semantic_review or bool(review_units),
            "mode": "full" if quality.selective_semantic_review else (
                f"arabic-gender-{target_profile.arabic_gender_mode}" if review_units else "off"
            ),
            "cue_ids": [unit.id for unit in review_units],
            "request_made": reviewer.used_cues > review_passes_before,
            "strict_retry_ids": [unit.id for unit in unresolved_review] if review_units else [],
            "skipped_ids": [*prior_skips, *skipped_semantic_review_ids],
            "skip_categories": sorted(skipped_semantic_review_categories),
            "contextually_verified_gender_ids": contextually_verified_gender_ids,
            "unresolved_gender_ids": unresolved_gender_ids,
        }
    if reviews.stopped and (unresolved or any(u.id not in translations for u in doc.units)):
        raise RuntimeError("Validation failed: incomplete primary translation after review stopped.")
    # Refined LLM mode translates each inline-styled source span once on its own,
    # then uses that semantic anchor to put the original ASS placeholder pair
    # around the correct target phrase. This avoids preserving a tag while
    # accidentally moving emphasis to a different word during RTL reordering.
    style_requests = [r for r in style_requests if style_metadata[r.id][0] not in unresolved]
    style_alignment_count = 0
    if style_requests and not reviews.stopped:
        usage.style_alignment_span_count += len(style_requests)
        if progress:
            progress(f"Refined style alignment: checking {len(style_requests)} inline styled span(s)")
        span_start = len(usage.unresolved_cue_ids)
        style_results = translate_units(
            style_requests, effective_source_language, target_language, provider, run_cfg,
            progress=progress, context_state=None, usage=usage,
            parallel=1, context_mode="none",
        )
        failed_spans = set(usage.unresolved_cue_ids[span_start:])
        del usage.unresolved_cue_ids[span_start:]
        for request in style_requests:
            if request.id in failed_spans:
                continue
            unit_id, opening, closing = style_metadata[request.id]
            before = translations.get(unit_id, "")
            after = align_protected_style_translation(
                before, opening, closing, style_results.get(request.id, ""),
            )
            if after != before:
                translations[unit_id] = after
                style_alignment_count += 1
    if trace is not None:
        trace["styled_span_alignment"] = {
            "enabled": bool(style_requests) and not reviews.stopped,
            "span_count": len(style_requests),
            "realigned_count": style_alignment_count,
        }
    from nyx_ai_translator.pipeline.edge_breaks import displaced_edge_break

    def normalized(values):
        # Apply the same repairs to fresh, resumed and retried model text.
        return {
            u.id: values[u.id] if u.id in work.protected else strip_rtl_inline_style_placeholders(
                u, normalize_rtl_terminal_punctuation(
                    u.text, refine_arabic_media_translation(
                        u.text, values.get(u.id, u.original_text), target_language,
                    ), target_language,
                ), target_language, rtl_inline_style_cleanup,
            ) for u in doc.units
        }

    def render(values, strict):
        intended: dict[str, str] = {}
        text = rebuild_subtitle_for_target(doc, values, target_language, rtl_inline_style_cleanup, expected=intended)
        displaced = any(displaced_edge_break(u, values[u.id]) for u in doc.units)
        qa = evaluate_multilingual_qa(doc, text, source_language=source_resolution.resolved,
            target_language=target_language, mixed_source=source_resolution.mixed, target_profile=target_profile.name)
        validation = validate_output(doc, text, target_language, source_language=source_resolution.resolved,
            mixed_source=source_resolution.mixed, target_profile=target_profile.name, multilingual_qa=qa,
            approved_ids=work.protected,
            strict_script_qa=strict, rtl_inline_style_cleanup=rtl_inline_style_cleanup,
            style_reference=reference(values) if styled_ids else None, expected_payloads=None if displaced else intended)
        if displaced:
            validation.ok = False
            validation.errors.append("empty protected display line")
        return text, qa, validation, intended

    translations = normalized(translations)
    output, multilingual_qa, result, intended = render(translations, script_repair)
    structural_cue_fallbacks = []
    if result.errors and all(e.startswith("subtitle styling/control sequence changed") for e in result.errors):
        # Only remove invented emphasis on plain cues. The full document must
        # validate before we retain this local correction.
        trial = dict(translations)
        for u in doc.units:
            if u.id not in work.protected and not pipeline_qa.presentation_control_sequence(u.original_text):
                trial[u.id] = pipeline_qa.strip_inline_emphasis(translations[u.id])
        if trial != translations:
            checked = render(trial, script_repair)
            if checked[2].ok:
                translations = trial
                output, multilingual_qa, result, intended = checked
                if resume:
                    save_progress(translations)
    if (not reviews.stopped and any(e.startswith(pipeline_qa.STYLE_ERRORS) for e in result.errors)
            and all(e.startswith((*pipeline_qa.STYLE_ERRORS, "output contains unresolved internal subtitle placeholder"))
                    for e in result.errors)):
        rendered = parse_subtitle_text(output, doc.output_ext)
        structural_cue_fallbacks = [s.id for s, t in zip(reference(translations).units, rendered.units)
                                    if pipeline_qa.cue_structure_changed(s, t, rtl_inline_style_cleanup)]
        if 0 < len(structural_cue_fallbacks) < len(doc.units) and work.protected.isdisjoint(structural_cue_fallbacks):
            trial = {**translations, **{u.id: u.text for u in doc.units if u.id in structural_cue_fallbacks}}
            checked = render(trial, script_repair)
            if checked[2].ok:
                translations = trial
                output, multilingual_qa, result, intended = checked
                usage.unresolved_cue_ids.extend(uid for uid in structural_cue_fallbacks if uid not in unresolved)
                unresolved.update(structural_cue_fallbacks)
                if resume:
                    save_progress(translations)
    if not result.ok and doc.units and not reviews.stopped:
        wraps = {u.id for u in doc.units if displaced_edge_break(u, translations[u.id])}
        ids, leaks, bound = pipeline_qa.final_repair_ids(doc, translations, output, result, multilingual_qa, wraps, render)
        retry_units = list(pipeline_quality.final_repair_units(
            doc, translations, ids - unresolved - work.protected, leaks, bound, wraps, glossary))
        if retry_units:
            retry_ids = {u.id for u in retry_units}
            usage.semantic_strict_retry_cue_count += len(retry_ids & (leaks | bound))
            if trace is not None and wraps & retry_ids:
                trace["protected_wrap_recovery"] = {"cue_ids": [u.id for u in retry_units if u.id in wraps],
                                                    "action": "targeted-validation-retry"}
            if progress:
                progress(f"Quality assurance failed; retrying {len(retry_units)} affected cue(s) with smaller chunks")
            retry_result = translate_units(retry_units, effective_source_language, target_language, provider, run_cfg,
                                           retry_smaller=True, progress=progress, context_state=context_state, usage=usage)
            translations.update({k: v for k, v in pipeline_scheduler.accepted_text(retry_result).items() if k in retry_ids})
            unresolved.update(usage.unresolved_cue_ids[unresolved_start:])
            translations = normalized(translations)
        # Only Refined/Pro make persistent script leakage fatal.
        if retry_units or (script_repair and not strict_script_qa and multilingual_qa.unexpected_script_ids):
            output, multilingual_qa, result, intended = render(translations, strict_script_qa)
        if (retry_units and bound and result.errors
                and all(e.startswith("Arabic bound morphology remains after repair:") for e in result.errors)):
            translations = recover_break_only_morphology(
                doc, translations, effective_source_language, target_language, provider, run_cfg,
                progress=progress, context_state=context_state, usage=usage,
                excluded=unresolved | work.protected | {u.id for u in doc.units if u.id not in bound})
            translations = normalized(translations)
            output, multilingual_qa, result, intended = render(translations, strict_script_qa)
        if resume:
            save_progress(translations, result.warnings)
    style_profile = str(run_cfg["general"].get("style_profile") or "off").strip().casefold()
    shortened_ids: list[str] = []
    if style_profile not in {"off", "netflix-arabic"}:
        raise ValueError("style profile must be off or netflix-arabic")
    if bool(run_cfg["general"].get("shorten_long_dialogue")):
        if style_profile != "netflix-arabic":
            raise ValueError("shortening long dialogue needs the Netflix-Arabic style profile")
        if result.ok and not reviews.stopped and target_is_arabic(target_language) and provider != "free":
            before_shortening = dict(translations)
            translations, shortening = shorten_long_dialogue(
                doc, translations, effective_source_language, target_language, provider, run_cfg,
                progress=progress, usage=usage,
                excluded=unresolved | work.protected, glossary=terms,
            )
            if shortening["accepted"]:
                trial_output, trial_qa, check, trial_payloads = render(translations, strict_script_qa)
                leaked = set(trial_qa.unexpected_script_ids) - set(multilingual_qa.unexpected_script_ids)
                if leaked:
                    for uid in leaked:
                        translations[uid] = before_shortening[uid]
                    trial_output, trial_qa, check, trial_payloads = render(translations, strict_script_qa)
                if check.ok:
                    output, multilingual_qa, result, intended = trial_output, trial_qa, check, trial_payloads
                    shortened_ids = [uid for uid in shortening["accepted_ids"] if uid not in leaked]
                else:
                    translations = before_shortening
                reverted = shortening["accepted"] - len(shortened_ids)
                if reverted:
                    shortening["reverted_by_validation"] = reverted
                    shortening["kept_in_full"]["validation"] = reverted
                    shortening.update(accepted=len(shortened_ids), accepted_ids=shortened_ids)
            if trace is not None:
                trace["dialogue_shortening"] = shortening
            if progress:
                progress(f"Optional shortening: {shortening['accepted']} of {shortening['asked']} over-long dialogue "
                         f"line(s) shortened; the rest kept in full")
    reflowed_ids: tuple[str, ...] = ()
    if result.ok and bool(run_cfg["general"].get("reflow_target", False)):
        translations, reflowed_ids = reflow_translations(
            doc, translations, readability_profile,
        )
        translations = {
            unit.id: strip_rtl_inline_style_placeholders(
                unit,
                normalize_rtl_terminal_punctuation(
                    unit.text,
                    translations.get(unit.id, unit.original_text),
                    target_language,
                ),
                target_language,
                rtl_inline_style_cleanup,
            )
            for unit in doc.units
        }
        output, multilingual_qa, result, intended = render(translations, strict_script_qa)
        if not result.ok:
            raise RuntimeError(
                "Target reflow violated subtitle structure: "
                + "; ".join(result.errors)
            )
    if structural_cue_fallbacks and result.ok:
        result.warnings.append("Kept source text after cue styling damage; review cue(s): " + ", ".join(structural_cue_fallbacks))
    if unresolved_gender_ids:
        result.warnings.append("Arabic gender safeguard could not confidently repair cue(s): " + ", ".join(unresolved_gender_ids))
    if progress and result.warnings:
        for warning in result.warnings:
            progress(f"Warning: {warning}")
    professional_qa = professional_subtitle_qa(
        doc,
        translations,
        mode=str(run_cfg["general"].get("qa_mode", "normal")),
        target_language=target_language,
        profile=readability_profile, multilingual_qa=multilingual_qa,
    )
    # Only final, local reports see uncertain speaker-name matches.
    if not source_resolution.mixed and (trace is not None or review_csv):
        from nyx_ai_translator.pipeline.address_check import address_issues
        notes = address_issues(doc.units, translations, source_language=source_resolution.resolved,
                               target_language=target_language, glossary=glossary, scope="local")
        if notes:
            professional_qa = dataclass_replace(professional_qa, issues=professional_qa.issues + tuple(
                ProfessionalQaIssue(uid, "translation", "info", "possible-name", note)
                for uid, messages in notes.items() for note in messages))
    from nyx_ai_translator.pipeline.style_profile import profile_issues
    style_issues = profile_issues(doc, translations, target_language, style_profile) + [
        {"unit_id": cue_id, "category": "translation", "severity": "warning", "code": "style-shortened",
         "message": "Netflix-Arabic style: shortened automatically (one try); check that the meaning is unchanged"}
        for cue_id in shortened_ids]
    if style_issues:
        professional_qa = dataclass_replace(professional_qa, issues=professional_qa.issues + tuple(
            ProfessionalQaIssue(i["unit_id"], i["category"], i["severity"], i["code"], i["message"])
            for i in style_issues))
    from nyx_ai_translator.pipeline.dismissed import issue_note, load_dismissed, note_dismissed
    dismissed_keys = load_dismissed()
    if dismissed_keys and professional_qa.issues:
        # Phase 24 Gate 9: a warning the user dismissed for this same line stays dismissed.
        source_by_id = {u.id: u.original_text for u in doc.units}
        final_units = parse_subtitle_text(output, path.suffix.lower()).units
        final_by_id = {u.id: v.original_text for u, v in zip(doc.units, final_units)}
        kept_issues = tuple(i for i in professional_qa.issues if not note_dismissed(
            dismissed_keys, target_language, source_by_id.get(i.cue_id, ""), final_by_id.get(i.cue_id, ""),
            issue_note(i.origin, i.code, i.message)))
        if trace is not None:
            trace["dismissed_warnings_hidden"] = len(professional_qa.issues) - len(kept_issues)
        professional_qa = dataclass_replace(professional_qa, issues=kept_issues)
    if trace is not None:
        trace["style_profile"] = {"name": style_profile, "warnings": len(style_issues)}
        trace["multilingual_qa"] = multilingual_qa.as_dict()
        trace["professional_qa"] = professional_qa.as_dict()
        source_by_id = {unit.id: unit.text for unit in doc.units}
        failed_closed = list(dict.fromkeys(usage.unresolved_cue_ids[unresolved_start:]))
        trace["output_checks"] = {
            "re_asked_cue_count": usage.output_guard_retry_cue_count,
            "same_size_retry_count": usage.same_size_retry_count,
            "failed_closed_cue_ids": failed_closed,
            "still_untranslated_ids": [i for i in failed_closed if translations.get(i) == source_by_id.get(i)],
        }
        trace["target_reflow"] = {
            "enabled": bool(run_cfg["general"].get("reflow_target", False)),
            "changed_count": len(reflowed_ids),
            "changed_ids": list(reflowed_ids),
        }
    if progress:
        qa_detail = multilingual_qa.expected_script or multilingual_qa.detected_language or "not-evaluated"
        progress(f"Multilingual QA: {multilingual_qa.status} ({qa_detail})")
    if memory_path:
        proposed = withheld = conflicts = 0
        from nyx_ai_translator.pipeline.output_guards import cue_issues as output_cue_issues
        with TranslationMemory(Path(memory_path), batch_writes=True) as memory:
            if result.ok:
                for index, unit in enumerate(doc.units):
                    if unit.id in unresolved or "__verbatim__" in unit.tags or output_cue_issues(unit.text, translations[unit.id], target_language):
                        withheld += 1  # Phase 24 Gate 2: a line failing an output check never enters memory
                        continue
                    if unit.id in work.protected:
                        continue
                    entry_id = memory.propose(unit.text, translations[unit.id], effective_source_language,
                                              normalize_language(target_language), work.memory_context(index))
                    conflicts += entry_id is None
                    proposed += entry_id is not None
            memory_counts = memory.status_counts()
        if trace is not None:
            trace["translation_memory"].update(proposed=proposed, proposal_conflicts=conflicts,
                                               withheld_by_output_checks=withheld, status_counts_after=memory_counts)
        if progress and memory_counts["proposed"] and not memory_counts["approved"]:
            progress(
                "Translation memory notice: entries are proposed but none are approved; "
                "SubNyx will not reuse them until they are reviewed and approved."
            )
    wrapped = 0
    if styled_ids:
        omitted_ids = [u.id for u in doc.units if u.id in styled_ids and any(
            op not in translations.get(u.id, "") for _, op, _ in sentence_style.plan(u).spans)]
        if trace is not None:
            trace["sentence_first"] = {"eligible_ids": sorted(styled_ids), "omitted_style_ids": omitted_ids}
        if omitted_ids:
            notice = "Inline styling omitted; review cue(s): " + ", ".join(omitted_ids)
            result.warnings.append(notice)
            if progress:
                progress("Warning: " + notice)
    if model_names:
        if name_pairs and name_mode == "model-parentheses":
            # Backup only when the user gave a cast list: approved names the model left unwrapped get the same
            # parentheses locally (0 tokens). format_names never wraps a name that already sits in brackets.
            translations, wrapped = format_names(doc.units, translations, name_pairs, "parentheses",
                                                 unresolved)
        if trace is not None:
            trace["character_names"] = {"mode": name_mode, "method": "model-prompt", "cast_backup_wrapped": wrapped,
                                        "approved_pairs": len(name_pairs)}
        if progress:
            progress("Character names: the translator writes names in the chosen style"
                     + (f"; {wrapped} missed cast name(s) wrapped from your cast list." if wrapped else "."))
    elif name_mode in MARKS:
        translations, wrapped = format_names(doc.units, translations, name_pairs, name_mode, unresolved)
        if trace is not None:
            trace["character_names"] = {"mode": name_mode, "wrapped": wrapped, "approved_pairs": len(name_pairs)}
        if progress:
            progress(f"Character name formatting: {wrapped} mention(s) wrapped from {len(name_pairs)} approved name(s)")
    bilingual = bool(run_cfg["general"].get("bilingual_output", False))
    if bilingual:
        translations = bilingual_translations(doc, translations)
    if bilingual or wrapped:
        intended = {}
        output = rebuild_subtitle_for_target(doc, translations, target_language, rtl_inline_style_cleanup, expected=intended)
        if trace is not None and bilingual:
            trace["bilingual_output"] = {"enabled": True, "extra_provider_requests": 0}
    output = finalize_output(doc, output, intended, target_language, run_cfg["general"], trace, result,
                             validated=not (bilingual or wrapped))
    if reviews.stopped:
        job_boundary()
        if job_control := run_cfg["_runtime"].get("job_control"):
            job_control.checkpoint()
        if not result.ok:
            raise RuntimeError("Validation failed: " + "; ".join(result.errors))
    if counter:
        counter.merge(translations, unresolved, "saving" if result.ok else "qa")
    try:
        out_path = _publish_translation(
            path, base, target_language, doc.output_ext if result.ok else f".failed{doc.output_ext}",
            output, replace_output, progress, cfg, intents, output_parent,
        )
    except OSError as exc:
        if failure := _publication_failure(exc, len(doc.units)):
            if trace is not None:
                trace["publication_failure"] = failure
            if progress:
                try:
                    receipt = {**usage.as_dict(), **failure}
                    receipt["provider"] = usage.provider or provider
                    receipt["model"] = usage.model or provider_model_name(receipt["provider"], run_cfg) or None
                    progress("usage: " + json.dumps(redact_value(receipt, collect_secret_values(run_cfg))))
                except Exception:
                    pass  # A disconnected sink must not replace the original save error.
        raise
    evidence = publication.result()
    if reviews.stopped:
        uncertain = reviews.stopped == "delivery-uncertain"
        reason = {
            "delivery-uncertain": "Review delivery is uncertain. The request may have been billed. Check provider usage before retrying.",
            "quota": "The provider rejected optional review due to quota.",
            "rejected": "The provider rejected the optional review. Check the provider settings.",
        }[reviews.stopped]
        notice = redact_text(
            f"Subtitle saved — review incomplete. {reason} Further provider work was skipped. Saved to {out_path}",
            collect_secret_values(cfg),
        )
        result.warnings.append(notice)
        professional_qa = dataclass_replace(professional_qa, issues=professional_qa.issues + tuple(
            ProfessionalQaIssue(uid, "pipeline", "warning", "review-incomplete", notice)
            for uid in skipped_semantic_review_ids))
        if trace is not None:
            trace["review_incomplete"] = {"category": reviews.stopped, "cue_ids": skipped_semantic_review_ids,
                                          "unknown_charge": uncertain, "message": notice}
            trace["professional_qa"] = professional_qa.as_dict()
            if review_mode:
                trace["best_review"] = {"mode": review_mode, "state": "skipped", "requests": 0}
        evidence.warn(notice, progress)
    job_candidates(glossary_candidates, context_state, effective_source_language, target_language)
    if context_state:
        context_state.report_usage(trace, progress)
    def companion_warning(kind: str, error: Exception) -> None:
        message = redact_text(
            f"Saved subtitle at {out_path}. Could not save {kind} ({type(error).__name__}). "
            "Keep the subtitle. Do not rerun translation for this report.", collect_secret_values(cfg),
        )
        evidence.warn(message, progress)

    if glossary_candidates:
        try:
            glossary_path = publication.json_artifact(
                "glossary", out_path.with_suffix(".glossary.json"), glossary_candidates,
            )
        except PipelineJobStopped:
            raise
        except Exception as exc:
            companion_warning("glossary JSON", exc)
        else:
            if progress:
                progress(f"Saved proposed glossary candidates: {glossary_path}")
    if review_csv:
        requested = Path(review_csv) if isinstance(review_csv, (str, Path)) else out_path.with_suffix(".review.csv")
        generated = review_csv is True or requested == evidence.generated_review
        try:
            review_path = write_review_csv(
                requested, doc, translations, result, provider,
                target_language=target_language, source_language=source_resolution.resolved,
                mixed_source=source_resolution.mixed, professional_qa=professional_qa,
                rtl_inline_style_cleanup=rtl_inline_style_cleanup,
                style_reference=reference(translations) if styled_ids else None,
                generated=generated, protected=(*_protected_inputs(path, base, cfg), out_path),
            )
        except PipelineJobStopped:
            raise
        except Exception as exc:
            companion_warning("review CSV", exc)
        else:
            if progress:
                progress(f"Saved review CSV: {review_path}")
    if trace is not None and evidence.warnings:
        trace["publication_warnings"] = list(evidence.warnings)
    if progress:
        progress(f"Saved translated subtitle: {out_path}" if result.ok else f"Saved failed output: {out_path}")
    report_comparison(run_estimate, usage, usage_before, trace, progress)
    if result.ok and review_mode and not reviews.stopped:
        review_source = path
        if output_base is not None and output_base.resolve() != path.resolve():
            # Extracted/OCR text is temporary; review a kept copy so Review can open the suggestions.
            review_source = keep_review_source(path)
            if progress:
                progress(f"Review source kept for Review: {review_source}")
        best = run_full_review(review_source, out_path, run_cfg, source_language=source_resolution.resolved or "",
                               target_language=target_language, progress=progress, mode=review_mode,
                               provider_usage=usage, profile=readability_profile,
                               style_reference=reference(translations) if styled_ids else None)
        best["review_source"] = str(review_source)
        if trace is not None:
            trace["best_review"] = best
    if progress:
        progress("usage: " + json.dumps(usage.as_dict(), ensure_ascii=False))
    if not result.ok:
        prefix = (
            "Quality assurance failed"
            if any("script leakage" in error for error in result.errors)
            else "Validation failed"
        )
        raise publication.ValidationFailure(prefix + ": " + "; ".join(result.errors), out_path)
    return out_path


def is_translated_target_file(path: Path, target_language: str) -> bool:
    stem = path.stem.casefold()
    if re.search(r"\.(?:failed|partial)(?:\.|$)", stem):
        return True
    # Translation writes text subtitles, never a video or a PGS stream.
    if path.suffix.lower() not in SUPPORTED_SUBTITLES:
        return False
    match = re.search(r"\.([a-z][a-z0-9_-]*)(?:\.\d+)?(?:\.reviewed(?:-\d+)?)?$", stem)
    # Bare HI is also an accessibility flag. Require evidence for a short Hindi output.
    if stem.endswith(".hi"):
        return normalize_language(target_language) == "hi" and bool(credits.file_provenance(path))
    return bool(match and normalize_language(match[1]) == normalize_language(target_language))


def discover_batch_inputs(
    folder: Path, target_language: str, recursive: bool = False, index: FolderIndex | None = None,
    *, explicit: bool = False,
) -> list[Path]:
    if not folder.is_dir():
        raise ValueError(f"Folder not found: {folder}")
    index = index or FolderIndex(folder, recursive)
    supported = SUPPORTED_SUBTITLES | IMAGE_SUBTITLE_EXTENSIONS | VIDEO_EXTENSIONS
    return sorted(
        (path for path in index.all_files(include_disc=explicit)
         if path.suffix.lower() in supported and not is_translated_target_file(path, target_language)),
        key=lambda path: str(path).lower(),
    )


def requested_source_languages(source_language: str, preferred_languages: list[str] | None = None) -> list[str]:
    """Languages a folder source should be in: the chosen source language, else preferred ones."""
    if source_language and normalize_language(source_language) != "auto":
        return [source_language]
    return list(preferred_languages or ["en"])


@dataclass
class FolderPlan:
    """One scan of a folder: its directory index and one source per episode."""

    index: FolderIndex
    episodes: list[EpisodePlan]

    @property
    def queued(self) -> list[Path]:
        return [plan.chosen for plan in self.episodes if plan.chosen is not None]

    def not_queued(self) -> dict[Path, str]:
        return {path: reason for plan in self.episodes for path, reason in plan.not_queued}


def plan_folder_inputs(
    folder: Path,
    target_language: str,
    *,
    recursive: bool = False,
    source_language: str = "auto",
    preferred_languages: list[str] | None = None,
    probe: Callable[[Path], list[SubtitleTrack]] | None = None,
    index: FolderIndex | None = None,
) -> FolderPlan:
    """Scan once and choose one source per episode (shared by preview, inspect and runs)."""
    index = index or FolderIndex(folder, recursive)
    inputs = discover_batch_inputs(folder, target_language, recursive, index=index)
    cache: dict[Path, list[SubtitleTrack]] = {}

    def cached_probe(path: Path) -> list[SubtitleTrack]:
        if path not in cache:
            cache[path] = list((probe or ffprobe_subtitle_tracks)(path))
        return cache[path]

    episodes = plan_episode_sources(
        inputs, requested_source_languages(source_language, preferred_languages), cached_probe,
        target_language=target_language, language_of=subtitle_content_language,
    )
    return FolderPlan(index, episodes)


def subtitle_content_language(path: Path) -> str | None:
    """Confident language of a subtitle file's text (for names without a language code)."""
    try:
        units = parse_subtitle_text(read_subtitle_text(path).text, path.suffix.lower()).units
    except (OSError, ValueError):
        return None
    return content_language(units)


def valid_existing_translation(
    path: Path,
    target_language: str,
    *,
    require_language_evidence: bool = True,
    expected_digest: str | None = None,
) -> bool:
    doc = credits.existing_document(path) if path.suffix.lower() in SUPPORTED_SUBTITLES else None
    return bool(doc and doc.units and (expected_digest is None or doc.source_sha256 == expected_digest)
                and (not require_language_evidence or _matches_target(doc, target_language)))


def _matches_target(doc, target_language):
    dialogue = doc.units[1:] if credits.authored_credit_id(doc) else doc.units
    return _matches_target_dialogue(dialogue, target_language)


def _matches_target_dialogue(dialogue, target_language):
    if not dialogue:
        return False
    resolution = resolve_source_language("auto", dialogue)
    target = normalize_language(target_language).casefold().split("-", 1)[0]
    detected = (resolution.resolved or "").casefold().split("-", 1)[0]
    # Skipping an existing output is a destructive optimization: require
    # positive language evidence instead of accepting unknown or merely
    # script-compatible text (Persian/Urdu also use Arabic script).
    return bool(
        detected
        and resolution.confidence >= 0.65
        and not resolution.mixed
        and detected == target
    )


EXISTING_SUBTITLE_POLICIES = ("nyx-only", "any-valid", "never-skip")
DEFAULT_EXISTING_SUBTITLE_POLICY = "nyx-only"


@dataclass(frozen=True)
class ExistingSubtitleDecision:
    """Whether a folder input is skipped because a target subtitle already exists.

    One function decides for the folder preview, folder execution, the CLI and
    machine clients, so a preview can never promise something a run does not do.
    """

    policy: str
    skip: bool
    path: Path | None
    reason: str
    nyx_outputs: tuple[Path, ...] = ()
    other_subtitles: tuple[Path, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "policy": self.policy, "skip": self.skip,
            "path": str(self.path) if self.path else None, "reason": self.reason,
            "nyx_outputs": [str(p) for p in self.nyx_outputs],
            "other_subtitles": [str(p) for p in self.other_subtitles],
        }


def existing_subtitle_decision(
    input_path: Path,
    target_language: str,
    output_ext: str | None = None,
    policy: str = DEFAULT_EXISTING_SUBTITLE_POLICY,
    siblings: Iterable[Path] | None = None,
    verified_output: Callable[[Path, str], bool] | None = None,
    *, bilingual: bool | None = None,
) -> ExistingSubtitleDecision:
    """Apply an existing-subtitle policy to one folder input.

    ``nyx-only``: skip only when SubNyx's own complete output exists; downloaded
    subtitles stay untouched and SubNyx adds its own file beside them.
    ``any-valid``: also skip when one valid, complete subtitle (or several
    identical ones) exists. ``never-skip``: always translate. Existing files are
    never modified; new output takes the next free numbered name.
    With no layout requested, recognize either complete layout.
    """
    policy = str(policy or DEFAULT_EXISTING_SUBTITLE_POLICY).strip().casefold()
    if policy not in EXISTING_SUBTITLE_POLICIES:
        raise ValueError(f"existing-subtitle policy must be one of: {', '.join(EXISTING_SUBTITLE_POLICIES)}")
    target = normalize_language(target_language)
    extensions = {output_ext.lower()} if output_ext else SUPPORTED_SUBTITLES
    base = re.escape(strip_known_language_suffix(input_path.stem))
    pattern = re.compile(rf"{base}\.([a-z][a-z0-9_-]*)(?:\.(\d+))?", re.I)
    matches = []
    # ``siblings`` comes from the scan's directory index (one listing per folder);
    # without it the folder is listed here, as before.
    listed = siblings is not None
    for path in (siblings if siblings is not None else input_path.parent.iterdir()):
        if path.suffix.lower() not in extensions or path == input_path:
            continue
        match = pattern.fullmatch(path.stem)
        if match and normalize_language(match[1]) == target and (listed or path.is_file()):
            matches.append(path)
    matches.sort(key=lambda p: (len(p.name), p.name.casefold(), p.name))

    documents = {path: credits.existing_document(path) for path in matches}
    paired: set[Path] = set()
    raw_source: SubtitleDocument | None = None
    external = input_path.suffix.lower() in SUPPORTED_SUBTITLES

    def complete_for_input(candidate: Path) -> bool:
        nonlocal raw_source
        output = documents[candidate]
        if not output:
            return False
        if not external:
            return not bilingual and _matches_target(output, target_language)
        if raw_source is None:
            try:
                decoded = read_subtitle_text(input_path)
                raw_source = parse_subtitle_text(decoded.text, input_path.suffix.lower())
                raw_source.source_sha256 = decoded.source_sha256
            except (ValueError, OSError):
                return False

        def times(units):
            return [(u.tags.get("__start__"), u.tags.get("__end__")) for u in units]
        try:
            source = credits.source_for_alignment(raw_source, output)
        except ValueError:
            return False
        aligned = credits.aligned_units(source, output)
        if not source.units or times(source.units) != times(aligned):
            return False
        targets = credits.bilingual_targets(source, output, aligned)
        if targets is None:
            return not bilingual and _matches_target(output, target_language)
        paired.add(candidate)
        return bilingual is not False and _matches_target_dialogue(targets, target_language)

    generated = {p: doc and (credits.provenance(doc) or (verified_output and verified_output(p, doc.source_sha256)))
                 for p, doc in documents.items()}
    nyx_outputs = tuple(p for p in matches if generated[p])
    others = tuple(p for p in matches if not generated[p])

    def decide(skip: bool, path: Path | None, reason: str) -> ExistingSubtitleDecision:
        if skip and path is not None and path in paired:
            output = documents[path]
            try:
                if (not raw_source or not output or file_sha256(input_path) != raw_source.source_sha256
                        or file_sha256(path) != output.source_sha256):
                    return decide(False, None, "subtitle changed during verification; translating" + kept)
            except OSError:
                return decide(False, None, "could not verify the current subtitle; translating" + kept)
        return ExistingSubtitleDecision(policy, skip, path, reason, nyx_outputs, others)

    kept = f"; kept unchanged: {', '.join(p.name for p in matches)}" if matches else ""
    if policy == "never-skip":
        return decide(False, None, "never-skip: translating" + kept)
    if not matches:
        return decide(False, None, f"no existing {target} subtitle")
    if bilingual and not external:
        return decide(False, None, "cannot verify bilingual pairs without a source subtitle; translating" + kept)
    # Nyx's own earlier output is positive evidence of an accepted translation.
    # Without this, a downloaded subtitle beside it made every candidate set
    # "ambiguous", so each folder rerun paid again and wrote .ar.3, .ar.4, ...
    own = [p for p in nyx_outputs if complete_for_input(p)]
    if own:
        try:
            chosen = max(own, key=lambda p: (p.stat().st_mtime, p.name))
        except OSError:
            return decide(False, None, "could not verify the current subtitle; translating" + kept)
        return decide(True, chosen, f"SubNyx output already exists: {chosen.name}")
    if policy == "nyx-only":
        if others:
            return decide(False, None, "no complete SubNyx output; SubNyx adds its own file beside "
                          + ", ".join(p.name for p in others) + " (kept unchanged)")
        return decide(False, None, "earlier SubNyx output is incomplete; translating again" + kept)
    first = matches[0]
    if not complete_for_input(first):
        return decide(False, None, f"existing {first.name} is incomplete or invalid; translating" + kept)
    # Only skip multiple plausible candidates if they are identical. Never
    # choose silently between edited versions, incomplete files or formats.
    if len(matches) > 1:
        if len({doc.source_sha256 if doc else None for doc in documents.values()}) != 1:
            return decide(False, None, "several different existing subtitles; translating" + kept)
    return decide(True, first, f"valid existing subtitle: {first.name}")


def existing_translation_for(
    input_path: Path, target_language: str, output_ext: str | None = None,
    policy: str = "any-valid",
) -> Path | None:
    """Existing subtitle that would cause a skip under ``policy`` (default: any valid one)."""
    return existing_subtitle_decision(input_path, target_language, output_ext, policy).path


def _retain_ocr_source(working: Path, base: Path, review_csv: bool | Path, *, review_only: bool = False) -> Path:
    """Publish a separate copy. The translator always reads the stable private input."""
    from nyx_ai_translator.reports.editing import publish_translation_no_clobber

    requested = base.with_name(f"{working.stem}.review.srt" if review_only else working.name)
    content = working.read_bytes()
    with abandoned.ocr_stage(requested.parent, content) as registered:
        for number in count(1):
            name = requested.name if number == 1 else f"{requested.stem}.{number}.srt"
            candidate = requested.with_name(name)
            _check_review_path(review_csv, candidate)
            registered.verify(content)
            if not os.path.samestat(registered.parent, candidate.parent.stat()):
                raise OSError("OCR publication directory changed")
            try:
                registered.commit(candidate, publish_translation_no_clobber)
            except FileExistsError:
                try:
                    info = candidate.lstat()
                    if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                            and info.st_size == len(content)):
                        with candidate.open("rb") as existing:
                            if (os.path.samestat(info, os.fstat(existing.fileno()))
                                    and existing.read(len(content) + 1) == content):
                                return candidate
                except OSError:
                    pass  # Leave unreadable or concurrently replaced candidates alone.
                continue
            registered.verify(content, candidate)
            registered.player_permissions(candidate)
            return candidate
    raise OSError("Could not retain OCR source")


def _ocr_input_config(cfg: dict[str, Any], prepared: PreparedEstimateInput | None = None) -> dict[str, Any]:
    return {**cfg, "general": {**cfg["general"], "input_encoding": "utf-8-sig"},
            "_runtime": {**(cfg.get("_runtime") or {}), "ocr_input": True,
                         "ocr_unresolved": prepared.ocr_unresolved if prepared else 0}}


def translate_external_image_subtitle(
    source_sup: Path,
    source_language: str,
    target_language: str,
    provider: str,
    cfg: dict[str, Any],
    *,
    overwrite: bool = False,
    resume: bool = False,
    checkpoint_dir: Path | None = None,
    review_csv: bool | Path = False,
    progress: Callable[[str], None] | None = None,
    trace: dict[str, Any] | None = None,
    usage: ProviderUsage | None = None,
) -> Path:
    """OCR and translate an external Blu-ray PGS/SUP subtitle stream."""
    _preflight_review(review_csv, source_sup, target_language, cfg, overwrite)
    if source_sup.suffix.casefold() != ".sup":
        raise ValueError("External image subtitles currently require a Blu-ray PGS .sup file")
    if not source_sup.is_file():
        raise FileNotFoundError(f"External image subtitle not found: {source_sup}")
    ocr_cfg = OcrSettings.from_mapping(cfg.get("ocr")).as_dict()
    if not ocr_cfg["enabled"]:
        raise RuntimeError(
            "needs-ocr: external PGS/SUP subtitle selected. Enable Standard SubNyx OCR and specify "
            "the visible image language (menu: External image subtitle; CLI: --ocr --ocr-language English)."
        )
    language_hint = str(ocr_cfg.get("language") or "und")
    track = SubtitleTrack(
        global_index=0, subtitle_ordinal=0, matroska_track_id=None,
        codec="hdmv_pgs_subtitle", language=language_hint,
        title="External PGS/SUP",
    )
    from nyx_ai_translator.ocr.languages import resolve_ocr_language

    if resume and checkpoint_dir is None:
        checkpoint_dir = source_sup.parent / ".nyx-progress"
    with _private_workspace("translation") as workspace:
        from nyx_ai_translator.ocr.pipeline import prepare_translation_ocr
        working = prepare_translation_ocr(
            source_sup, source_sup, workspace, track, managed_ocr_settings(ocr_cfg, cfg, config_dir()),
            review_csv, progress, trace,
        )
        effective_source = source_language
        if source_language.casefold() == "auto":
            effective_source = resolve_ocr_language(language_hint, "und").code
        if trace is not None:
            trace.update({"input_type": "external-image-subtitle", "source_path": str(source_sup)})
        return translate_subtitle_file(
            working, effective_source, target_language, provider, _ocr_input_config(cfg), output_base=source_sup,
            overwrite=overwrite, resume=resume, checkpoint_dir=checkpoint_dir,
            review_csv=review_csv, progress=progress, trace=trace, usage=usage,
            metadata_language=language_hint,
        )


def translate_video_file(
    video: Path,
    source_language: str,
    target_language: str,
    provider: str,
    cfg: dict[str, Any],
    track_choice: str | None = "auto",
    preferred_languages: list[str] | None = None,
    overwrite: bool = False,
    resume: bool = False,
    checkpoint_dir: Path | None = None,
    review_csv: bool | Path = False,
    progress: Callable[[str], None] | None = None,
    trace: dict[str, Any] | None = None,
    usage: ProviderUsage | None = None,
) -> Path:
    _preflight_review(review_csv, video, target_language, cfg, overwrite)
    ensure_embedded_dependencies(offer_install=False)
    tracks = ffprobe_subtitle_tracks(video)
    if not tracks:
        hint = ". Use --subtitle with an external subtitle file." if track_choice is None else ""
        raise RuntimeError("No embedded subtitle tracks found" + hint)
    if resume and checkpoint_dir is None:
        checkpoint_dir = video.parent / ".nyx-progress"
    with _private_workspace("translation") as temp_dir:
        # Only an omitted human CLI flag passes None. Existing callers
        # default to explicit auto, including its ordinal tie-break.
        selector: Callable = auto_select_subtitle_track
        if track_choice is None:
            track_choice = "auto"
            selector = partial(auto_select_subtitle_track, require_clear_choice=True)
        selected = media_extract.choose_track(
            video, tracks, temp_dir, source_language, track_choice, preferred_languages,
            selector, progress=progress, trace=trace,
        )
        if selected.kind == "image":
            _require_pgs(selected, cfg.get("ocr") or {})
        extracted, encoding = media_extract.prepare_track(extract_embedded_subtitle, video, selected, temp_dir, cfg)
        if trace is not None:
            trace.update({
                "input_type": "video",
                "selected_track": {
                    "global_index": selected.global_index, "subtitle_ordinal": selected.subtitle_ordinal,
                    "matroska_track_id": selected.matroska_track_id, "codec": selected.codec,
                    "language": selected.language, "title": selected.title, "kind": selected.kind,
                },
            })
        translation_source = extracted
        effective_source_language = source_language
        if selected.kind == "image":
            from nyx_ai_translator.ocr.pipeline import prepare_translation_ocr
            translation_source = prepare_translation_ocr(
                extracted, video, temp_dir, selected, managed_ocr_settings(cfg["ocr"], cfg, config_dir()),
                review_csv, progress, trace,
            )
            if source_language.casefold() == "auto":
                from nyx_ai_translator.ocr.languages import resolve_ocr_language
                effective_source_language = resolve_ocr_language(
                    cfg["ocr"].get("language", "auto"), selected.language,
                ).code
        return translate_subtitle_file(
            translation_source, effective_source_language, target_language, provider,
            _ocr_input_config(cfg) if selected.kind == "image" else
            {**cfg, "general": {**cfg["general"], "input_encoding": encoding}}, output_base=video,
            overwrite=overwrite, resume=resume, checkpoint_dir=checkpoint_dir,
            review_csv=review_csv, progress=progress,
            usage=usage,
            trace=trace,
            metadata_language=selected.language,
        )


def translate_input_file(
    input_path: Path,
    source_language: str,
    target_language: str,
    provider: str,
    cfg: dict[str, Any],
    track_choice: str | None = "auto",
    preferred_languages: list[str] | None = None,
    overwrite: bool = False,
    resume: bool = False,
    checkpoint_dir: Path | None = None,
    review_csv: bool | Path = False,
    progress: Callable[[str], None] | None = None,
    trace: dict[str, Any] | None = None,
    usage: ProviderUsage | None = None,
) -> Path:
    """Single Phase 1 translation pipeline entry point for every input mode."""
    _preflight_review(review_csv, input_path, target_language, cfg, overwrite)
    suffix = input_path.suffix.lower()
    input_mode = (
        "embedded-media" if suffix in VIDEO_EXTENSIONS
        else "image-subtitle" if suffix in IMAGE_SUBTITLE_EXTENSIONS
        else "text-subtitle" if suffix in SUPPORTED_SUBTITLES
        else "unsupported"
    )
    record_event(
        "pipeline",
        "translation.started",
        stage="translation",
        status="started",
        provider=normalize_provider_alias(provider),
        input_mode=input_mode,
        format=suffix or "none",
        target_count=1,
    )
    started = time.perf_counter()
    try:
        if suffix in VIDEO_EXTENSIONS:
            output = translate_video_file(
                input_path, source_language, target_language, provider, cfg,
                track_choice=track_choice, preferred_languages=preferred_languages,
                overwrite=overwrite, resume=resume, checkpoint_dir=checkpoint_dir,
                review_csv=review_csv, progress=progress,
                trace=trace,
                usage=usage,
            )
        elif suffix in IMAGE_SUBTITLE_EXTENSIONS:
            output = translate_external_image_subtitle(
                input_path, source_language, target_language, provider, cfg,
                overwrite=overwrite, resume=resume, checkpoint_dir=checkpoint_dir,
                review_csv=review_csv, progress=progress, trace=trace, usage=usage,
            )
        elif suffix in SUPPORTED_SUBTITLES:
            if trace is not None:
                trace.update({"input_type": "subtitle", "source_path": str(input_path)})
            output = translate_subtitle_file(
                input_path, source_language, target_language, provider, cfg,
                overwrite=overwrite, resume=resume, checkpoint_dir=checkpoint_dir,
                review_csv=review_csv, progress=progress,
                usage=usage,
                trace=trace,
            )
        else:
            raise ValueError(f"Unsupported input file: {input_path}")
    except Exception as exc:
        record_exception(
            "pipeline",
            "translation.failed",
            exc,
            stage="translation",
            provider=normalize_provider_alias(provider),
            input_mode=input_mode,
            format=suffix or "none",
        )
        raise
    record_event(
        "pipeline",
        "translation.completed",
        stage="translation",
        status="completed",
        provider=normalize_provider_alias(provider),
        input_mode=input_mode,
        format=output.suffix.casefold(),
        output_count=1,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    return output






def translate_folder(
    folder: Path,
    source_language: str,
    target_language: str,
    provider: str,
    cfg: dict[str, Any],
    recursive: bool = False,
    track_choice: str = "auto",
    preferred_languages: list[str] | None = None,
    overwrite_policy: str = "never",
    skip_existing: bool = True,
    resume: bool = False,
    review_csv: bool = False,
    progress: Callable[[str], None] | None = None,
    run_dir: Path | None = None,
    resume_run: str | None = None,
    review_html: bool | str | Path = False,
    report_json: bool | str | Path = False,
    include_paths: list[Path] | None = None,
    existing_subtitles: str = DEFAULT_EXISTING_SUBTITLE_POLICY,
) -> list[BatchResult]:
    from nyx_ai_translator.pipeline.checkpoint import resume_contract
    cfg = warn_legacy_pack(cfg, progress)
    binding = provider_routing.authorized_route(provider, cfg)
    provider = binding["provider"]
    runtime = cfg.get("_runtime") or {}
    cfg = {**cfg, "_runtime": {k: v for k, v in runtime.items() if k not in {"execution_owner", "batch_started", "retry_selected"}}}
    cfg["_runtime"]["folder_input"] = True
    selection = sorted({str(p.expanduser().resolve()) for p in include_paths}) if include_paths is not None else None
    results: list[BatchResult] = []
    secrets = collect_secret_values(cfg)
    run_root = run_dir or (folder / ".nyx-runs")
    database = run_root / "manifest.sqlite3"
    reserved = [Path(str(database) + suffix) for suffix in ("", "-wal", "-shm", "-journal")]
    destinations = [Path(arg) for arg in (review_html, report_json) if isinstance(arg, (str, Path))]
    for destination in destinations:
        publication.explicit(destination, reserved)
        reserved.append(destination)
    index = FolderIndex(folder, recursive)
    manifest = BatchManifest(run_root, secrets=secrets)
    safe_progress = (lambda message: progress(redact_text(message, secrets))) if progress else None
    previous_credits: set[str] = set()
    options = {
        "folder": str(folder.resolve()), "source_language": source_language, "target_language": target_language,
        "provider": provider, "_route": binding, "recursive": recursive, "track_choice": track_choice,
        "preferred_languages": preferred_languages or [], "overwrite_policy": overwrite_policy,
        "existing_subtitles": existing_subtitles, "skip_existing": skip_existing, "selection": selection,
        "_contract": resume_contract(cfg, provider, source_language, target_language,
                                     previous_credits=previous_credits if resume_run else None),
        "parallel": cfg["general"].get("parallel", 1),
        "episode_workers": cfg["general"].get("episode_workers", 2),
        "request_interval": cfg["general"].get("request_interval", 0.0),
        "context_memory": cfg["general"].get("context_memory", "none"),
    }
    pending_resume = bool(resume_run)
    try:
        run_id = manifest.start_run(
            options, resume_run=resume_run, preflight_resume=pending_resume, owner=runtime.get("execution_owner"),
            selected=set(selection or []) if runtime.get("retry_selected") else None,
        )
    except Exception:
        manifest.close()
        raise
    publication.result().run_id = run_id
    activate_diagnostic_context(run_id=f"batch-{run_id}")
    try:
        if callback := runtime.get("batch_started"):
            callback(run_id)
        record_event("batch", "batch.started", stage="folder-batch", status="started",
                     provider=normalize_provider_alias(provider), input_mode="folder", target_count=1)
        if safe_progress:
            safe_progress(f"run-id: {run_id}; manifest: {manifest.path}")
        # One directory listing per folder for the whole run (R3). Lookups use this
        # start-of-run snapshot, so an extra source the user added for an episode is
        # not skipped because of the output written for that episode moments earlier.
        not_queued: dict[Path, str] = {}
        if not resume_run and include_paths is None:
            # No explicit selection: one source per episode (R2).
            plan = plan_folder_inputs(
                folder, target_language, recursive=recursive,
                source_language=source_language, preferred_languages=preferred_languages, index=index,
            )
            not_queued = plan.not_queued()
            manifest.seed_jobs(run_id, plan.queued)
        elif not resume_run:
            # Explicit selection (Web GUI preview, machine clients): queue exactly what was chosen.
            included = {path.expanduser().resolve() for path in include_paths or []}
            discovered = discover_batch_inputs(folder, target_language, recursive, index=index, explicit=True)
            manifest.seed_jobs(run_id, [path for path in discovered if path.resolve() in included])
        for skipped_source, reason in not_queued.items():
            if safe_progress:
                safe_progress(f"Not queued {skipped_source.name}: {reason}")
        from nyx_ai_translator.pipeline.folder_workers import run_files, worker_limit

        inputs = manifest.pending_paths(run_id)
        previous = manifest.published_paths(run_id) if resume_run else {}
        folder_names = publication.FolderNames((*index.all_files(include_disc=True), *reserved, *previous))
        for destination in destinations:
            base = run_root / f"run-{run_id}"
            protected = [base.with_suffix(".jobs.csv")]
            if not isinstance(report_json, (str, Path)):
                protected.append(base.with_suffix(".report.json"))
            if not isinstance(review_html, (str, Path)):
                protected.append(base.with_suffix(".review.html"))
            for item in inputs:
                extensions = SUPPORTED_SUBTITLES if item.suffix.lower() in VIDEO_EXTENSIONS else {
                    item.suffix.lower() if item.suffix.lower() in SUPPORTED_SUBTITLES else ".srt"
                }
                protected.extend(_protected_inputs(item, item, cfg))
                for ext in extensions:
                    for prefix in ("", ".failed"):
                        planned = make_output_path(item, target_language, prefix + ext)
                        protected.extend((planned, planned.with_suffix(".glossary.json")))
                        if review_csv:
                            protected.append(planned.with_suffix(".review.csv"))
            publication.explicit(destination, protected)
        if pending_resume:
            options["_previous_credits"] = previous_credits
            if affected_resume(cfg, provider, target_language):
                options["_retired_contract"] = resume_contract(cfg, provider, source_language, target_language, legacy=True)
            manifest.activate_resume(run_id, options)
    except BaseException:
        try:
            manifest.abort_preflight(run_id, resumed=pending_resume)
            record_event("batch", "batch.completed", stage="folder-batch", status="aborted")
        finally:
            manifest.close()
        raise

    def translate_one(
        input_path: Path, manifest: BatchManifest, cfg: dict[str, Any],
        safe_progress: Callable[[str], None] | None,
    ) -> BatchResult | None:
        job_boundary()
        job_id = manifest.claim(run_id, input_path)
        if job_id is None:
            return None
        evidence = publication.Result()
        try:
            trace: dict[str, Any] = {}
            usage = ProviderUsage()
            manifest.add_event(job_id, "info", "job-claimed", {"input": str(input_path)})
            expected_ext = (
                input_path.suffix.lower()
                if input_path.suffix.lower() in SUPPORTED_SUBTITLES
                else ".srt" if input_path.suffix.lower() in IMAGE_SUBTITLE_EXTENSIONS else None
            )
            # A restart sees files published by earlier jobs in this same run.
            # Even matching timings and a marker don't make them this job's output.
            siblings = index.files_in(input_path.parent)
            if previous:
                siblings = [p for p in siblings if previous.get(p.absolute(), input_path) == input_path]
            decision = existing_subtitle_decision(
                input_path, target_language, expected_ext, existing_subtitles,
                siblings=siblings, verified_output=partial(manifest.has_translation, job_id),
                bilingual=bool(cfg["general"].get("bilingual_output")),
            )
            manifest.add_event(job_id, "info", "existing-subtitles", decision.as_dict())
            if decision.skip and decision.path and (skip_existing or overwrite_policy == "never"):
                manifest.update_job(job_id, "skipped-existing", output=decision.path)
                manifest.add_artifact(job_id, "existing-output", decision.path)
                if safe_progress:
                    safe_progress(f"Skipped {input_path.name}: {decision.reason}")
                return BatchResult(input_path, "skipped-existing", decision.path, decision.reason)
            if safe_progress and (decision.nyx_outputs or decision.other_subtitles):
                safe_progress(f"{input_path.name}: {decision.reason}")
            # Always can force a fresh translation. Even a verified digest
            # cannot make os.replace conditional on that file still being there.
            # Keep every folder publication exclusive, including numbered retries.
            checkpoint_dir = manifest.path.parent / "checkpoints" / str(job_id) if resume else None
            review = True if review_csv else False
            manifest.update_job(job_id, "translating")
            def passes_qa(candidate: Path, digest: str) -> bool:
                return valid_existing_translation(candidate, target_language, require_language_evidence=False,
                                                  expected_digest=digest)

            with manifest.attempt(job_id, trace, usage, passes_qa) as evidence:
                evidence.folder_names = folder_names
                output = translate_input_file(
                    input_path, source_language, target_language, provider, cfg,
                    track_choice=track_choice, preferred_languages=preferred_languages,
                    overwrite=False, resume=resume, checkpoint_dir=checkpoint_dir,
                    review_csv=review, progress=safe_progress, trace=trace, usage=usage,
                )
                if "translated-output" not in evidence.paths:
                    evidence.saved("translated-output", output, output.read_bytes())
            ocr_artifacts = (trace.get("ocr") or {}).get("artifacts") or {}
            review_source = (trace.get("best_review") or {}).get("review_source")
            if review_source and Path(review_source).is_file():
                manifest.add_artifact(job_id, "review-source", Path(review_source))
            for artifact_kind in ("source_srt", "cache_metadata"):
                artifact_path = ocr_artifacts.get(artifact_kind)
                if artifact_path and Path(artifact_path).is_file():
                    manifest.add_artifact(job_id, f"ocr-{artifact_kind.replace('_', '-')}", Path(artifact_path))
            qa_warnings = evidence.warnings + list((trace.get("multilingual_qa") or {}).get("warnings") or [])
            qa_warnings.extend(
                str(issue.get("message") or issue.get("code") or "professional QA warning")
                for issue in pipeline_qa.summary_issues(trace)
                if str(issue.get("severity") or "").casefold() in {"warning", "error"}
            )
            if review_notice := (trace.get("review_incomplete") or {}).get("message"):
                qa_warnings = list(dict.fromkeys([review_notice, *qa_warnings]))
            completed_status = "completed-with-warnings" if qa_warnings else "completed"
            manifest.update_job(job_id, completed_status, output=output)
            return BatchResult(
                input_path, completed_status, output,
                " | ".join(qa_warnings[:3]),
            )
        except AgentExchangePending:
            # Waiting for a connected agent is a durable control boundary, not
            # a failed batch item.  Keep the manifest row active so a resumed
            # run resets it to pending and re-enters the same exchange batch.
            manifest.update_job(job_id, "translating")
            manifest.add_event(
                job_id,
                "info",
                "waiting-agent",
                {"message": "Waiting for a connected agent submission"},
            )
            raise
        except PipelineJobStopped:
            raise
        except Exception as exc:
            if saved := evidence.paths.get("translated-output"):
                warning = f"Subtitle saved at {saved}. Optional processing failed ({type(exc).__name__})."
                return BatchResult(input_path, "completed-with-warnings", saved, warning)
            message = redact_text(exc, secrets)
            status = "needs-ocr" if message.startswith("needs-ocr:") else "failed"
            failed_output = exc.output if isinstance(exc, publication.ValidationFailure) else None
            manifest.update_job(job_id, status, output=failed_output, error=exc)
            if failed_output and "failed-output" not in evidence.paths:
                manifest.add_artifact(job_id, "failed-output", failed_output)
            manifest.add_event(job_id, "warning" if status == "needs-ocr" else "error", status, {"message": message})
            if safe_progress:
                safe_progress(f"{status}: {input_path}: {message}")
            return BatchResult(input_path, status, failed_output, message, failure_category(exc),
                               exc.retry_after if isinstance(exc, ProviderError) else None)

    try:
        workers, reason = worker_limit(
            inputs, provider, cfg,
            lambda p: (p.parent.resolve(), strip_known_language_suffix(p.stem).casefold()),
        )
        if safe_progress and len(inputs) > 1:
            suffix = f" ({reason})" if reason else ""
            safe_progress(f"Folder translation: {workers} simultaneous file(s){suffix}")
        file_progress = (cfg.get("_runtime") or {}).get("folder_progress")
        total_files = len(inputs) + len(not_queued)
        if file_progress:
            file_progress(total_files, len(not_queued))

        def tracked_file(*args):
            result = translate_one(*args)
            if file_progress and result is not None:
                file_progress(total_files, len(not_queued), result)
            return result

        results.extend(run_files(inputs, workers, manifest, cfg, safe_progress, tracked_file))
        results.extend(BatchResult(path, "not-queued", None, reason) for path, reason in not_queued.items())
        manifest.finish_run(run_id)
        if review_html or report_json:
            def report_error(kind: str, exc: Exception) -> None:
                saved = next((row.output_path for row in results if row.output_path), None)
                warning = f"Could not complete {kind} ({type(exc).__name__}). Manifest at {manifest.path}."
                if saved:
                    warning += f" Saved subtitle at {saved}"
                warning = redact_text(warning, secrets)
                publication.result().warnings.append(warning)
                try:
                    manifest.add_event(None, "warning", "report-incomplete", {"message": warning, "run_id": run_id})
                except sqlite3.Error:
                    pass  # Still notify the caller if the manifest volume is full.
                if safe_progress:
                    safe_progress(warning)
                else:
                    warnings.warn(warning, stacklevel=2)

            try:
                paths = write_batch_reports(manifest, run_id, html_path=review_html,
                                            json_path=report_json, on_error=report_error)
            except (OSError, ValueError, sqlite3.Error) as exc:
                report_error("batch reports", exc)
            else:
                if safe_progress:
                    safe_progress("reports: " + ", ".join(f"{kind}={path}" for kind, path in paths.items()))
    finally:
        manifest.close()
    failure_count = sum(result.status in {"failed", "needs-ocr"} for result in results)
    record_event("batch", "batch.completed", stage="folder-batch",
                 status="completed" if not failure_count else "completed-with-errors",
                 provider=normalize_provider_alias(provider), input_mode="folder",
                 output_count=sum(result.output_path is not None for result in results), warning_count=failure_count)
    return results


def prompt(msg: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default is not None else ""
    value = input(f"{msg}{suffix}: ").strip()
    return value if value else (default or "")


def prompt_secret(msg: str, current: str = "") -> str:
    suffix = " [press Enter to keep stored value]" if current else ""
    value = getpass.getpass(f"{msg}{suffix}: ").strip()
    return value or current


def _diagnostic_readiness(cfg: dict[str, Any]) -> dict[str, Any]:
    from nyx_ai_translator.providers.evidence import historical_status
    report = check_requirements()
    tools = report.get("tools") or {}
    providers = []
    for capability in provider_capability_registry.list_provider_capabilities():
        name = str(capability["name"])
        provider_cfg = (cfg.get("providers") or {}).get(name) or {}
        providers.append({
            "slug": name,
            "provider": name,
            "model": str(provider_cfg.get("model") or ""),
            "readiness": provider_setup_status(name, cfg),
            "certification": historical_status(name),
        })
    return {
        "requirements": {
            "python": bool(report.get("python_ok")),
            "ffmpeg": bool(tools.get("ffmpeg")),
            "ffprobe": bool(tools.get("ffprobe")),
            "mkvextract": bool(tools.get("mkvextract")),
            "tesseract": bool(tools.get("tesseract")),
            "tesseract_english_model": bool(tools.get("tesseract_english_model")),
        },
        "providers": providers,
    }


def _translation_failure_tip(exc: Exception) -> str:
    if (isinstance(exc, OSError) and getattr(exc, "source_verified", None) is False
            and getattr(exc, "validation_passed", None) is True):
        return "Tip: " + _RECOVERY_GUIDE
    if isinstance(exc, ProviderError):
        if exc.category == "rate-limit":
            return "Tip: wait for the provider quota to reset, reduce workers, or choose another provider."
        if exc.category == "authentication":
            return "Tip: check the selected provider credentials and account access in Providers."
        return "Tip: check provider health and connection details before retrying; see the support ID in Diagnostics."
    if isinstance(exc, FileNotFoundError):
        return "Check the input path and run `subnyx --check` to verify installed requirements."
    return "Tip: use the support ID in Diagnostics to find the failed stage."

def _support_id_for(exc: BaseException) -> str:
    existing = str(getattr(exc, "_nyx_support_id", "") or "")
    if existing:
        return existing
    identifier, _summary = record_exception(
        "cli",
        "cli.operation.failed",
        exc,
        stage="cli",
    )
    return identifier


class _MenuSaveError(Exception):
    """A preference could not be saved. Avoid displaying private configuration data."""


def _save_menu_changes(
    cfg: dict[str, Any], section: str, changes: dict[str, Any], *, provider: str = "",
) -> None:
    """Save the user's edit without copying command-only routing or consent to disk."""
    saved = load_config()
    if saved.get("_runtime", {}).get("config_status") in {"future-version-refused", "invalid-no-recovery"}:
        raise _MenuSaveError("Cannot update unreadable settings.")
    target, active = saved[section], cfg[section]
    if provider:
        target, active = target[provider], active[provider]
        credential_store.authorize_endpoint(saved, provider, changes)
        changes.pop("confirm_endpoint_change", None)
    target.update(changes)
    if provider and "api_key" in changes:
        target.pop("credential_source", None)
    try:
        save_config(saved)
    except (OSError, credential_store.CredentialStoreError) as exc:
        raise _MenuSaveError("Could not save settings. Check the configuration directory and credential store.") from exc
    # A failed write must not change what the next translation uses.
    active.update(changes)
    if provider and "api_key" in changes:
        active.pop("credential_source", None)


def select_provider_model(provider: str, cfg: dict[str, Any]) -> str | None:
    """Discover and interactively page through a provider's available models."""
    canonical = normalize_provider_alias(provider)
    capability = provider_capability_registry.provider_capabilities(canonical)
    if not capability.supports_model_selection:
        print(f"{canonical} does not use selectable models.")
        return None
    pcfg = cfg["providers"][canonical]
    current = str(pcfg.get("model") or "").strip()
    try:
        models = provider_discovery.discover_models(
            canonical, cfg, json_get=provider_http.json_get,
            sort="most-popular" if canonical == "openrouter" else None,
        )
    except Exception as exc:
        print(f"Could not fetch {canonical} models: {exc}")
        if _yes(prompt("Enter a model ID manually?", "n")):
            manual = prompt(f"Model ID [{current}]").strip()
            if manual:
                _save_menu_changes(cfg, "providers", {"model": manual}, provider=canonical)
                return manual
            return current or None
        return None
    if not models:
        print(f"{canonical} returned no selectable models.")
        return None

    page_size = 10
    page = 0
    filtered = models
    search_label = ""
    while True:
        total_pages = max(1, (len(filtered) + page_size - 1) // page_size)
        page = max(0, min(page, total_pages - 1))
        start = page * page_size
        visible = filtered[start:start + page_size]
        # Keep the interactive console ASCII-safe.  Windows launchers and redirected
        # PowerShell output do not always agree on the active encoding.
        title = f"{canonical} models - page {page + 1}/{total_pages}"
        if canonical == "openrouter" and not search_label:
            title += " (most popular this week)"
        if search_label:
            title += f" (search: {search_label})"
        print(f"\n{title}")
        for index, item in enumerate(visible, 1):
            flags = []
            if item.id == current:
                flags.append("current")
            if item.free is True:
                flags.append("free")
            suffix = f" [{' | '.join(flags)}]" if flags else ""
            print(f"[{index}] {item.name} - {item.id}{suffix}")
        print("[N] List next 10")
        print("[P] Previous 10")
        print("[S] Search models")
        print("[M] Enter model ID manually")
        print("[K] Keep current model")
        print("[B] Back")
        choice = prompt("Choice", "K").strip().casefold()
        if choice in {"n", "next", "more", "continue"}:
            if page + 1 < total_pages:
                page += 1
            else:
                print("No more models.")
            continue
        if choice in {"p", "previous", "prev"}:
            page = max(0, page - 1)
            continue
        if choice in {"s", "search"}:
            query = prompt("Search by model name or ID").strip().casefold()
            search_label = query
            filtered = [item for item in models if query in item.id.casefold() or query in item.name.casefold()] if query else models
            if not filtered:
                print("No matching models; showing the full list again.")
                filtered, search_label = models, ""
            page = 0
            continue
        if choice in {"m", "manual"}:
            manual = prompt(f"Model ID [{current}]").strip()
            if manual:
                _save_menu_changes(cfg, "providers", {"model": manual}, provider=canonical)
                print(f"Selected model: {manual}")
                return manual
            return current or None
        if choice in {"k", "keep", "current", "b", "back"}:
            return current or None
        try:
            selected_index = int(choice) - 1
        except ValueError:
            print("Invalid choice.")
            continue
        if 0 <= selected_index < len(visible):
            selected = visible[selected_index].id
            _save_menu_changes(cfg, "providers", {"model": selected}, provider=canonical)
            print(f"Selected model: {selected}")
            return selected
        print("Invalid choice.")


def maybe_select_provider_model(provider: str, cfg: dict[str, Any]) -> None:
    capability = provider_capability_registry.provider_capabilities(provider)
    if not capability.supports_model_selection:
        return
    current = str(cfg["providers"][normalize_provider_alias(provider)].get("model") or "").strip()
    if normalize_provider_alias(provider) == "openrouter":
        print(f"Recommended OpenRouter model: {RECOMMENDED_OPENROUTER_MODEL}")
    if not current or _yes(prompt(f"Current model: {current or 'none'}. Change model?", "n")):
        select_provider_model(provider, cfg)


def model_provider_menu(cfg: dict[str, Any]) -> None:
    providers = [
        name for name in ("openrouter", "openai", "gemini", "ollama", "custom_openai")
        if provider_capability_registry.provider_capabilities(name).supports_model_selection
    ]
    print("\nDiscover/change provider model:")
    for index, name in enumerate(providers, 1):
        current = cfg["providers"][name].get("model") or "none"
        print(f"[{index}] {name} (current: {current})")
    print(f"[{len(providers) + 1}] Back")
    try:
        selected = int(prompt("Choice")) - 1
    except ValueError:
        return
    if 0 <= selected < len(providers):
        select_provider_model(providers[selected], cfg)


def provider_setup_status(provider: str, cfg: dict[str, Any]) -> str:
    """Return a short, non-network provider readiness label for menu display."""
    canonical = normalize_provider_alias(provider)
    pcfg = (cfg.get("providers") or {}).get(canonical) or {}
    if canonical == "agent_assisted":
        return "connected agent required after start"
    if canonical in {"free", "google_free", "mymemory"}:
        return "no key required"
    if canonical == "argos":
        if not pcfg.get("enabled", True):
            return "disabled"
        if pcfg.get("base_url") or importlib.util.find_spec("argostranslate") is not None:
            return "local/offline"
        return "needs Argos package/server"
    if canonical == "ollama":
        if not pcfg.get("enabled", False):
            return "disabled"
        return "configured" if pcfg.get("base_url") and pcfg.get("model") else "needs server/model"
    if canonical == "libretranslate":
        if not pcfg.get("enabled", False):
            return "disabled"
        return "configured" if pcfg.get("base_url") else "needs server URL"
    if canonical == "custom_openai":
        ready = bool(pcfg.get("base_url") and pcfg.get("model"))
        return "disabled" if ready and not pcfg.get("enabled", False) else "configured" if ready else "needs server/model"
    if canonical == "azure":
        ready = all(pcfg.get(key) for key in ("api_key", "endpoint", "region"))
        return "disabled" if ready and not pcfg.get("enabled", False) else "configured" if ready else "needs key/endpoint/region"
    if canonical in {"openrouter", "openai", "gemini", "deepl", "google_cloud"}:
        if canonical == "deepl" and not pcfg.get("endpoint"):
            return "needs server URL"
        ready = bool(pcfg.get("api_key"))
        return "disabled" if ready and not pcfg.get("enabled", False) else "configured" if ready else "needs API key"
    return "configuration unknown"


def choose_provider(cfg: dict[str, Any]) -> str | None:
    def submenu(title: str, entries: list[tuple[str, str]]) -> str | None:
        print(f"\n{title}:")
        for index, (name, label) in enumerate(entries, 1):
            print(f"[{index}] {label} [{provider_setup_status(name, cfg)}]")
        print(f"[{len(entries) + 1}] Back")
        try:
            selected = int(prompt("Choice", "1")) - 1
        except ValueError:
            return None
        return entries[selected][0] if 0 <= selected < len(entries) else None

    while True:
        print("\nChoose translation method:")
        print("[1] Free online translation")
        print("[2] AI / premium providers")
        print("[3] Local / offline translation")
        print("[4] Automatic - use the configured default only")
        print("[5] Back")
        choice = prompt("Choice", "1")
        if choice == "1":
            selected = submenu("Free online translation", [
                ("free", "Automatic fallback (Google unofficial -> MyMemory)"),
                ("google_free", "Google Translate - unofficial (no account or key)"),
                ("mymemory", "MyMemory (limited anonymous usage)"),
                ("libretranslate", "LibreTranslate public server"),
            ])
        elif choice == "2":
            selected = submenu("AI / premium providers", [
                ("openrouter", "OpenRouter"), ("openai", "OpenAI"), ("gemini", "Google Gemini"),
                ("deepl", "DeepL API"), ("google_cloud", "Google Cloud Translation"),
                ("azure", "Microsoft Azure Translator"), ("custom_openai", "Custom OpenAI-compatible API"),
            ])
        elif choice == "3":
            selected = submenu("Local / offline translation", [
                ("ollama", "Ollama - context-aware local LLM"),
                ("argos", "Argos Translate - offline machine translation"),
                ("libretranslate", "LibreTranslate local server"),
                ("custom_openai", "Local OpenAI-compatible server"),
            ])
        elif choice == "4":
            return "auto"
        elif choice == "5":
            return None
        else:
            continue
        if selected:
            maybe_select_provider_model(selected, cfg)
            return selected


def configure_provider(cfg: dict[str, Any]) -> None:
    providers = ["libretranslate", "argos", "openrouter", "openai", "gemini", "deepl", "google_cloud", "azure", "ollama", "custom_openai"]
    print("\nConfigure provider:")
    for i, p in enumerate(providers, 1):
        print(f"[{i}] {p}")
    choice = prompt("Choice")
    try:
        name = providers[int(choice) - 1]
    except Exception:
        return
    pcfg = dict(cfg["providers"][name])
    previous_key = pcfg.get("api_key")
    address = model = region = ""
    if name == "libretranslate":
        address = prompt(f"LibreTranslate server URL [{pcfg.get('base_url', 'http://localhost:5000')}]")
        pcfg["api_key"] = prompt_secret(
            "API key (optional for local/keyless servers)",
            pcfg.get("api_key", ""),
        )
    elif name == "argos":
        address = prompt(f"Argos container URL (blank uses the host Python package) [{pcfg.get('base_url', '')}]")
    elif name == "ollama":
        address = prompt(f"Ollama base URL [{pcfg.get('base_url', 'http://localhost:11434')}]")
        model = prompt(f"Ollama model [{pcfg.get('model', 'qwen2.5:3b')}]")
    elif name == "custom_openai":
        address = prompt(f"Base URL [{pcfg.get('base_url', '')}]")
        pcfg["api_key"] = prompt_secret("API key", pcfg.get("api_key", ""))
        model = prompt(f"Model [{pcfg.get('model', '')}]")
    elif name == "azure":
        pcfg["api_key"] = prompt_secret("Azure key", pcfg.get("api_key", ""))
        address = prompt(f"Azure endpoint [{pcfg.get('endpoint', '')}]")
        region = prompt(f"Azure region [{pcfg.get('region', '')}]")
    else:
        pcfg["api_key"] = prompt_secret(f"{name} API key", pcfg.get("api_key", ""))
        if "model" in pcfg:
            model = prompt(f"Model [{pcfg.get('model', '')}]")
    changes = {k: v for k, v in pcfg.items() if cfg["providers"][name].get(k) != v}
    # Typed answers can equal a one-run value. Enter must leave the saved field alone.
    address_field = "endpoint" if name == "azure" else "base_url"
    for field, value in ((address_field, address), ("model", model), ("region", region)):
        if value:
            changes[field] = value
    # Saving strips temporary environment values, including stacked model overrides.
    overrides = cfg.get("_runtime", {}).get("environment_overrides", ())
    if any(p == name and key != "api_key" and changes.get(key) == applied and original.get(key) != applied
           for _, p, key, original, applied in overrides):
        print("Provider not saved. Remove the environment override before saving this value.")
        return
    if credential_store.endpoint_change_requires_consent(cfg, name, changes) and pcfg.get("api_key") == previous_key:
        if not _yes(prompt("Use the existing credential at the new endpoint?", "n")):
            return
        changes["confirm_endpoint_change"] = True
    changes["enabled"] = True
    _save_menu_changes(cfg, "providers", changes, provider=name)
    print(f"Saved config: {config_path()}")


def _yes(value: str) -> bool:
    return value.strip().casefold() in {"y", "yes", "1", "true", "on"}


class _PromptEOF(EOFError):
    """Distinguish closed input from a read error in the operation being prompted for."""


def _menu_prompt(msg: str, default: str | None = None) -> str:
    try:
        return prompt(msg) if default is None else prompt(msg, default)
    except EOFError as exc:
        raise _PromptEOF from exc


def configure_ocr(
    cfg: dict[str, Any], *, detected_language: str | None = None,
    selected_image_track: bool = False,
) -> bool:
    """Configure Standard SubNyx OCR from the interactive menu."""
    current = OcrSettings.from_mapping(cfg.get("ocr"))
    explicit: set[str] = set()

    def answer(field: str, label: str, default: str) -> str:
        # Remember intent before validation can turn a default such as English into en.
        value = _menu_prompt(f"{label} [{default}]")
        if value:
            explicit.add(field)
        return value or default

    print("\nStandard SubNyx OCR")
    print("PGS/SUP image subtitles are extracted, recognized locally, then translated to SRT.")
    default_enable = "y" if selected_image_track or current.enabled else "n"
    question = (
        "Translate the selected image-based subtitle using OCR?"
        if selected_image_track else "Enable OCR for image-based PGS/SUP subtitles?"
    )
    if not _yes(answer("enabled", question, default_enable)):
        if not selected_image_track and "enabled" in explicit:
            _save_menu_changes(cfg, "ocr", {"enabled": False})
            print("OCR disabled.")
        return False

    detected = normalize_language(detected_language) if detected_language else "auto"
    language_default = detected if detected != "auto" else current.language
    language = answer(
        "language",
        "Language visible in the image subtitles (for example English, eng, Japanese)",
        language_default or "auto",
    )
    from nyx_ai_translator.ocr.languages import resolve_ocr_language

    # Resolve before any component download or long OCR work. Metadata may be
    # used for embedded tracks, but an external/unknown image stream must be
    # explicitly identified by the user.
    language = resolve_ocr_language(language, detected_language).code
    engine = answer("engine", "OCR engine (auto or tesseract)", current.engine).strip().casefold() or "auto"
    allow_download = _yes(answer(
        "allow_download", "Allow download of a missing verified OCR language model?",
        "y" if current.allow_download else "n",
    ))
    install_confirmed = current.install_confirmed
    if platform.system().casefold() == "windows":
        install_confirmed = _yes(answer(
            "install_confirmed",
            "If Tesseract is missing, allow SubNyx to download and install its pinned runtime?",
            "y" if current.install_confirmed else "n",
        ))
    keep_intermediate = _yes(answer(
        "keep_intermediate",
        "Keep extracted SUP, recognized source SRT, and OCR review artifacts?",
        "y" if current.keep_intermediate else "n",
    ))
    values = {
        "enabled": True,
        "language": language,
        "engine": engine,
        "allow_download": allow_download,
        "install_confirmed": install_confirmed,
        "keep_intermediate": keep_intermediate,
    }
    validated = OcrSettings.from_mapping({**current.as_dict(), **values}).as_dict()
    if explicit:
        _save_menu_changes(cfg, "ocr", {key: validated[key] for key in explicit})
    cfg["ocr"] = validated
    print(f"OCR enabled. Components directory: {cfg['ocr']['components_dir']}")
    return True


def configure_quality_mode(cfg: dict[str, Any]) -> None:
    """Select the default translation quality/cost profile from the menu."""
    modes = [
        ("fast", "Fast - larger batches, no context review"),
        ("balanced", "Balanced - normal batches and QA"),
        ("refined", "Refined - smaller batches, context, targeted retries"),
        ("best", "Best quality (experimental) - Refined + enhanced risky-cue review; Full selects all cues; suggestions await your decision (extra cost)"),
    ]
    current = str((cfg.get("general") or {}).get("default_quality", "balanced"))
    print("\nDefault quality mode:")
    for index, (name, label) in enumerate(modes, 1):
        suffix = " [current]" if name == current else ""
        print(f"[{index}] {label}{suffix}")
    print("[5] Back")
    default = next((str(i) for i, (name, _) in enumerate(modes, 1) if name == current), "2")
    choice = prompt(f"Choice [{default}]")
    if choice not in {"1", "2", "3", "4"}:
        return
    selected = modes[int(choice) - 1][0]
    changes = {"default_quality": selected}
    if selected == "best":
        from nyx_ai_translator.pipeline.best_review import best_review_model
        model = prompt(f"OpenRouter reviewer model (extra cost). This run uses {best_review_model(cfg)}. "
                       "Enter leaves the saved model unchanged")
        if model:
            changes["best_review_model"] = model
    _save_menu_changes(cfg, "general", changes)
    print(f"Default quality mode: {selected}")


def settings_menu(cfg: dict[str, Any]) -> None:
    while True:
        print("\nSettings")
        for name in cfg["providers"]:
            print(f"- {name}: {provider_setup_status(name, cfg)}")
        ocr_status = OcrSettings.from_mapping(cfg.get("ocr"))
        print(f"- Standard SubNyx OCR: {'enabled' if ocr_status.enabled else 'disabled'} ({ocr_status.language})")
        print(f"- Quality mode: {cfg['general'].get('default_quality', 'balanced')}")
        print("\n[1] Add/update provider key")
        print("[2] Choose default provider")
        print("[3] Show config location")
        print("[4] Configure image-subtitle OCR")
        print("[5] Discover/change provider model")
        print("[6] Change default quality mode")
        print("[7] Back")
        choice = prompt("Choice")
        if choice == "1":
            configure_provider(cfg)
        elif choice == "2":
            selected = choose_provider(cfg)
            if selected and selected != "auto":
                _save_menu_changes(cfg, "general", {"default_provider": selected})
        elif choice == "3":
            print(config_path())
        elif choice == "4":
            configure_ocr(cfg)
        elif choice == "5":
            model_provider_menu(cfg)
        elif choice == "6":
            configure_quality_mode(cfg)
        elif choice == "7":
            return


def _menu_destination(cfg: dict[str, Any]) -> tuple[str, str, dict[str, Any]] | None:
    target = prompt("Target language", cfg["general"].get("default_target_language", "ar"))
    if not target.strip():
        print("Target language is required.")
        return None
    provider = choose_provider(cfg)
    if provider is None:
        print("Translation cancelled.")
        return None
    if has_legacy_credit(cfg):
        print(LEGACY_CREDIT_NOTICE, file=sys.stderr)
    return target, provider, with_run_credit(warn_legacy_pack(cfg))


def interactive(cfg: dict[str, Any]) -> int:
    """Closed input ends the menu, even when a nested prompt offers a default."""
    try:
        _interactive_menu(cfg)
    except _MenuSaveError as exc:
        print(exc, file=sys.stderr)
        return 1
    except EOFError:
        print()
    except KeyboardInterrupt:
        print()
        return 130
    return 0


def _interactive_menu(cfg: dict[str, Any]) -> None:
    while True:
        print(f"\n{_terminal_display_name()} v{VERSION}\n")
        print("[1] Embedded subtitle inside video")
        print("[2] External text subtitle (SRT / ASS / SSA / VTT)")
        print("[3] External image subtitle (Blu-ray PGS / SUP)")
        print("[4] Settings / Providers / Models")
        print("[5] Check requirements")
        print("[6] Diagnostics and support")
        print("[7] Exit")
        choice = prompt("Choice")
        if choice == "1":
            video = Path(prompt("Enter video file path").strip().strip('"').strip("'"))
            if not video.exists():
                print("Video file not found.")
                continue
            try:
                ensure_embedded_dependencies(offer_install=False)
                tracks = ffprobe_subtitle_tracks(video)
            except Exception as exc:
                print(f"Could not scan embedded subtitles: {exc}")
                if "ffprobe" in str(exc).lower() or "ffmpeg" in str(exc).lower():
                    answer = prompt("Install ffprobe/ffmpeg now using your OS package manager?", "y").lower()
                    if answer in {"y", "yes"}:
                        try:
                            install_system_dependencies(assume_yes=True, include_optional=False)
                        except Exception as install_exc:
                            print(f"Dependency install failed: {install_exc}")
                print("After installation, reopen your terminal and run `subnyx --check`. From the source folder on Windows, run `py -3 SubNyx.py --check`.")
                continue
            if not tracks:
                print("No embedded subtitle tracks found.")
                continue
            print("\nFound embedded subtitle tracks:")
            for i, t in enumerate(tracks):
                print(f"[{i}] {t.language} | {t.codec} | {t.display_identifiers()} | default: {t.default} | forced: {t.forced} | title: {t.title}")
            source = prompt("Source language", cfg["general"].get("default_source_language", "auto"))
            selected_value = prompt("Select subtitle track number or auto", "auto").strip().lower()
            try:
                with _private_workspace("selection") as workspace:
                    selected_track = media_extract.choose_track(
                        video, tracks, workspace, source, selected_value, None, auto_select_subtitle_track,
                        progress=print,
                    )
            except Exception as exc:
                print(f"Invalid subtitle track selection: {exc}")
                continue
            if selected_track.kind == "image":
                if not media_probe.usable(selected_track):
                    print(needs_ocr_message(selected_track) + " Standard SubNyx currently supports PGS/SUP image subtitles.")
                    continue
                try:
                    if not configure_ocr(
                        cfg, detected_language=selected_track.language,
                        selected_image_track=True,
                    ):
                        print("OCR translation cancelled.")
                        continue
                except _PromptEOF:
                    raise
                except Exception as exc:
                    print(f"Invalid OCR settings: {exc}")
                    continue
            selection = _menu_destination(cfg)
            if selection is None:
                continue
            target, provider, settings = selection
            print(f"Track {selected_track.subtitle_ordinal} ({selected_track.language}) | {source} -> {target} | {provider}")
            try:
                out = menu_translation(translate_input_file, video, source, target, provider, settings, _menu_prompt,
                                       track_choice=str(selected_track.subtitle_ordinal))
            except _PromptEOF:
                raise
            except Exception as exc:
                print(f"Embedded subtitle translation failed [{_support_id_for(exc)}]: {exc}")
                continue
            print(f"\nDone:\n{out}")
        elif choice == "2":
            sub = Path(prompt("Enter subtitle file path").strip().strip('"').strip("'"))
            if not sub.exists():
                print("Subtitle file not found.")
                continue
            if sub.suffix.casefold() not in SUPPORTED_SUBTITLES:
                print("Unsupported text subtitle. Use menu option 3 for external PGS/SUP image subtitles.")
                continue
            source = prompt("Source language", cfg["general"].get("default_source_language", "auto"))
            selection = _menu_destination(cfg)
            if selection is None:
                continue
            target, provider, settings = selection
            try:
                out = menu_translation(translate_input_file, sub, source, target, provider, settings, _menu_prompt)
            except _PromptEOF:
                raise
            except Exception as exc:
                print(f"External subtitle translation failed [{_support_id_for(exc)}]: {exc}")
                continue
            print(f"\nDone:\n{out}")
        elif choice == "3":
            image_sub = Path(prompt("Enter external PGS/SUP subtitle path").strip().strip('"').strip("'"))
            if not image_sub.exists():
                print("Image subtitle file not found.")
                continue
            if image_sub.suffix.casefold() not in IMAGE_SUBTITLE_EXTENSIONS:
                print("Unsupported image subtitle. Standard SubNyx currently accepts Blu-ray PGS .sup files.")
                continue
            try:
                if not configure_ocr(cfg, selected_image_track=True):
                    print("OCR translation cancelled.")
                    continue
            except _PromptEOF:
                raise
            except Exception as exc:
                print(f"Invalid OCR settings: {exc}")
                continue
            source = prompt("Source language", cfg["general"].get("default_source_language", "auto"))
            selection = _menu_destination(cfg)
            if selection is None:
                continue
            target, provider, settings = selection
            try:
                out = translate_input_file(
                    image_sub, source, target, provider, settings,
                    progress=lambda msg: print(msg, flush=True),
                )
            except Exception as exc:
                print(f"External image subtitle translation failed [{_support_id_for(exc)}]: {exc}")
                continue
            print(f"\nDone:\n{out}")
        elif choice == "4":
            settings_menu(cfg)
        elif choice == "5":
            print_requirement_report()
        elif choice == "6":
            paths = configured_diagnostic_paths() or diagnostic_paths(
                default_log_directory(config_dir())
            )
            print(f"\nLogs folder:\n{paths.directory}")
            print("Support bundles contain metadata only; subtitle text, translations, prompts, credentials, databases, and full media paths are excluded.")
            destination = prompt("Optional .zip path to export a support bundle (Enter to skip)", "")
            if destination:
                try:
                    exported = export_support_bundle(
                        Path(destination.strip().strip('"').strip("'")),
                        log_dir=paths.directory,
                        app_version=VERSION,
                        readiness=_diagnostic_readiness(cfg),
                    )
                    print(f"Support bundle saved:\n{exported}")
                except (OSError, ValueError) as exc:
                    print(f"Support bundle export failed: {exc}")
        elif choice == "7":
            return


def install_requirements_prompt() -> None:
    print_requirement_report()
    print("\nEmbedded subtitle mode requires external binaries: ffprobe and ffmpeg.")
    print("This tool does not bundle binaries, but it can install them with your OS package manager.")
    print("\nRequired embedded-mode install command:")
    print(system_dependency_help(include_optional=False))
    print("\nOptional MKVToolNix/mkvextract command:")
    print(system_dependency_help(include_optional=True))
    print("\nPython package command:")
    print("py -3 -m pip install -r requirements.txt" if platform.system().lower() == "windows" else "python -m pip install -r requirements.txt")
    print("\nRun the installer with the installed command or from the source folder.")
    print("subnyx --install-deps --yes")
    print("py -3 SubNyx.py --install-deps --yes" if platform.system().lower() == "windows" else "python SubNyx.py --install-deps --yes")


_RECOVERY_OPTIONS = ("--list-recovery", "--save-recovered", "--operation", "--output")
_RECOVERY_USAGE = "--list-recovery SOURCE or --save-recovered SOURCE --operation ID --output PATH"
_RECOVERY_GUIDE = (
    "Avoid another translation charge. Run --list-recovery SOURCE and check the episode and track manually. "
    "Use --save-recovered SOURCE --operation ID --output PATH to save a copy without provider calls."
)
_RECOVERY_MANUAL = (
    "Keep any pending or recovery files and check them manually. "
    "Use the original source path as entered for translation."
)


def _recovery_cli(argv: list[str]) -> int:
    """Parse save-only actions separately, before credentials, diagnostics or job setup."""
    def report(code: int, status: str, guidance: str, **details: Any) -> int:
        print(json.dumps({"status": status, "source_verified": False, "request_count": 0,
                          "guidance": guidance, **details}))
        return code

    parser = argparse.ArgumentParser(prog="subnyx", allow_abbrev=False, exit_on_error=False, description=_RECOVERY_GUIDE)
    for option in _RECOVERY_OPTIONS:
        parser.add_argument(option, action="append")
    try:
        args, extra = parser.parse_known_args(argv)
    except argparse.ArgumentError:
        return report(2, "invalid-arguments", _RECOVERY_USAGE)
    options = {key: values for key, values in vars(args).items() if values}
    if (extra or options.keys() not in ({"list_recovery"}, {"save_recovered", "operation", "output"})
            or any(len(values) != 1 or not values[0].strip() for values in options.values())):
        return report(2, "invalid-arguments", _RECOVERY_USAGE)

    try:
        if args.list_recovery:
            rows = recovery.list_completed(Path(args.list_recovery[0]), config_dir)
            fields = ("operation", "target", "extension", "expected_size", "source_verified")
            candidates = [{key: row[key] for key in fields} for row in rows]
            return report(0, "listed" if rows else "no-match",
                          _RECOVERY_GUIDE if rows else "No verified match. " + _RECOVERY_MANUAL,
                          candidates=redact_value(candidates))
        path, created = recovery.save_copy(Path(args.save_recovered[0]), args.operation[0],
                                           Path(args.output[0]), config_dir)
    except ValueError:
        return report(1, "recovery-rejected", "Check the operation ID and destination extension. " + _RECOVERY_MANUAL)
    except (OSError, RuntimeError):
        return report(1, "recovery-unavailable",
                      "Check for active jobs, folder access and free space. " + _RECOVERY_GUIDE)
    return report(0, "saved" if created else "already-saved",
                  "The subtitle bytes were verified. Check the episode and track manually before use.",
                  operation=args.operation[0], output=redact_text(path), created=created)


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if any(arg.partition("=")[0] in _RECOVERY_OPTIONS for arg in argv):
        return _recovery_cli(argv)
    parser = argparse.ArgumentParser(prog="subnyx", description=_terminal_display_name(),
                                     epilog="Save-only recovery without provider calls: " + _RECOVERY_USAGE)
    parser.add_argument("--version", action="version", version=f"{_terminal_display_name()} {VERSION}")
    parser.add_argument("setup", nargs="?", help="Use 'setup' to show setup/install help")
    parser.add_argument("--check", action="store_true", help="Check requirements")
    parser.add_argument("--diagnostics", action="store_true", help="Print privacy-safe diagnostic/log readiness as JSON")
    parser.add_argument("--export-support-bundle", help="Export a privacy-safe support ZIP and exit")
    parser.add_argument("--log-dir", help="Override the local diagnostics directory for this run")
    parser.add_argument("--log-level", choices=["info", "warning", "error"], default="info", help="Diagnostic event level; privacy exclusions always apply")
    parser.add_argument("--install-deps", action="store_true", help="Install required external deps for embedded mode: ffprobe/ffmpeg")
    parser.add_argument("--install-optional-deps", action="store_true", help="Also install optional MKVToolNix/mkvextract when used with --install-deps")
    parser.add_argument("--yes", action="store_true", help="Do not prompt during dependency install")
    parser.add_argument("--subtitle", action="append", help="External text subtitle or Blu-ray PGS .sup path")
    parser.add_argument("--video", action="append", help="Video path for embedded subtitle mode")
    parser.add_argument("--folder", help="Translate a folder. For a folder estimate, use the Web GUI preview.")
    parser.add_argument("--recursive", action="store_true", help="Recurse into subfolders with --folder")
    parser.add_argument("--skip-existing", action="store_true", help="Skip existing outputs that pass minimum QA")
    parser.add_argument(
        "--existing-subtitles", choices=list(EXISTING_SUBTITLE_POLICIES), default=DEFAULT_EXISTING_SUBTITLE_POLICY,
        help="Folder inputs that already have a target subtitle: nyx-only skips only SubNyx's own complete output "
             "(downloaded subtitles are kept and SubNyx adds its own file), any-valid skips any valid complete "
             "subtitle, never-skip always translates. Existing files are never modified.",
    )
    parser.add_argument("--overwrite-policy", choices=["never", "always"], default="never", help="Folder retries use new filenames. Use always to translate again unless skipping existing files.")
    parser.add_argument("--run-dir", help="Directory for folder-run SQLite manifest and artifacts")
    parser.add_argument("--resume-run", help="Resume a folder run ID from --run-dir")
    parser.add_argument(
        "--track", help="Zero-based subtitle number or 'auto'. If omitted, --video translates only "
        "a clear automatic choice. Translation may incur charges. Use --estimate-only to preview.",
    )
    parser.add_argument("--subtitle-lang", default="eng,en,und", help="Preferred embedded subtitle languages, comma separated")
    parser.add_argument("--ocr", action="store_true", help="Enable optional Standard SubNyx OCR for a supported image subtitle track")
    parser.add_argument("--ocr-language", help="Language visible in the image subtitle (for example: English or eng)")
    parser.add_argument("--ocr-engine", choices=["auto", "tesseract"], help="Local OCR engine")
    parser.add_argument("--ocr-components-dir", help="SubNyx-managed OCR runtime and language-model directory")
    parser.add_argument("--ocr-no-download", action="store_true", help="Do not offer to download missing OCR components")
    parser.add_argument(
        "--ocr-install-runtime", action="store_true",
        help="Explicitly allow SubNyx to download and install its pinned Tesseract runtime when none is available",
    )
    parser.add_argument("--keep-ocr-intermediate", action="store_true", help="Keep extracted SUP, source-language SRT, and OCR review artifacts")
    parser.add_argument("--from", dest="source_language", default="auto", help="Source language code/name")
    parser.add_argument(
        "--input-encoding",
        help=(
            "Source subtitle encoding override, for example utf-8, utf-16, "
            "windows-1252, or windows-1256; default is strict auto detection"
        ),
    )
    parser.add_argument("--to", dest="target_language", help="Target language code/name")
    parser.add_argument("--targets", help="Additional comma-separated target languages; each gets a separate output and provider call")
    parser.add_argument("--bilingual", action="store_true", help="Include source and translation in each cue without extra provider tokens")
    parser.add_argument(
        "--provider", default=None,
        help=(
            "Provider or alias: free, free:google, free:mymemory, free:libretranslate, "
            "ai:openrouter, ai:openai, ai:gemini, ai:deepl, ai:google_cloud, ai:azure, "
            "ai:custom-openai, local:ollama, local:argos, local:libretranslate, auto"
        ),
    )
    parser.add_argument("--provider-capabilities", action="store_true", help="Print provider capability registry as JSON")
    parser.add_argument("--provider-health", action="store_true", help="Check configuration and endpoint health for --provider")
    parser.add_argument(
        "--provider-self-test", action="store_true",
        help="Run a tiny real synthetic provider transaction; requires --yes and may consume quota",
    )
    parser.add_argument("--list-models", action="store_true", help="Discover available models for --provider")
    parser.add_argument("--model", help="Override the selected provider model")
    parser.add_argument("--openrouter-sort", choices=["price", "throughput", "latency"], help="OpenRouter provider sorting")
    parser.add_argument("--openrouter-provider-order", help="Comma-separated OpenRouter provider order")
    parser.add_argument("--openrouter-no-fallbacks", action="store_true", help="Disable OpenRouter provider fallbacks")
    parser.add_argument("--reasoning-effort", choices=["none", "low", "medium", "high"], help="OpenRouter reasoning effort")
    parser.add_argument("--episode-workers", type=int, choices=range(1, 5), help="Maximum simultaneous folder files for supported API providers (default 2, 1 runs sequentially)")
    parser.add_argument("--parallel", type=int, help="Maximum concurrent translation chunks (context-safe caps still apply)")
    parser.add_argument("--request-interval", type=float, help="Minimum seconds between provider chunk requests")
    parser.add_argument("--context-memory", choices=["none", "nearby", "smart", "full"], help="Translation context policy; smart/full run sequentially")
    # Older scripts may pass this option. It no longer selects terminology rules.
    parser.add_argument("--domain-pack", choices=["none", "fantasy-rpg"], help=argparse.SUPPRESS)
    parser.add_argument("--context", help="Short media/translation context included in LLM prompts")
    parser.add_argument("--context-file", help="UTF-8 context file (maximum 1 MB)")
    parser.add_argument("--glossary", help="JSON object mapping source terms to required target terms")
    parser.add_argument("--character-name-style", choices=["auto", "off", "quotes", "parentheses", "model-quotes", "model-parentheses"],
                        help="Default auto: the AI writes names in parentheses (every language) on prompt-capable routes, off for direct MT. Explicit off is respected. quotes/parentheses use approved names.")
    parser.add_argument("--show-name", help="Show or media name for translation consistency")
    parser.add_argument("--cast", dest="cast_file", help="Cast sheet (JSON or CSV: name, gender, aliases, note) for this show")
    parser.add_argument("--cast-scene-list", action="store_true", default=None,
                        help="With a cast sheet, also send the people it knows who appear in each scene, not only on "
                             "the line that names them (can help when names are unusual; a few more tokens; off by "
                             "default because it showed no clear gain on SubNyx's benchmark)")
    parser.add_argument("--series-memory", action="store_true", default=None,
                        help="Reuse and update this show's cast, glossary and translation memory (needs --show-name)")
    parser.add_argument("--translation-style", choices=["natural", "formal", "anime", "literal"], help="Requested translation style")
    parser.add_argument("--target-profile", choices=["auto", "universal", "arabic-media"], help="Target-language quality profile")
    parser.add_argument(
        "--arabic-gender-mode",
        choices=["off", "targeted", "strict"],
        help=(
            "Optional English-to-Arabic LLM handling: off/Standard trusts source "
            "context; targeted/Smart rechecks only detected suspects with nearby "
            "English source cues; strict defaults unresolved human gender to "
            "masculine with high-token per-cue guidance. Ignored for other routes"
        ),
    )
    parser.add_argument(
        "--rtl-inline-style-cleanup",
        choices=RTL_INLINE_STYLE_CLEANUP_MODES,
        help=(
            "Dialogue emphasis before translation: remove (default), keep, or automatic "
            "by target script and text boundaries. Legacy off keeps emphasis and "
            "emphasis uses the previous Arabic-only cleanup."
        ),
    )
    parser.add_argument("--qa-mode", choices=["relaxed", "normal", "pro"], help="Professional subtitle QA strictness")
    parser.add_argument("--confirmed-srt-speakers", help="Comma-separated names: move matching leading [Name] labels in single-speaker SRT cues into context, leaving sound captions intact")
    parser.add_argument(
        "--readability-profile",
        choices=["auto", "general", "compact", "custom"],
        help="Target readability limits; auto selects conservative script-aware defaults",
    )
    parser.add_argument(
        "--readability-config",
        help="Custom readability JSON object or .json path with bounded numeric limits",
    )
    parser.add_argument(
        "--reflow-target", action="store_true",
        help="Opt in to balanced target line breaks without changing cue timing or style",
    )
    parser.add_argument("--formality", choices=["default", "more", "less"], default=None,
                        help="How formal 'you' should be in languages with formal/informal address (Sie/du, "
                             "vous/tu ...); other languages get a softer register hint (default: decided per scene)")
    parser.add_argument("--nfo-context", action="store_true", default=None,
                        help="Add title, genre and a short plot from a local .nfo file beside the media to the "
                             "translation context (sent to the provider; listed in the privacy receipt)")
    parser.add_argument("--rtl-ass-auto-direction", action=argparse.BooleanOptionalAction, default=None,
                        help="Arabic/RTL ASS output: set style Encoding to -1 so libass players keep the word order "
                             "of lines with Latin names (default on for RTL targets; not forced RTL)")
    parser.add_argument("--style-profile", choices=["off", "netflix-arabic"],
                        help="Optional style checks (warnings only, dialogue only; default off)")
    parser.add_argument("--shorten-long-dialogue", action="store_true", default=None,
                        help="With --style-profile netflix-arabic: one request per over-long dialogue line; kept only "
                             "if strictly shorter with every name, number and negation (default off)")
    parser.add_argument("--quality", choices=["fast", "balanced", "refined", "best"],
                        help="Translation quality/cost preset; best (experimental) adds a risk-based bilingual review with stronger "
                             "instructions and more reasoning (OpenRouter, extra cost, not guaranteed better) whose suggestions "
                             "you accept or reject in the review table")
    parser.add_argument("--best-review-model", help="OpenRouter reviewer model ID for Best or full review (extra cost)")
    parser.add_argument("--full-review", action="store_true",
                        help="After translating, ask an OpenRouter reviewer for a second opinion on every cue (extra cost); "
                             "suggestions wait in the review table and are never applied automatically")
    parser.add_argument("--batch-mode", choices=["scene", "fixed", "packed"], help="Scene-aware, fixed, or efficient pause-aware packed batching")
    parser.add_argument("--request-token-limit", type=int, default=None, help="Optional whole-request estimated token ceiling including output allowance; 0 disables")
    parser.add_argument("--rolling-summary", action="store_true", help="Opt in to bounded unverified batch summaries; requires smart/full context and ordered AI batches")
    parser.add_argument("--term-proposals", action="store_true", help="Ask AI batches for unapproved terminology suggestions; extra output tokens, ordered batches")
    parser.add_argument("--review-provider", help="Explicit AI provider for optional semantic review; requires reviewer consent")
    parser.add_argument("--review-model", help="Optional semantic reviewer model, independent of the translator")
    parser.add_argument("--review-max-cues", type=int, default=None, help="Maximum optional semantic review cue passes including strict retries; 0 unlimited, not a token cap")
    parser.add_argument("--reviewer-consent", action="store_true", help="Allow subtitle text and nearby source context to reach the separately selected reviewer")
    parser.add_argument("--batch-tokens", type=int, help="Approximate provider token budget per batch")
    parser.add_argument("--fallback-provider", action="append", default=None, help="Opt-in provider fallback; may be repeated")
    parser.add_argument("--translation-memory", help="SQLite translation-memory path; only approved context matches are reused")
    parser.add_argument("--glossary-analysis", choices=["off", "local", "ai"], help="Optional glossary candidate analysis; AI may add a provider request")
    parser.add_argument("--context-token-budget", type=int, help="Maximum rolling context budget (100-20000)")
    parser.add_argument("--estimate-cost", action="store_true",
                        help="Estimate one --subtitle or --video, then translate. Translation may incur charges.")
    parser.add_argument("--estimate-only", action="store_true",
                        help="Estimate one --subtitle or --video without a provider request or translation")
    parser.add_argument("--price-input-per-million", type=float, help="Input price per million tokens")
    parser.add_argument("--price-output-per-million", type=float, help="Output price per million tokens")
    parser.add_argument("--overwrite", action="store_true",
                        help="Overwrite single-file output. Folder runs use --overwrite-policy and keep existing files.")
    parser.add_argument("--resume", action="store_true", help="Resume from .nyx-progress checkpoint when compatible")
    parser.add_argument("--checkpoint-dir", help="Single-file checkpoint directory for --resume. Folders use --run-dir.")
    parser.add_argument("--translator-note", choices=["auto", "off", "on"], default=None,
                        help="Show Translated by SubNyx (auto/on). Off hides the visible credit for this CLI run only.")
    parser.add_argument("--translator-note-text", default=None, metavar="NAME",
                        help="Add a contributor below the fixed credit for this run. Shipped labels select the brand only.")
    parser.add_argument("--review-csv", nargs="?", const=True, default=False, help="Write review CSV next to output, or to an optional path")
    parser.add_argument("--review-html", nargs="?", const=True, default=False, help="Write a self-contained folder review HTML plus JSON/CSV reports")
    parser.add_argument("--report-json", nargs="?", const=True, default=False, help="Write folder run JSON report (HTML option also writes JSON)")
    parser.add_argument("--review-ui", help="Open a localhost editable review UI for a translated subtitle")
    parser.add_argument("--review-source", help="Source subtitle paired with --review-ui")
    parser.add_argument("--review-memory", help="Optional SQLite translation memory for approvals")
    parser.add_argument("--review-port", type=int, default=8765, help="Local review UI port")
    args = parser.parse_args(argv)
    if (args.folder is not None or args.resume_run is not None) and (args.estimate_cost or args.estimate_only):
        parser.error("--estimate-cost and --estimate-only do not support --folder or --resume-run. "
                     "Use one --subtitle or --video, or preview the folder in the Web GUI.")
    if args.folder is not None:
        if args.subtitle or args.video:
            parser.error("--folder cannot be combined with --subtitle or --video. Choose one input mode.")
        if args.checkpoint_dir is not None:
            parser.error("--checkpoint-dir is for single files only. With --folder, use --run-dir for the "
                         "manifest and --resume to save progress under its checkpoints directory.")
        if args.overwrite:
            print(f"Warning: --overwrite is ignored with --folder. The effective policy is "
                  f"--overwrite-policy {args.overwrite_policy}. Existing files are always preserved.",
                  file=sys.stderr, flush=True)
    if args.estimate_only:
        sources = (args.subtitle or []) + (args.video or [])
        if len(sources) != 1 or not sources[0].strip():
            parser.error("--estimate-only requires exactly one --subtitle or --video input")
        if (args.setup is not None or args.check or args.diagnostics or args.export_support_bundle is not None
                or args.install_deps or args.install_optional_deps or args.review_ui is not None
                or args.provider_capabilities or args.provider_health or args.provider_self_test or args.list_models):
            parser.error("--estimate-only cannot be combined with another action")
        from nyx_ai_translator.gui.contracts import estimate_input_mode
        try:
            estimate_input_mode(Path(sources[0]), "subtitle" if args.subtitle else "video")
        except (OSError, ValueError) as exc:
            parser.error(f"--estimate-only: {exc}")
    # Preserve the CLI's last-value behavior outside estimate-only mode.
    args.subtitle = args.subtitle[-1] if args.subtitle else None
    args.video = args.video[-1] if args.video else None
    if args.parallel is not None and args.parallel < 1:
        parser.error("--parallel must be at least 1")
    if args.request_interval is not None and args.request_interval < 0:
        parser.error("--request-interval cannot be negative")
    cfg = load_config()
    log_directory = (
        Path(args.log_dir).expanduser().resolve()
        if args.log_dir else default_log_directory(config_dir())
    )
    configure_diagnostics(
        log_directory,
        cfg,
        level={
            "info": logging.INFO,
            "warning": logging.WARNING,
            "error": logging.ERROR,
        }[args.log_level],
    )
    activate_diagnostic_context(run_id=new_run_id())
    record_event(
        "cli",
        "cli.started",
        stage="startup",
        status="started",
        version=VERSION,
        platform=platform.system(),
    )
    if args.diagnostics:
        paths = configured_diagnostic_paths() or diagnostic_paths(log_directory)
        print(json.dumps({
            "app": APP_NAME,
            "version": VERSION,
            "logging_available": not bool(diagnostics_configuration_error()),
            "logging_error": diagnostics_configuration_error(),
            "log_directory": str(paths.directory),
            "human_log": str(paths.human_log),
            "event_log": str(paths.event_log),
            "support_bundle": support_bundle_preview(paths.directory),
            "settings_warning": (cfg.get("_runtime") or {}).get("settings_warning", ""),
            "readiness": _diagnostic_readiness(cfg),
        }, ensure_ascii=False, indent=2))
        return 0
    if args.export_support_bundle:
        paths = configured_diagnostic_paths() or diagnostic_paths(log_directory)
        try:
            exported = export_support_bundle(
                Path(args.export_support_bundle),
                log_dir=paths.directory,
                app_version=VERSION,
                readiness=_diagnostic_readiness(cfg),
            )
        except (OSError, ValueError) as exc:
            print(f"Support bundle export failed: {exc}", file=sys.stderr)
            return 1
        print(exported)
        return 0
    # Estimate the same deliberate retry as single-file --resume. Estimate-only
    # stops before dispatch, and an uncertain review is never repeated.
    if args.resume and not args.folder and (args.subtitle or args.video):
        cfg.setdefault("_runtime", {})["retry_rejected_review"] = True
    cfg.setdefault("_runtime", {})["explicit_quality_controls"] = [
        key for key, supplied in (
            ("batch_token_budget", args.batch_tokens is not None),
            ("context_memory", args.context_memory is not None),
            ("qa_mode", args.qa_mode is not None),
        ) if supplied
    ]
    if args.quality is not None:
        cfg["general"]["default_quality"] = args.quality
    if args.domain_pack is not None:
        cfg["general"]["domain_pack"] = args.domain_pack
    ocr_cfg = cfg.setdefault("ocr", OcrSettings().as_dict())
    if args.ocr:
        ocr_cfg["enabled"] = True
    if args.ocr_language:
        ocr_cfg["language"] = args.ocr_language
    if args.ocr_engine:
        ocr_cfg["engine"] = args.ocr_engine
    if args.ocr_components_dir:
        ocr_cfg["components_dir"] = args.ocr_components_dir
    if args.ocr_no_download:
        ocr_cfg["allow_download"] = False
    if args.ocr_install_runtime:
        ocr_cfg["install_confirmed"] = True
    if args.keep_ocr_intermediate:
        ocr_cfg["keep_intermediate"] = True
    cfg["ocr"] = OcrSettings.from_mapping(ocr_cfg).as_dict()
    if args.episode_workers is not None:
        cfg["general"]["episode_workers"] = args.episode_workers
    if args.parallel is not None:
        cfg["general"]["parallel"] = args.parallel
    if args.request_interval is not None:
        cfg["general"]["request_interval"] = args.request_interval
    if args.context_memory is not None:
        cfg["general"]["context_memory"] = args.context_memory
    if args.input_encoding is not None:
        # Validation occurs before any subtitle/provider work.
        from nyx_ai_translator.subtitle_encoding import normalize_encoding
        cfg["general"]["input_encoding"] = normalize_encoding(args.input_encoding)
        cfg.setdefault("_runtime", {})["encoding_choice"] = cfg["general"]["input_encoding"]
    for argument, key in (
        (args.context, "context"), (args.context_file, "context_file"),
        (args.glossary, "glossary"), (args.show_name, "show_name"),
        (args.character_name_style, "character_name_style"),
        (args.cast_file, "cast_file"), (args.series_memory, "series_memory"),
        (args.cast_scene_list, "cast_scene_list"),
        (args.translation_style, "translation_style"), (args.target_profile, "target_profile"),
        (args.arabic_gender_mode, "arabic_gender_mode"),
        (args.rtl_inline_style_cleanup, "rtl_inline_style_cleanup"),
        (args.confirmed_srt_speakers, "confirmed_srt_speakers"),
        (args.qa_mode, "qa_mode"),
        (args.readability_profile, "readability_profile"),
    ):
        if argument is not None:
            cfg["general"][key] = argument
    if args.readability_config is not None:
        try:
            cfg["general"]["readability_config"] = load_readability_config(
                args.readability_config
            )
        except ValueError as exc:
            parser.error(str(exc))
    if args.reflow_target:
        cfg["general"]["reflow_target"] = True
    if args.style_profile:
        cfg["general"]["style_profile"] = args.style_profile
    if args.rtl_ass_auto_direction is not None:
        cfg["general"]["rtl_ass_auto_direction"] = args.rtl_ass_auto_direction
    if args.formality:
        cfg["general"]["formality"] = args.formality
    if args.nfo_context:
        cfg["general"]["nfo_context"] = True
    if args.shorten_long_dialogue:
        cfg["general"]["shorten_long_dialogue"] = True
    if args.best_review_model:
        cfg["general"]["best_review_model"] = args.best_review_model.strip()
    if args.full_review:
        cfg["general"]["full_review"] = True
    if args.context_token_budget is not None:
        if args.context_token_budget < 100 or args.context_token_budget > 20_000:
            parser.error("--context-token-budget must be between 100 and 20000")
        cfg["general"]["context_token_budget"] = args.context_token_budget
    if args.batch_mode is not None:
        cfg["general"]["batch_mode"] = args.batch_mode
        cfg["general"]["scene_aware_batching"] = args.batch_mode == "scene"
    if args.batch_tokens is not None:
        if args.batch_tokens < 100:
            parser.error("--batch-tokens must be at least 100")
        cfg["general"]["batch_token_budget"] = args.batch_tokens
    if args.request_token_limit is not None:
        if args.request_token_limit != 0 and args.request_token_limit < 1024:
            parser.error("--request-token-limit must be 0 or at least 1024")
        cfg["general"]["request_token_limit"] = args.request_token_limit
    for option in ("rolling_summary", "term_proposals", "reviewer_consent"):
        if getattr(args, option):
            cfg["general"][option] = True
    for option in ("review_provider", "review_model", "review_max_cues"):
        if getattr(args, option) is not None:
            cfg["general"][option] = getattr(args, option)
    if args.review_max_cues is not None and args.review_max_cues < 0:
        parser.error("--review-max-cues cannot be negative")
    cfg["general"]["fallback_providers"] = args.fallback_provider or []
    if args.translation_memory is not None:
        cfg["general"]["translation_memory"] = args.translation_memory
    if args.glossary_analysis is not None:
        cfg["general"]["glossary_analysis"] = args.glossary_analysis
    if args.bilingual:
        cfg["general"]["bilingual_output"] = True
    if args.price_input_per_million is not None:
        cfg["general"]["price_input_per_million"] = args.price_input_per_million
    if args.price_output_per_million is not None:
        cfg["general"]["price_output_per_million"] = args.price_output_per_million
    configured_secrets = collect_secret_values(cfg)
    if args.model:
        selected = provider_routing.resolve_provider(args.provider or "auto", cfg)
        if selected in cfg["providers"]:
            cfg["providers"][selected]["model"] = args.model
    openrouter_cfg = cfg["providers"]["openrouter"]
    if args.openrouter_sort:
        openrouter_cfg["sort"] = args.openrouter_sort
    if args.openrouter_provider_order:
        openrouter_cfg["provider_order"] = [item.strip() for item in args.openrouter_provider_order.split(",") if item.strip()]
    if args.openrouter_no_fallbacks:
        openrouter_cfg["allow_fallbacks"] = False
    if args.reasoning_effort:
        openrouter_cfg["reasoning_effort"] = args.reasoning_effort
    if args.folder or args.subtitle or args.video:
        contributor = ""
        label = args.translator_note_text
        if label and label not in credits.PORTABLE:
            if args.translator_note == "off":
                parser.error("--translator-note off cannot be combined with a contributor")
            try:
                contributor = credits.validate_contributor(label)
            except ValueError as exc:
                parser.error(str(exc))
        if label is not None:
            print("--translator-note-text now adds a contributor below the fixed SubNyx credit. "
                  "Shipped labels select only the fixed credit.", file=sys.stderr)
        if has_legacy_credit(cfg):
            print(LEGACY_CREDIT_NOTICE, file=sys.stderr)
        cfg = with_run_credit(cfg, contributor=contributor, cli_off=args.translator_note == "off", previous_text=label)
    if args.setup == "setup":
        install_requirements_prompt()
        return 0
    if args.install_deps:
        install_system_dependencies(assume_yes=args.yes, include_optional=args.install_optional_deps)
        return 0
    if args.check:
        print_requirement_report()
        return 0
    if args.review_ui:
        if not args.review_source:
            parser.error("--review-ui requires --review-source")
        output = Path(args.review_ui)
        review_path = Path(args.review_csv) if isinstance(args.review_csv, str) else output.with_suffix(".review.csv")
        serve_review(ReviewSession(Path(args.review_source), output, review_path, Path(args.review_memory) if args.review_memory else None,
                                       input_encoding=args.input_encoding or "auto"), args.review_port)
        return 0
    provider = args.provider or cfg["general"].get("default_provider", "free")
    targets = normalize_targets(args.target_language, args.targets)
    if args.provider_capabilities:
        print(json.dumps(provider_capability_registry.list_provider_capabilities(), ensure_ascii=False, indent=2))
        return 0
    try:
        if args.provider_health:
            report = provider_discovery.provider_health(provider, cfg, json_get=provider_http.json_get)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["status"] == "ready" else 1
        if args.provider_self_test:
            if not args.yes:
                parser.error("--provider-self-test requires --yes because it makes a real provider request")
            from nyx_ai_translator.providers.self_test import run_provider_transaction
            transaction_report = run_provider_transaction(
                provider, cfg, translate_units,
            )
            print(json.dumps(
                transaction_report.as_dict(), ensure_ascii=False, indent=2,
            ))
            return 0 if transaction_report.status == "passed" else (
                3 if transaction_report.status in {"needs-agent", "not-ready"} else 1
            )
        if args.list_models:
            models = provider_discovery.discover_models(provider, cfg, json_get=provider_http.json_get)
            print(json.dumps([item.as_dict() for item in models], ensure_ascii=False, indent=2))
            return 0
    except Exception as exc:
        print(redact_text(exc, configured_secrets), file=sys.stderr)
        return 1
    if not args.estimate_only and len(targets) > 1 and (
        (args.folder and any(isinstance(arg, str) for arg in (args.report_json, args.review_html)))
        or ((args.subtitle or args.video) and isinstance(args.review_csv, str))
    ):
        print("Multiple targets require automatic companion filenames or separate runs.", file=sys.stderr)
        return 1
    if args.video and not (args.folder or args.subtitle or args.estimate_only):
        if not targets:
            raise SystemExit("--to is required with --video")
        if Path(args.video).suffix.lower() not in VIDEO_EXTENSIONS:
            raise SystemExit("--video requires a supported video file. Use --subtitle for external subtitles.")
        if args.track is not None and not re.fullmatch(r"auto|\s*\+?\d+\s*", args.track, re.IGNORECASE):
            print("--track requires a zero-based subtitle number or 'auto'.", file=sys.stderr)
            return 1
    if args.estimate_cost and not args.estimate_only and targets and (args.subtitle or args.video):
        try:
            _preflight_review(args.review_csv, Path(args.subtitle or args.video), targets[0], cfg, args.overwrite)
        except (OSError, ValueError) as exc:
            print(redact_text(exc, configured_secrets), file=sys.stderr)
            return 1
    if args.folder or args.subtitle or args.video:
        cfg = warn_legacy_pack(cfg)
    if args.estimate_cost or args.estimate_only:
        estimate_source = Path(args.subtitle) if args.subtitle else Path(args.video) if args.video else None
        if args.estimate_only and estimate_source is None:
            parser.error("--estimate-only requires a subtitle or video input")
        if estimate_source:
            try:
                with prepare_estimate_input(
                    estimate_source,
                    cfg,
                    source_language=args.source_language, track_choice=args.track or "auto",
                    preferred_languages=args.subtitle_lang.split(","),
                    progress=lambda msg: print(msg, file=sys.stderr, flush=True),
                ) as prepared:
                    estimate = estimate_file(
                        prepared.path,
                        args.price_input_per_million,
                        args.price_output_per_million,
                        prepared.input_encoding,
                        quality=str(cfg["general"].get("default_quality") or "balanced"),
                        batch_token_budget=args.batch_tokens, provider=provider,
                        cfg=_ocr_input_config(cfg, prepared) if prepared.origin == "ocr" else cfg,
                        source_language=args.source_language, targets=tuple(targets), resume=args.resume,
                        checkpoint_dir=Path(args.checkpoint_dir) if args.checkpoint_dir else None,
                        media_path=estimate_source, metadata_language=prepared.language,
                    )
            except Exception as exc:
                print(
                    f"Estimate failed [{_support_id_for(exc)}]: "
                    f"{redact_text(exc, configured_secrets)}",
                    file=sys.stderr,
                )
                return 3 if str(exc).startswith("needs-ocr:") else 1
            print("estimate: " + json.dumps(estimate, ensure_ascii=False))
            if args.estimate_only:
                return 0
            if estimate.get("resume_blocked"):
                print(estimate.get("checkpoint_notice") or RETIRED_NOTICE, file=sys.stderr)
                return 1
    if args.folder:
        if not targets:
            raise SystemExit("--to is required with --folder")
        if args.resume_run and len(targets) > 1:
            print("A folder run ID can resume only its original target language.", file=sys.stderr)
            return 1
        results = []
        for target in targets:
            try:
                results.extend(translate_folder(
                    Path(args.folder), args.source_language, target, provider, cfg,
                    recursive=args.recursive, track_choice=args.track or "auto",
                    preferred_languages=args.subtitle_lang.split(","), overwrite_policy=args.overwrite_policy,
                    skip_existing=args.skip_existing or args.overwrite_policy == "never", resume=args.resume,
                    review_csv=bool(args.review_csv), progress=lambda msg: print(msg, file=sys.stderr, flush=True),
                    run_dir=Path(args.run_dir) if args.run_dir else None, resume_run=args.resume_run,
                    review_html=args.review_html, report_json=args.report_json or bool(args.review_html),
                    existing_subtitles=args.existing_subtitles,
                ))
            except Exception as exc:
                print(f"Folder translation failed: {redact_text(exc, configured_secrets)}", file=sys.stderr)
                return 1
        counts: dict[str, int] = {}
        for result in results:
            counts[result.status] = counts.get(result.status, 0) + 1
            destination = f" -> {result.output_path}" if result.output_path else ""
            print(f"{result.status}: {result.input_path}{destination}")
        print("summary: " + ", ".join(f"{key}={value}" for key, value in sorted(counts.items())))
        return 1 if counts.get("failed") or counts.get("needs-ocr") else 0
    if args.resume and not args.estimate_cost and (args.subtitle or args.video):
        try:
            preflight_file_targets(
                Path(args.subtitle or args.video), cfg, provider, args.source_language, targets,
                checkpoint_dir=Path(args.checkpoint_dir) if args.checkpoint_dir else None,
            )
        except Exception as exc:
            print(redact_text(exc, configured_secrets), file=sys.stderr)
            return 3 if str(exc).startswith("needs-ocr:") else 1
    if (args.subtitle or args.video) and (args.report_json or args.review_html):
        print("Warning: --report-json and --review-html apply to folder runs only. No folder report requested for this file.",
              file=sys.stderr)
    if args.subtitle:
        if not targets:
            raise SystemExit("--to is required with --subtitle")
        for target in targets:
            try:
                out = translate_input_file(Path(args.subtitle), args.source_language, target, provider, cfg, overwrite=args.overwrite, resume=args.resume, checkpoint_dir=Path(args.checkpoint_dir) if args.checkpoint_dir else None, review_csv=args.review_csv, progress=lambda msg: print(msg, file=sys.stderr, flush=True))
            except Exception as exc:
                print(
                    f"External subtitle translation failed for {target} "
                    f"[{_support_id_for(exc)}]: {redact_text(exc, configured_secrets)}",
                    file=sys.stderr,
                )
                print(_translation_failure_tip(exc), file=sys.stderr)
                return 3 if str(exc).startswith("needs-ocr:") else 1
            print(out)
        return 0
    if args.video:
        for target in targets:
            try:
                video = Path(args.video)
                out = translate_input_file(
                    video, args.source_language, target, provider, cfg,
                    track_choice=args.track, preferred_languages=args.subtitle_lang.split(","),
                    overwrite=args.overwrite, resume=args.resume,
                    checkpoint_dir=Path(args.checkpoint_dir) if args.checkpoint_dir else None,
                    review_csv=args.review_csv, progress=lambda msg: print(msg, file=sys.stderr, flush=True),
                )
            except Exception as exc:
                safe_error = redact_text(exc, configured_secrets)
                if safe_error.startswith("needs-ocr:"):
                    print(f"{safe_error} Support ID: {_support_id_for(exc)}", file=sys.stderr)
                    return 3
                print(
                    f"Embedded subtitle translation failed for {target} "
                    f"[{_support_id_for(exc)}]: {safe_error}",
                    file=sys.stderr,
                )
                print(_translation_failure_tip(exc), file=sys.stderr)
                return 1
            print(out)
        return 0
    return interactive(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
