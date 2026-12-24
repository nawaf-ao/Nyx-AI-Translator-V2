"""Checkpoint serialization and compatibility checks."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, cast

from nyx_ai_translator.diagnostics import record_exception
from nyx_ai_translator.languages import target_is_arabic
from nyx_ai_translator.providers.routing import normalize_provider_alias
from nyx_ai_translator.subtitles.credits import DEFAULT_TRANSLATOR_NOTE, PORTABLE


TRANSLATION_CONTRACT_VERSION = 2
# Stored separately so the default translation digest remains byte-for-byte
# compatible with Phase 53. Never substitute current user preferences here.
_CONTRACT_REVISION = 1
_OUTPUT_DEFAULTS = {
    "default_report_json": True, "default_review_csv": False, "default_review_html": False,
    "default_artifact_directory": "", "overwrite_existing": False, "bilingual_output": False,
}
_PREVIOUS_PROMPT = "entity-quotes-2"
LLM_TRANSLATION_PROMPT_REVISION = "dialogue-3"
ARABIC_REFINEMENT_REVISION = "explicit-only-1"
RETIRED_NOTICE = (
    "Resume stopped. This saved job used an earlier translation policy. "
    "Saved work is preserved. Starting a new translation without resume may incur charges."
)
AMBIGUOUS_NOTICE = (
    "Resume stopped. Saved progress conflicts or cannot be verified. "
    "Starting a new translation without resume may repeat requests and incur charges."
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
    historical: bool = False, previous_credits: set[str] | None = None,
) -> str:
    """Fingerprint every setting that may change translated subtitle text.

    Operational settings such as output paths and progress reporting are excluded;
    prompt, model, quality, context, glossary, QA, reflow, and routing settings are
    deliberately conservative so a changed translation contract starts cleanly.
    """
    general = dict(cfg.get("general") or {})
    if not (historical or legacy):
        general.update(_OUTPUT_DEFAULTS)
    # Credit presentation is local. Preserve the old default digest byte for byte.
    general.pop("_credit_contributor", None)
    general.update(add_translator_note=True, translator_note_text="Translated By Nyx Translator")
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
    snapshot = _stable_contract_value(payload)

    def digest() -> str:
        raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    canonical = digest()
    if previous_credits is not None:
        previous_credits.add(canonical)
        # Before the change, both the visible switch and the exact label entered the
        # digest. Reproduce the *entire* old contract, changing only these two fields.
        labels = set(PORTABLE)
        saved = runtime.get("credit_profile", (None, None))[1]
        for value in ((cfg.get("general") or {}).get("translator_note_text"), saved, runtime.get("credit_request_text")):
            if isinstance(value, str):
                labels.add(value)
        labels.discard(DEFAULT_TRANSLATOR_NOTE)  # Already mapped to the old spelling in Phase 57.
        for label in labels:
            for visible in (True, False):
                snapshot["general"].update(add_translator_note=visible, translator_note_text=label)
                previous_credits.add(digest())
    return canonical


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


def resume_contract(cfg: dict[str, Any], provider: str, source: str, target: str, *, legacy: bool = False,
                    previous_credits: set[str] | None = None) -> str:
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
    # Durable Jobs and folder runs still bind their original output layout
    # and overwrite setting, even when a new job can reuse the primary cues.
    return translation_contract_fingerprint(
        {**cfg, "general": general}, provider, source, target,
        context_fingerprint=json.dumps(_stable_contract_value(extra), sort_keys=True), legacy=legacy,
        historical=True, previous_credits=previous_credits,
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


def _cleanup_temporary(action: Callable[[], None], operation: str, original: BaseException) -> None:
    """Report secondary failures without hiding the save error or logging paths."""
    try:
        action()
    except Exception as exc:
        original.add_note(f"Could not {operation} the temporary progress file.")
        with suppress(Exception):
            record_exception("checkpoint", "checkpoint.cleanup.failed", exc,
                             stage="checkpoint-cleanup", state=operation)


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
        "contract_revision": _CONTRACT_REVISION,
        "credit_normalized": True,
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
    handle = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent,
        prefix=f".{path.name}.", suffix=".tmp", delete=False,
    )
    temporary = Path(handle.name)
    try:
        try:
            if handle.write(serialized) != len(serialized):
                raise OSError("Incomplete write to the temporary progress file.")
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException as exc:
            # A second flush during close can fail for the same full disk.
            _cleanup_temporary(handle.close, "close", exc)
            raise
        handle.close()
        os.replace(temporary, path)
    except BaseException as exc:
        _cleanup_temporary(lambda: temporary.unlink(missing_ok=True), "remove", exc)
        raise


def compatible_checkpoint(
    path: Path, input_path: Path, source_language: str,
    target_language: str, provider: str,
    context_fingerprint: str | None = None,
    model: str | None = None,
    contract_fingerprint: str | None = None,
    input_sha256: str = "", cue_ids: set[str] | None = None,
) -> dict[str, Any]:
    state = load_checkpoint(path)
    if not _matches_source(state, input_path, input_sha256, source_language, target_language, provider, model):
        return {}
    if context_fingerprint is not None and state.get("context_fingerprint", "") != context_fingerprint:
        return {}
    if (
        contract_fingerprint is not None
        and state.get("contract_fingerprint", "") != contract_fingerprint
    ):
        return {}
    return state if _valid_progress(state, cue_ids) else {}


def _matches_source(state: dict[str, Any], path: Path, digest: str, source: str, target: str,
                    provider: str, model: str | None) -> bool:
    version = state.get("schema_version", 1)
    return (type(version) is int and version in (1, 2, 3)
            and state.get("source_language") == source and state.get("target_language") == target
            and state.get("provider") == provider and (model is None or state.get("model", "") == model)
            and state.get("input_sha256") == (digest or file_sha256(path)))


def _valid_progress(state: dict[str, Any], cue_ids: set[str] | None) -> bool:
    translations = state.get("translations")
    passes = state.get("review_cue_passes", 0)
    revision = state.get("contract_revision", _CONTRACT_REVISION)
    return (type(revision) is int and revision == _CONTRACT_REVISION
            and state.get("credit_normalized", True) is True
            and ("contract_revision" not in state or "review_cue_passes" in state)
            and isinstance(translations, dict)
            and (cue_ids is None or translations.keys() <= cue_ids)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in translations.items())
            and type(passes) is int and passes >= 0 and isinstance(state.get("context_metadata", {}), dict))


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


def _best_progress(matches: Iterable[tuple[Path, dict[str, Any]]]) -> tuple[Path, dict[str, Any]] | None:
    """Pick one record covering all compatible evidence. Never combine records."""
    best = None
    rank = (-1, False)
    evidence: dict[str, tuple[str, bool, bool]] = {}
    review: tuple[int, Any] | None = None
    for candidate, state in matches:
        metadata = state.get("context_metadata", {})
        unresolved = metadata.get("unresolved_cue_ids", [])
        blocked = metadata.get("blocked_cue_ids", [])
        if (not isinstance(unresolved, list) or not isinstance(blocked, list)
                or not all(isinstance(uid, str) for uid in (*unresolved, *blocked))):
            raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
        unresolved, blocked = set(unresolved), set(blocked)
        for uid, text in state["translations"].items():
            cue = text, uid in unresolved, uid in blocked
            if evidence.setdefault(uid, cue) != cue:
                raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
        passes = state.get("review_cue_passes", 0)
        outcomes = metadata.get("review_outcomes", [])
        spent = bool(passes or outcomes != [])
        if spent:
            if review is not None and review != (passes, outcomes):
                raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
            review = passes, outcomes
        score = len(state["translations"]), spent
        if score >= rank:  # Scan newest index first, keep the lowest index on ties.
            best, rank = (candidate, state), score
    # A larger primary cannot erase a smaller record's review reservation.
    if best and rank != (len(evidence), review is not None):
        raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
    return best


def _occupied_slots(preferred: Path) -> Iterable[tuple[int, Path]]:
    """Visit newer slots before older ones, even when there are gaps."""
    suffix = os.path.normcase("." + preferred.name)
    if preferred.parent.is_dir():
        indices = set()
        for entry in preferred.parent.iterdir():
            name = os.path.normcase(entry.name)
            if not name.endswith(suffix):
                continue
            number = name.removesuffix(suffix)
            if (len(number) <= 5 and number.isascii() and number.isdigit()
                    and not number.startswith("0") and 2 <= int(number) <= 10000):
                indices.add(int(number))
        for index in sorted(indices, reverse=True):
            yield index, preferred.with_name(f"{index}.{preferred.name}")
    if os.path.lexists(preferred):
        yield 1, preferred


def resume_slot(
    path: Path, checkpoint_dir: Path | None, checkpoint_path: Path,
    effective_source_language: str, target_language: str, provider: str,
    context_fingerprint: str, model: str, contract_fingerprint: str,
    *, input_sha256: str = "", cue_ids: set[str] | None = None, cfg: dict[str, Any] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Keep incompatible slots intact, including historical automatic routes."""
    runtime = (cfg or {}).get("_runtime", {})
    runtime.pop("fresh_start_slot", None)
    retired = ambiguous = False
    credit_contracts: dict[bool, set[str]] = {}
    prior: set[str] | None = None

    def read_progress(candidate: Path, *, target_active: bool = False) -> dict[str, Any]:
        nonlocal retired, ambiguous, prior
        if candidate.is_symlink() or not candidate.is_file() or candidate.lstat().st_nlink != 1:
            return {}
        state = load_checkpoint(candidate)
        if not _matches_source(state, path, input_sha256, effective_source_language, target_language, provider, model):
            return {}
        saved = state.get("contract_fingerprint", "")
        same_context = state.get("context_fingerprint", "") == context_fingerprint
        unmarked = "contract_revision" not in state
        if state.get("credit_normalized", True) is not True:
            raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
        old_credit = "credit_normalized" not in state
        matches_contract = saved == contract_fingerprint
        if same_context and cfg and old_credit and not matches_contract and isinstance(saved, str):
            # Pre-revision files additionally included the original output preferences.
            for historical in (False, True) if unmarked else (False,):
                if historical not in credit_contracts:
                    credit_contracts[historical] = set()
                    translation_contract_fingerprint(
                        cfg, provider, effective_source_language, target_language,
                        context_fingerprint=context_fingerprint, historical=historical,
                        previous_credits=credit_contracts[historical])
                if saved in credit_contracts[historical]:
                    matches_contract = True
                    break
        if same_context and matches_contract:
            if not _valid_progress(state, cue_ids):
                raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
            return state
        if not cfg or (target_active and not old_credit):
            return {}
        # An upgraded default can also change sentence-layout context.
        metadata = state.get("context_metadata", {})
        if (runtime.get("inline_style_revision") and state.get("translations")
                and isinstance(metadata, dict) and "rtl_inline_style_cleanup" not in metadata):
            retired = True
        if not same_context:
            if old_credit and not retired:
                raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
            return {}
        if prior is None:
            prior = _retired_contracts(cfg, provider, effective_source_language, target_language, context_fingerprint)
        if (isinstance(saved, str) and saved in prior) or (not saved and _arabic_refinement(cfg, provider, target_language)):
            retired = True
        elif old_credit:
            # The old label might be unknown. Never guess it or submit a second paid request.
            raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
        elif unmarked or not _valid_progress(state, cue_ids) or not isinstance(saved, str) or not saved:
            # An opaque old digest could differ only in an output preference.
            # We cannot infer the old setting or safely retry a spent review.
            if state.get("review_cue_passes") or (isinstance(metadata, dict) and metadata.get("review_outcomes")):
                raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
            ambiguous = True
        return {}

    occupied = iter(_occupied_slots(checkpoint_path))
    restarted = False

    def matches() -> Iterable[tuple[Path, dict[str, Any]]]:
        nonlocal restarted
        for index, candidate in occupied:
            if not (state := read_progress(candidate)):
                continue
            metadata = state.get("context_metadata", {})
            if "fresh_start_slot" in metadata:
                start = metadata["fresh_start_slot"]
                if "contract_revision" not in state or type(start) is not int or start != index:
                    raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
                # A verified old credit may be reused but cannot supersede a different digest.
                restarted = state.get("contract_fingerprint") == contract_fingerprint
            yield candidate, state
            if restarted:
                break

    first = 1
    if runtime.get("fresh_translation"):
        # A deliberate restart supersedes older work only after a successful
        # save, and only for this exact input, route, context and contract.
        first = next(occupied, (0, checkpoint_path))[0] + 1
    else:
        best = _best_progress(matches())
        if restarted and best:
            if start := best[1].get("context_metadata", {}).get("fresh_start_slot"):
                runtime["fresh_start_slot"] = start
            return best
        # An input-only legacy record is read-only and cannot supersede an
        # occupied target-specific file. Its spent review must still be
        # accounted for in a verified migration, including any later passes.
        legacy = read_progress(checkpoint_path_for(path, checkpoint_dir), target_active=bool(best))
        if not best and legacy and not os.path.lexists(checkpoint_path):
            return checkpoint_path, legacy
        if legacy and "credit_normalized" not in legacy:
            if not best or not legacy["translations"].items() <= best[1]["translations"].items():
                raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
        spent = legacy.get("review_cue_passes", 0)
        outcomes = legacy.get("context_metadata", {}).get("review_outcomes", [])
        if spent or outcomes != []:
            current = best[1].get("context_metadata", {}).get("review_outcomes", []) if best else []
            if not spent or not isinstance(current, list) or len(current) < spent or current[:spent] != outcomes:
                raise RetiredCheckpoint(AMBIGUOUS_NOTICE)
        if best:
            return best
        if retired or ambiguous:
            raise RetiredCheckpoint(RETIRED_NOTICE if retired else AMBIGUOUS_NOTICE)

    for index in range(first, 10001):
        slot = checkpoint_path if index == 1 else checkpoint_path.with_name(f"{index}.{checkpoint_path.name}")
        if not os.path.lexists(slot):
            if runtime.get("fresh_translation"):
                runtime["fresh_start_slot"] = index
            return slot, {}
    raise ValueError("No free checkpoint slot")
