"""Checkpoint serialization and compatibility checks."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, cast

from nyx_ai_translator.diagnostics import record_exception
from nyx_ai_translator.languages import target_is_arabic
from nyx_ai_translator.providers.routing import normalize_provider_alias
from nyx_ai_translator.subtitles.credits import DEFAULT_TRANSLATOR_NOTE


TRANSLATION_CONTRACT_VERSION = 2
_PREVIOUS_PROMPT = "entity-quotes-2"
LLM_TRANSLATION_PROMPT_REVISION = "dialogue-3"
ARABIC_REFINEMENT_REVISION = "explicit-only-1"
RETIRED_NOTICE = (
    "Resume stopped. This saved job used an earlier translation policy. "
    "Saved work is preserved. Starting a new translation without resume may incur charges."
)


class RetiredCheckpoint(ValueError):
    """Progress that must not silently cause a new round of requests."""


def _uses_prompt(provider: str, general: dict[str, Any]) -> bool:
    from nyx_ai_translator.pipeline.profiles import profile_generation_enforced

    routes = [provider, general.get("review_provider"), *(general.get("fallback_providers") or [])]
    return provider == "auto" or any(profile_generation_enforced(r) for r in routes if isinstance(r, str) and r)


def affected_resume(cfg: dict[str, Any], provider: str, target: str) -> bool:
    general = cfg.get("general") or {}
    name = normalize_provider_alias(provider)
    if name == "auto" and general.get("default_provider"):
        name = normalize_provider_alias(general["default_provider"])
    return _uses_prompt(name, general) or _arabic_refinement(cfg, name, target)


def _arabic_refinement(cfg: dict[str, Any], provider: str, target: str) -> bool:
    if not target_is_arabic(target):
        return False
    general = cfg.get("general") or {}
    primary = normalize_provider_alias(provider)
    if primary == "auto":
        primary = normalize_provider_alias(str(general.get("default_provider") or ""))
    return (str(general.get("domain_pack") or "none").casefold() == "fantasy-rpg"
            or primary == "free"
            or any(normalize_provider_alias(name) == "free" for name in general.get("fallback_providers") or []))


def _stable_contract_value(value: Any) -> Any:
    if is_dataclass(value):
        return _stable_contract_value(asdict(cast(Any, value)))
    if isinstance(value, Path):
        try:
            return {
                "path": str(value.resolve()),
                "sha256": file_sha256(value) if value.is_file() else "missing",
            }
        except OSError:
            return {"path": str(value), "sha256": "unreadable"}
    if isinstance(value, dict):
        return {
            str(key): _stable_contract_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            if str(key).casefold() not in {
                "api_key", "credential_source", "credential_mode", "api_key_present",
            }
        }
    if isinstance(value, (list, tuple, set)):
        return [_stable_contract_value(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def translation_contract_fingerprint(
    cfg: dict[str, Any], provider: str, source_language: str,
    target_language: str, *, context_fingerprint: str = "", legacy: bool = False,
) -> str:
    """Fingerprint every setting that may change translated subtitle text.

    Operational settings such as output paths and progress reporting are excluded;
    prompt, model, quality, context, glossary, QA, reflow, and routing settings are
    deliberately conservative so a changed translation contract starts cleanly.
    """
    general = dict(cfg.get("general") or {})
    # Keep the v0.20.4 spelling in the hash only. The local credit is added
    # after translation, so a rename must not resend completed cues on resume.
    if general.get("translator_note_text") == DEFAULT_TRANSLATOR_NOTE:
        general["translator_note_text"] = "Translated By Nyx Translator"
    # Keep reuses the exact pre-upgrade contract of its legacy spelling.
    if general.get("rtl_inline_style_cleanup") == "keep":
        general["rtl_inline_style_cleanup"] = "off"
    if not general.get("confirmed_srt_speakers"):
        general.pop("confirmed_srt_speakers", None)
    for key in (
        "output_dir", "overwrite", "resume", "parallel", "episode_workers", "request_interval",
        "price_input_per_million", "price_output_per_million",
        # The full review runs after the translation is saved and never changes its text.
        "full_review", "best_review_model", "best_review_effort",
        # Phase 24 Gate 4: the bound cast facts and series glossary enter the context fingerprint instead.
        "cast_file", "cast", "series_memory", "style_profile", "shorten_long_dialogue",
        "rtl_ass_auto_direction",
    ):
        general.pop(key, None)
    runtime = cfg.get("_runtime") or {}
    runtime_contract = {
        key: runtime[key]
        for key in (
            "target_profile", "explicit_quality_controls", "provider_model_fallbacks", "inline_style_revision",
        )
        if key in runtime
    }
    provider_name = normalize_provider_alias(provider)
    payload = {
        "contract_version": TRANSLATION_CONTRACT_VERSION,
        "provider": provider_name,
        "source_language": source_language,
        "target_language": target_language,
        "model": provider_model_name(provider_name, cfg),
        "provider_settings": (cfg.get("providers") or {}).get(provider_name, {}),
        "reviewer_settings": (cfg.get("providers") or {}).get(
            str(general.get("review_provider") or provider_name), {}),
        "general": general,
        "runtime": runtime_contract,
        "context_fingerprint": context_fingerprint,
    }
    # Old contracts named backups but did not bind their endpoints or models.
    # Keep single-route checkpoints compatible and isolate unproven backup chains.
    if general.get("fallback_providers"):
        payload["backup_settings"] = [
            (cfg.get("providers") or {}).get(normalize_provider_alias(name), {})
            for name in general["fallback_providers"]
        ]
    # Do not silently mix translations from two prompt versions on resume.
    # A direct-only MT run has no LLM prompt of its own.
    if _uses_prompt(provider_name, general):
        payload["llm_prompt_revision"] = _PREVIOUS_PROMPT if legacy else LLM_TRANSLATION_PROMPT_REVISION
    if not legacy and ARABIC_REFINEMENT_REVISION and _arabic_refinement(cfg, provider, target_language):
        payload["arabic_refinement"] = ARABIC_REFINEMENT_REVISION
    raw = json.dumps(
        _stable_contract_value(payload), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verified_file(path: Path, digest: str | None) -> bool:
    """Resolve authorization before reading. DrivePool file IDs and mtimes are not stable."""
    from nyx_ai_translator.agent.security import current_policy

    current_policy().resolve(path, label="resume file")
    try:
        return bool(digest and path.is_absolute() and path.resolve(strict=True) == path
                    and path.is_file() and file_sha256(path) == digest)
    except (OSError, RuntimeError):
        return False


def resume_contract(cfg: dict[str, Any], provider: str, source: str, target: str, *, legacy: bool = False) -> str:
    """Bind the translation contract and local output choices, excluding run-time controls."""
    general = dict(cfg["general"])
    if normalize_provider_alias(provider) == "auto" and affected_resume(cfg, provider, target) and not legacy:
        from nyx_ai_translator.providers.routing import resolve_provider

        provider = resolve_provider(provider, cfg)
    for key in ("default_report_json", "default_review_html", "default_review_csv", "default_artifact_directory",
                "default_provider", "default_source_language", "default_target_language"):
        general.pop(key, None)
    extra = {k: general.get(k) for k in ("style_profile", "shorten_long_dialogue", "rtl_ass_auto_direction",
                                         "cast", "series_memory")}
    for key in ("context_file", "cast_file", "glossary"):
        value = general.get(key)
        if value and isinstance(value, str):
            from nyx_ai_translator.agent.security import current_policy

            extra[key] = current_policy().resolve(Path(value).expanduser(), label=key)
    ocr = cfg.get("ocr") or {}
    extra["ocr"] = {k: ocr.get(k) for k in ("enabled", "engine", "language", "confidence_threshold")}
    return translation_contract_fingerprint(
        {**cfg, "general": general}, provider, source, target,
        context_fingerprint=json.dumps(_stable_contract_value(extra), sort_keys=True), legacy=legacy,
    )


def checkpoint_path_for(input_path: Path, checkpoint_dir: Path | None = None,
                        target_language: str | None = None) -> Path:
    """Omitting the target identifies the pre-31b, read-only fallback."""
    directory = checkpoint_dir or (input_path.parent / ".nyx-progress")
    name = input_path.name.replace(os.sep, "_").replace(":", "_")
    if target_language is not None:
        key = hashlib.sha256(target_language.encode("utf-8")).hexdigest()[:24]
        if len(name.encode("utf-8")) > 145:
            name = name[:30] + "-" + hashlib.sha256(os.fsencode(name)).hexdigest()[:20]
        name += "." + key
    return Path(directory) / f"{name}.translate_state.json"


def provider_model_name(provider: str, cfg: dict[str, Any]) -> str:
    return str((cfg.get("providers") or {}).get(normalize_provider_alias(provider), {}).get("model", ""))


def load_checkpoint(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("checkpoint root must be an object")
        return value
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        # Resume is an optimization. A damaged progress file must never block a
        # clean translation restart or be mistaken for completed work.
        record_exception(
            "checkpoint",
            "checkpoint.ignored",
            exc,
            stage="checkpoint-recovery",
            state="corrupt",
        )
        return {}


def save_checkpoint(
    path: Path, input_path: Path, source_language: str, target_language: str,
    provider: str, model: str, translations: dict[str, str],
    warnings: list[str] | None = None,
    source_resolution: dict[str, Any] | None = None,
    context_fingerprint: str = "",
    contract_fingerprint: str = "",
    context_metadata: dict[str, Any] | None = None,
    review_cue_passes: int = 0, input_sha256: str = "",
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 3,
        "input_path": str(input_path),
        "input_sha256": input_sha256 or file_sha256(input_path),
        "source_language": source_language,
        "target_language": target_language,
        "provider": provider,
        "model": model,
        "translations": {str(key): value for key, value in translations.items()},
        "warnings": warnings or [],
        "source_resolution": source_resolution or {},
        "context_fingerprint": context_fingerprint,
        "contract_fingerprint": contract_fingerprint,
        "context_metadata": context_metadata or {},
        "review_cue_passes": review_cue_passes,
    }
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
            temporary = Path(handle.name)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def compatible_checkpoint(
    path: Path, input_path: Path, source_language: str,
    target_language: str, provider: str,
    context_fingerprint: str | None = None,
    model: str | None = None,
    contract_fingerprint: str | None = None,
    input_sha256: str = "", cue_ids: set[str] | None = None,
) -> dict[str, Any]:
    state = load_checkpoint(path)
    if not state:
        return {}
    translations = state.get("translations")
    version = state.get("schema_version", 1)
    if (type(version) is not int or version not in (1, 2, 3)
            or not isinstance(translations, dict)
            or (cue_ids is not None and not translations.keys() <= cue_ids)
            or not all(isinstance(k, str) and isinstance(v, str) for k, v in translations.items())
            or type(state.get("review_cue_passes", 0)) is not int
            or state.get("review_cue_passes", 0) < 0
            or not isinstance(state.get("context_metadata", {}), dict)):
        return {}
    if state.get("input_sha256") != (input_sha256 or file_sha256(input_path)):
        return {}
    if state.get("source_language") != source_language or state.get("target_language") != target_language:
        return {}
    if state.get("provider") != provider:
        return {}
    if model is not None and state.get("model", "") != model:
        return {}
    if context_fingerprint is not None and state.get("context_fingerprint", "") != context_fingerprint:
        return {}
    if (
        contract_fingerprint is not None
        and state.get("contract_fingerprint", "") != contract_fingerprint
    ):
        return {}
    return state


def _retired_contracts(cfg: dict[str, Any], provider: str, source: str, target: str, context: str) -> set[str]:
    # Reproduce only otherwise identical jobs. Saved settings could explicitly
    # select a pack, specify none, or omit the setting entirely.
    general = dict(cfg["general"])
    saved = general.pop("domain_pack", None)
    old = {**cfg, "general": general}
    fingerprints = set()
    for pack in ("", None, "none", "fantasy-rpg", saved):
        if pack != "":
            general["domain_pack"] = pack
        if affected_resume(old, provider, target):
            fingerprints.add(translation_contract_fingerprint(
                old, provider, source, target, context_fingerprint=context, legacy=True))
    return fingerprints


def resume_slot(
    path: Path, checkpoint_dir: Path | None, checkpoint_path: Path,
    effective_source_language: str, target_language: str, provider: str,
    context_fingerprint: str, model: str, contract_fingerprint: str,
    *, input_sha256: str = "", cue_ids: set[str] | None = None, cfg: dict[str, Any] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Keep incompatible slots intact, including historical automatic routes."""
    guard = bool(cfg and not (cfg.get("_runtime") or {}).get("fresh_translation"))
    check_style = bool(guard and cfg and (cfg.get("_runtime") or {}).get("inline_style_revision"))
    retired = False
    prior: set[str] = set()

    def read_progress(candidate: Path) -> dict[str, Any]:
        nonlocal retired
        if candidate.is_symlink() or not candidate.is_file() or candidate.lstat().st_nlink != 1:
            return {}
        state = compatible_checkpoint(
            candidate, path, effective_source_language, target_language, provider,
            model=model,
            input_sha256=input_sha256, cue_ids=cue_ids,
        )
        saved = state.get("contract_fingerprint", "")
        same_context = state.get("context_fingerprint", "") == context_fingerprint
        if not state or (same_context and saved == contract_fingerprint):
            return state
        # An upgraded default can also change sentence-layout context. Do
        # not silently rebill old progress, even when that context differs.
        if (check_style and state["translations"]
                and "rtl_inline_style_cleanup" not in state.get("context_metadata", {})):
            retired = True
        if not same_context:
            return {}
        if guard and cfg and not retired and isinstance(saved, str):
            if not prior:
                prior.update(_retired_contracts(cfg, provider, effective_source_language,
                                                target_language, context_fingerprint))
            retired = saved in prior or (not saved and _arabic_refinement(cfg, provider, target_language))
        return {}

    # Never overwrite another contract, malformed state, or the legacy
    # input-only checkpoint. Stable numbered slots also survive a restart.
    preferred = checkpoint_path
    legacy = checkpoint_path_for(path, checkpoint_dir)
    if not os.path.lexists(preferred):
        state = read_progress(legacy)
    else:
        for slot in range(2, 10002):
            state = read_progress(checkpoint_path)
            if state or not os.path.lexists(checkpoint_path):
                break
            checkpoint_path = preferred.with_name(f"{slot}.{preferred.name}")
        else:
            raise ValueError("No free checkpoint slot")
    if guard and not state and preferred.parent.is_dir():
        # Missing slots must not hide newer compatible progress or a retired
        # checkpoint. The input-only legacy slot remains read-only, and cannot
        # override an existing target-specific file.
        if preferred != checkpoint_path:
            read_progress(legacy)
        suffix = "." + preferred.name
        vacancy = 1 if preferred == checkpoint_path else int(checkpoint_path.name.split(".")[0])
        slots = (p.name.removesuffix(suffix) for p in preferred.parent.iterdir() if p.name.endswith(suffix))
        for index in sorted(int(s) for s in slots if s.isascii() and s.isdigit() and not s.startswith("0")):
            if vacancy < index <= 10000:
                entry = preferred.with_name(f"{index}.{preferred.name}")
                if current := read_progress(entry):
                    return entry, current
        if retired:
            raise RetiredCheckpoint(RETIRED_NOTICE)
    return checkpoint_path, state
