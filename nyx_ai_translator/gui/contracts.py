"""Versioned contracts shared by the local GUI, workers, and tests."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from enum import StrEnum
import sys
from pathlib import Path
from typing import Any, Literal, Mapping

from nyx_ai_translator.subtitle_encoding import normalize_encoding
from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.pipeline.qa import RTL_INLINE_STYLE_CLEANUP_MODES
from nyx_ai_translator.pipeline.quality import QUALITY_MODES, quality_controls
from nyx_ai_translator.pipeline.readability import resolve_readability_profile
from nyx_ai_translator.subtitles import credits


GUI_SCHEMA_VERSION = 2
InlineStyleCleanup = Literal["remove", "keep", "automatic", "off", "emphasis"]
TEXT_SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".vtt", ".webvtt"})


class JobState(StrEnum):
    CREATED = "created"
    QUEUED = "queued"
    SCANNING = "scanning"
    EXTRACTING = "extracting"
    OCR = "ocr"
    TRANSLATING = "translating"
    WAITING_AGENT = "waiting-agent"
    PAUSED = "paused"
    STOPPING = "stopping"
    VALIDATING = "validating"
    COMPLETED = "completed"
    COMPLETED_WITH_WARNINGS = "completed-with-warnings"
    NEEDS_OCR = "needs-ocr"
    FAILED = "failed"
    STOPPED = "stopped"
    CANCELLED = "cancelled"


TERMINAL_JOB_STATES = frozenset({
    JobState.COMPLETED,
    JobState.COMPLETED_WITH_WARNINGS,
    JobState.NEEDS_OCR,
    JobState.FAILED,
    JobState.STOPPED,
    JobState.CANCELLED,
})


JOB_TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.CREATED: frozenset({JobState.QUEUED, JobState.CANCELLED}),
    JobState.QUEUED: frozenset({JobState.SCANNING, JobState.CANCELLED, JobState.STOPPED, JobState.FAILED}),
    JobState.SCANNING: frozenset({
        JobState.EXTRACTING, JobState.OCR, JobState.TRANSLATING, JobState.VALIDATING,
        JobState.NEEDS_OCR, JobState.FAILED, JobState.STOPPING,
    }),
    JobState.EXTRACTING: frozenset({
        JobState.OCR, JobState.TRANSLATING, JobState.NEEDS_OCR,
        JobState.FAILED, JobState.STOPPING,
    }),
    JobState.OCR: frozenset({
        JobState.TRANSLATING, JobState.NEEDS_OCR, JobState.FAILED,
        JobState.STOPPING,
    }),
    JobState.TRANSLATING: frozenset({
        JobState.WAITING_AGENT, JobState.PAUSED, JobState.STOPPING,
        JobState.VALIDATING, JobState.FAILED,
    }),
    JobState.WAITING_AGENT: frozenset({
        JobState.QUEUED, JobState.STOPPING, JobState.STOPPED, JobState.FAILED,
    }),
    JobState.PAUSED: frozenset({JobState.TRANSLATING, JobState.STOPPING, JobState.STOPPED}),
    JobState.STOPPING: frozenset({JobState.STOPPED, JobState.FAILED}),
    JobState.VALIDATING: frozenset({
        JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS, JobState.FAILED,
    }),
    **{state: frozenset() for state in TERMINAL_JOB_STATES},
}


def can_transition(current: JobState | str, target: JobState | str) -> bool:
    return JobState(target) in JOB_TRANSITIONS[JobState(current)]


def estimate_input_mode(
    path: Path, requested: str, *, durable: bool = False, folder_preview: bool = False,
) -> str:
    """Resolve actual input before allowing local preview or a saved text estimate."""
    from nyx_ai_translator import core

    suffix = path.suffix.casefold()
    if requested == "folder" or path.is_dir():
        if folder_preview and requested in {"auto", "folder"} and path.is_dir():
            return "folder"
        raise ValueError(
            "A folder estimate cannot start a translation job. Use the local folder preview instead."
        )
    if durable and (requested not in {"auto", "subtitle"} or suffix not in TEXT_SUBTITLE_EXTENSIONS
                    or not path.is_file()):
        raise ValueError("An estimate-only job requires an existing external text subtitle.")
    if not path.is_file():
        raise ValueError("Estimate input must be an existing file.")
    if suffix in TEXT_SUBTITLE_EXTENSIONS | core.IMAGE_SUBTITLE_EXTENSIONS:
        mode = "subtitle"
    elif suffix in core.VIDEO_EXTENSIONS:
        mode = "video"
    else:
        raise ValueError("Unsupported estimate input format.")
    if requested not in {"auto", mode}:
        raise ValueError("Estimate input mode does not match the selected file.")
    return mode


class InvalidJobOption(ValueError):
    """Only trusted field names and fixed messages may appear in history."""


def validate_switches(options: Any, prefix: str = "") -> None:
    for item in fields(options):
        if item.type in (bool, "bool") and type(getattr(options, item.name)) is not bool:
            raise InvalidJobOption(f"{prefix}{item.name} must be a boolean")


@dataclass(frozen=True)
class OcrJobOptions:
    enabled: bool = False
    language: str = "auto"
    engine: Literal["auto", "tesseract"] = "auto"
    components_dir: str | None = None
    allow_download: bool = True
    install_runtime: bool = False
    keep_intermediate: bool = False

    def __post_init__(self) -> None:
        validate_switches(self, "ocr.")
        if not isinstance(self.engine, str) or self.engine not in {"auto", "tesseract"}:
            raise ValueError("OCR engine must be auto or tesseract")
        if not isinstance(self.language, str) or not self.language.strip():
            raise ValueError("OCR language cannot be blank")
        if self.components_dir is not None and not isinstance(self.components_dir, str):
            raise InvalidJobOption("ocr.components_dir must be a string or null")


@dataclass(frozen=True)
class GuiJobSpec:
    """Secret-free, serializable description of one GUI translation job."""

    schema_version: int = GUI_SCHEMA_VERSION
    project_path: str | None = None
    input_mode: Literal["auto", "subtitle", "video", "folder"] = "auto"
    input_path: str = ""
    source_language: str = "auto"
    input_encoding: str = "auto"
    target_languages: tuple[str, ...] = ("ar",)
    bilingual: bool = False
    provider: str = "auto"
    model: str | None = None
    openrouter_sort: Literal["price", "throughput", "latency"] | None = None
    openrouter_provider_order: tuple[str, ...] = ()
    openrouter_allow_fallbacks: bool = True
    reasoning_effort: Literal["none", "low", "medium", "high"] = "none"
    track: str = "auto"
    subtitle_languages: tuple[str, ...] = ("eng", "en", "und")
    quality: Literal["fast", "balanced", "refined", "best"] = "balanced"
    translation_style: Literal["natural", "formal", "anime", "literal"] = "natural"
    domain_pack: Literal["none", "fantasy-rpg"] = "none"
    target_profile: Literal["auto", "universal", "arabic-media"] = "auto"
    arabic_gender_mode: Literal["off", "targeted", "strict"] = "off"
    rtl_inline_style_cleanup: InlineStyleCleanup = "remove"
    rtl_ass_auto_direction: bool = True
    character_name_style: Literal["auto", "off", "quotes", "parentheses", "model-quotes", "model-parentheses"] = "auto"
    formality: Literal["default", "more", "less"] = "default"
    nfo_context: bool = False
    confirmed_srt_speakers: str = ""
    qa_mode: Literal["relaxed", "normal", "pro"] = "normal"
    readability_profile: Literal["auto", "general", "compact", "custom"] = "auto"
    readability_config: dict[str, float] = field(default_factory=dict)
    reflow_target: bool = False
    style_profile: Literal["off", "netflix-arabic"] = "off"
    shorten_long_dialogue: bool = False
    full_review: bool = False
    best_review_model: str = ""
    context_memory: Literal["none", "nearby", "smart", "full"] = "smart"
    context: str = ""
    context_file: str | None = None
    glossary: str | None = None
    show_name: str = ""
    cast_file: str | None = None
    cast: tuple[dict[str, Any], ...] = ()
    series_memory: bool = False
    cast_scene_list: bool = False
    batch_mode: Literal["scene", "fixed", "packed"] = "scene"
    batch_tokens: int = 900
    request_token_limit: int = 0
    rolling_summary: bool = False
    term_proposals: bool = False
    review_provider: str = ""
    review_model: str = ""
    review_max_cues: int = 0
    reviewer_consent: bool = False
    scene_gap_seconds: float = 2.0
    parallel: int = 1
    episode_workers: int = 2
    request_interval: float = 0.0
    fallback_providers: tuple[str, ...] = ()
    translation_memory: str | None = None
    glossary_analysis: Literal["off", "local", "ai"] = "off"
    context_token_budget: int = 800
    estimate_cost: bool = True
    estimate_only: bool = False
    price_input_per_million: float | None = None
    price_output_per_million: float | None = None
    recursive: bool = False
    selected_inputs: tuple[str, ...] = ()
    skip_existing: bool = False
    existing_subtitles: Literal["nyx-only", "any-valid", "never-skip"] = "nyx-only"
    overwrite: bool = False
    overwrite_policy: Literal["never", "always"] = "never"
    run_dir: str | None = None
    resume_run: str | None = None
    resume: bool = False
    checkpoint_dir: str | None = None
    translator_note: Literal["auto", "off", "on"] = "auto"
    translator_note_text: str | None = None
    contributor_opt_in: bool = False
    review_csv: bool = False
    review_html: bool = False
    report_json: bool = False
    artifact_directory: str | None = None
    ocr: OcrJobOptions = field(default_factory=OcrJobOptions)

    def __post_init__(self) -> None:
        from nyx_ai_translator.subtitles.speaker_context import confirmed_names
        validate_switches(self)
        if not isinstance(self.translator_note, str):
            raise InvalidJobOption("invalid translator note")
        if self.translator_note_text is not None and not isinstance(self.translator_note_text, str):
            raise InvalidJobOption("The contributor name must be text.")
        if self.contributor_opt_in:
            if self.translator_note == "off":
                raise InvalidJobOption("Only a direct CLI translation can hide the SubNyx credit.")
            try:
                name = credits.validate_contributor(self.translator_note_text or "")
            except ValueError as exc:
                raise InvalidJobOption(str(exc)) from exc
            if not name:
                raise InvalidJobOption("Enter a contributor name or turn off the contributor option.")
        if not isinstance(self.ocr, OcrJobOptions):
            raise InvalidJobOption("ocr must be an OCR options object")
        confirmed_names(self.confirmed_srt_speakers)
        if type(self.schema_version) is not int or self.schema_version != GUI_SCHEMA_VERSION:
            raise InvalidJobOption("unsupported GUI job schema")
        if not isinstance(self.input_path, str) or not self.input_path.strip():
            raise ValueError("input path is required")
        if not self.target_languages or any(not item.strip() for item in self.target_languages):
            raise ValueError("at least one non-empty target language is required")
        normalized_targets = tuple(
            normalize_language(item.strip()) for item in self.target_languages
        )
        if any(item == "auto" for item in normalized_targets):
            raise ValueError("target language cannot be Auto")
        if len(set(normalized_targets)) != len(normalized_targets):
            raise ValueError("duplicate target languages resolve to the same language")
        object.__setattr__(self, "target_languages", normalized_targets)
        if type(self.episode_workers) is not int or not 1 <= self.episode_workers <= 4:
            raise ValueError("episode_workers must be an integer from 1 to 4")
        if self.parallel < 1:
            raise ValueError("parallel must be at least 1")
        if self.request_interval < 0:
            raise ValueError("request interval cannot be negative")
        if self.batch_tokens < 100:
            raise ValueError("batch token budget must be at least 100")
        if self.request_token_limit != 0 and self.request_token_limit < 1024:
            raise ValueError("request token limit must be 0 or at least 1024")
        if self.review_max_cues < 0:
            raise ValueError("review cue budget cannot be negative")
        if (self.review_provider or self.review_model) and not self.reviewer_consent:
            raise ValueError("confirm reviewer consent before using a separate reviewer")
        if self.cast:
            from nyx_ai_translator.projects.cast import normalize_sheet
            object.__setattr__(self, "cast", tuple(normalize_sheet(list(self.cast))[0]["cast"]))
        if self.shorten_long_dialogue and self.style_profile != "netflix-arabic":
            raise ValueError("shortening long dialogue needs the Netflix-Arabic style profile")
        if self.series_memory and not self.show_name.strip():
            raise ValueError("series memory needs a show/media name")
        if self.rolling_summary and self.context_memory not in {"smart", "full"}:
            raise ValueError("rolling summaries require Smart or Full context")
        if not 0.1 <= self.scene_gap_seconds <= 30.0:
            raise ValueError("scene boundary gap must be between 0.1 and 30 seconds")
        if not 100 <= self.context_token_budget <= 20_000:
            raise ValueError("context token budget must be between 100 and 20000")
        if self.estimate_only and not self.estimate_cost:
            raise ValueError("estimate-only requires cost estimation to be enabled")
        if (self.price_input_per_million is None) != (self.price_output_per_million is None):
            raise ValueError("input and output price overrides must be supplied together")
        for value in (self.price_input_per_million, self.price_output_per_million):
            if value is None:
                continue
            if type(value) not in (int, float) or not -sys.float_info.max <= value <= sys.float_info.max:
                raise ValueError("price overrides must be finite numbers")
            if value < 0:
                raise ValueError("price overrides cannot be negative")
        if self.rtl_inline_style_cleanup not in RTL_INLINE_STYLE_CLEANUP_MODES:
            raise InvalidJobOption("invalid rtl inline style cleanup")
        choices: dict[str, set[Any]] = {
            "input_mode": {"auto", "subtitle", "video", "folder"},
            "openrouter_sort": {None, "price", "throughput", "latency"},
            "reasoning_effort": {"none", "low", "medium", "high"},
            "quality": {"fast", "balanced", "refined", "best"},
            "translation_style": {"natural", "formal", "anime", "literal"},
            "domain_pack": {"none", "fantasy-rpg"},
            "target_profile": {"auto", "universal", "arabic-media"},
            "formality": {"default", "more", "less"},
            "arabic_gender_mode": {"off", "targeted", "strict"},
            "character_name_style": {"auto", "off", "quotes", "parentheses", "model-quotes", "model-parentheses"},
            "qa_mode": {"relaxed", "normal", "pro"},
            "readability_profile": {"auto", "general", "compact", "custom"},
            "style_profile": {"off", "netflix-arabic"},
            "context_memory": {"none", "nearby", "smart", "full"},
            "batch_mode": {"scene", "fixed", "packed"},
            "overwrite_policy": {"never", "always"},
            "existing_subtitles": {"nyx-only", "any-valid", "never-skip"},
            "glossary_analysis": {"off", "local", "ai"},
            "translator_note": {"auto", "off", "on"},
        }
        for field_name, allowed in choices.items():
            if getattr(self, field_name) not in allowed:
                raise ValueError(f"invalid {field_name.replace('_', ' ')}")
        if not self.provider.strip():
            raise ValueError("provider cannot be blank")
        normalize_encoding(self.input_encoding)
        resolve_readability_profile(
            self.target_languages[0],
            self.readability_profile,
            self.readability_config,
        )

    def validate_durable_estimate(self, path: Path | None = None) -> None:
        """Check at submission and execution, keeping old queued records readable."""
        if not self.estimate_only:
            return
        if path is None:
            path = Path(self.input_path).expanduser().resolve()
        estimate_input_mode(path, self.input_mode, durable=True)
        if self.selected_inputs or self.resume_run:
            raise ValueError("A saved estimate cannot select or resume a folder batch.")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def durable_dict(self) -> dict[str, Any]:
        """Preserve existing queue rows and agent idempotency keys for jobs without a contributor."""
        payload = self.as_dict()
        if not self.contributor_opt_in:
            payload.pop("contributor_opt_in")
        return payload

    @classmethod
    def from_request(cls, value: Mapping[str, Any]) -> "GuiJobSpec":
        """Fill only absent controls on new requests. Stored specs use from_mapping directly."""
        if not isinstance(value, Mapping):
            raise InvalidJobOption("job must be an object")
        quality = value.get("quality", "balanced")
        if not isinstance(quality, str) or quality not in QUALITY_MODES:
            raise InvalidJobOption("invalid quality")
        controls = quality_controls(quality)
        if value.get("rolling_summary") is True and "context_memory" not in value:
            controls["context_memory"] = "smart"
        spec = cls.from_mapping({**controls, **value})
        # Old queued jobs remain readable, but a new client must confirm each personal credit.
        if spec.translator_note == "off":
            raise InvalidJobOption("Only a direct CLI translation can hide the SubNyx credit.")
        if not spec.contributor_opt_in and spec.translator_note_text and spec.translator_note_text not in credits.PORTABLE:
            raise InvalidJobOption("Confirm the contributor for this job or clear the name.")
        return spec

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "GuiJobSpec":
        if not isinstance(value, Mapping):
            raise InvalidJobOption("job must be an object")
        allowed = {item.name for item in fields(cls)}
        unknown = sorted(set(value) - allowed)
        if unknown:
            raise ValueError("unknown GUI job option(s): " + ", ".join(unknown))
        payload = dict(value)
        for key in (
            "target_languages", "subtitle_languages", "fallback_providers",
            "openrouter_provider_order", "selected_inputs",
        ):
            if key in payload and not isinstance(payload[key], tuple):
                raw = payload[key]
                payload[key] = tuple(raw if isinstance(raw, list) else str(raw).split(","))
        if "ocr" in payload and not isinstance(payload["ocr"], OcrJobOptions):
            raw_ocr = payload["ocr"]
            if not isinstance(raw_ocr, Mapping):
                raise InvalidJobOption("ocr must be an object")
            if set(raw_ocr) - {item.name for item in fields(OcrJobOptions)}:
                raise InvalidJobOption("unknown OCR option")
            payload["ocr"] = OcrJobOptions(**raw_ocr)
        return cls(**payload)


@dataclass(frozen=True)
class GuiEvent:
    job_id: str
    state: JobState
    message: str
    progress_current: int | None = None
    progress_total: int | None = None
    details: dict[str, Any] = field(default_factory=dict)
    schema_version: int = GUI_SCHEMA_VERSION

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["state"] = self.state.value
        return payload


# Every public CLI flag must appear exactly once. Gate 0 tests compare this
# registry against core.main so future CLI additions cannot silently miss the GUI.
PARITY_GROUPS: dict[str, tuple[str, ...]] = {
    "Setup & diagnostics": (
        "--version", "--check", "--install-deps", "--install-optional-deps", "--yes",
        "--diagnostics", "--export-support-bundle", "--log-dir", "--log-level",
    ),
    "Input & folder": (
        "--subtitle", "--video", "--folder", "--recursive", "--skip-existing", "--existing-subtitles",
        "--overwrite-policy", "--run-dir", "--resume-run", "--track", "--subtitle-lang",
    ),
    "OCR": (
        "--ocr", "--ocr-language", "--ocr-engine", "--ocr-components-dir",
        "--ocr-no-download", "--ocr-install-runtime", "--keep-ocr-intermediate",
    ),
    "Languages": ("--from", "--input-encoding", "--to", "--targets", "--bilingual"),
    "Provider Center": (
        "--provider", "--provider-capabilities", "--provider-health",
        "--provider-self-test", "--list-models", "--model",
    ),
    "OpenRouter": (
        "--openrouter-sort", "--openrouter-provider-order", "--openrouter-no-fallbacks", "--reasoning-effort",
    ),
    "Performance & batching": ("--parallel", "--episode-workers", "--request-interval", "--batch-mode", "--batch-tokens", "--request-token-limit"),
    "Translation intelligence": (
        "--context-memory", "--context", "--context-file", "--glossary", "--show-name", "--cast", "--cast-scene-list", "--series-memory",
        "--translation-style", "--domain-pack", "--target-profile", "--arabic-gender-mode",
        "--rtl-inline-style-cleanup", "--rtl-ass-auto-direction", "--formality", "--nfo-context", "--qa-mode", "--quality", "--full-review", "--best-review-model",
        "--confirmed-srt-speakers", "--character-name-style",
        "--readability-profile", "--readability-config", "--reflow-target", "--style-profile",
        "--shorten-long-dialogue",
        "--fallback-provider", "--translation-memory", "--glossary-analysis", "--context-token-budget",
        "--rolling-summary", "--term-proposals", "--review-provider", "--review-model", "--review-max-cues", "--reviewer-consent",
    ),
    "Cost": ("--estimate-cost", "--estimate-only", "--price-input-per-million", "--price-output-per-million"),
    "Jobs": ("--list-recovery", "--save-recovered", "--operation", "--output"),
    "Output & resume": (
        "--overwrite", "--resume", "--checkpoint-dir", "--translator-note", "--translator-note-text",
    ),
    "Reports & review": (
        "--review-csv", "--review-html", "--report-json", "--review-ui",
        "--review-source", "--review-memory", "--review-port",
    ),
}

DERIVED_GUI_OPTIONS = {
    "--domain-pack": "accepted for older jobs only, with a deprecation notice",
    "--version": "displayed automatically in the GUI status line and diagnostics",
    "--diagnostics": "represented by the Setup and diagnostics readiness page",
    "--provider-capabilities": "rendered as the friendly Provider Center capability table",
    "--list-models": "represented by the model discovery action",
    "--review-port": "not applicable to the integrated GUI, which already uses its random loopback port",
}

CLI_ONLY_OPTIONS = {
    "--translator-note": "only a direct CLI translation can hide the visible credit for one run",
    "--install-deps": "system dependency repair command for automation/headless use",
    "--install-optional-deps": "optional system dependency repair command for automation/headless use",
    "--log-dir": "expert per-process log-directory override for automation and isolated tests",
    "--log-level": "expert per-process diagnostic-level override; GUI uses the safe information level",
}

NOT_APPLICABLE_GUI_OPTIONS = {
    "--yes": "the GUI uses explicit per-action confirmations instead of a global non-interactive switch",
    "--review-port": DERIVED_GUI_OPTIONS["--review-port"],
}

CLI_GUI_PARITY = {
    option: {
        "panel": panel,
        "exposure": (
            "cli-only" if option in CLI_ONLY_OPTIONS else
            "not-applicable" if option in NOT_APPLICABLE_GUI_OPTIONS else
            "derived" if option in DERIVED_GUI_OPTIONS else "gui"
        ),
        "note": (
            CLI_ONLY_OPTIONS.get(option)
            or NOT_APPLICABLE_GUI_OPTIONS.get(option)
            or DERIVED_GUI_OPTIONS.get(option)
            or "interactive GUI control"
        ),
    }
    for panel, options in PARITY_GROUPS.items()
    for option in options
}

POSITIONAL_GUI_PARITY = {
    "setup": {"panel": "Setup & diagnostics", "exposure": "derived", "note": "first-run setup page"},
}

# Gate 10 machine-audited UI contract. A field can be interactive or explicitly
# derived, but it cannot silently disappear from the regular-user workflow.
GUI_FIELD_SELECTORS: dict[str, tuple[str, ...]] = {
    "schema_version": ("derived:bootstrap",),
    "project_path": ("#activeProjectPath",),
    "input_mode": ("[data-mode]",), "input_path": ("#pathInput",),
    "source_language": ("#sourceLanguage",), "input_encoding": ("#inputEncoding",),
    "target_languages": ("#targetLanguage", "#additionalTargets"),
    "bilingual": ("#bilingualOutput",), "provider": ("#providerSelect",), "model": ("#modelInput",),
    "openrouter_sort": ("#openrouterSort",), "openrouter_provider_order": ("#openrouterProviderOrder",),
    "openrouter_allow_fallbacks": ("#openrouterAllowFallbacks",), "reasoning_effort": ("#reasoningEffort",),
    "track": ("#trackSelect",), "subtitle_languages": ("#subtitleLanguages",),
    "quality": ("#qualitySelect",), "translation_style": ("#translationStyle",),
    "domain_pack": ("derived:legacy-domain-pack",),
    "target_profile": ("#targetProfile",), "arabic_gender_mode": ("#arabicGenderMode",),
    "rtl_inline_style_cleanup": ("#rtlInlineStyleCleanup",),
    "rtl_ass_auto_direction": ("#rtlAssAutoDirection",),
    "character_name_style": ("#characterNameStyle",),
    "formality": ("#formality",),
    "nfo_context": ("#nfoContext",),
    "confirmed_srt_speakers": ("#confirmedSrtSpeakers",),
    "qa_mode": ("#qaMode",),
    "readability_profile": ("#readabilityProfile",),
    "readability_config": ("#readabilityCustom",),
    "reflow_target": ("#reflowTarget",), "full_review": ("#fullReview",),
    "best_review_model": ("#bestReviewModel",),
    "style_profile": ("#styleProfile",), "shorten_long_dialogue": ("#shortenLongDialogue",),
    "context_memory": ("#contextMemory",), "context": ("#contextText",),
    "context_file": ("#contextFile",), "glossary": ("#glossaryPath",), "show_name": ("#showName",),
    "cast_file": ("#jobCastFile",), "cast": ("#jobCastSheet",), "series_memory": ("#seriesMemory",),
    "cast_scene_list": ("#castSceneList",),
    "batch_mode": ("#batchMode",), "batch_tokens": ("#batchTokens",),
    "request_token_limit": ("#requestTokenLimit",),
    "rolling_summary": ("#rollingSummary",), "term_proposals": ("#termProposals",),
    "review_provider": ("#reviewProvider",), "review_model": ("#reviewModel",),
    "review_max_cues": ("#reviewMaxCues",), "reviewer_consent": ("#reviewerConsent",),
    "scene_gap_seconds": ("#sceneGapPreset", "#sceneGapSeconds"), "parallel": ("#parallelWorkers",),
    "request_interval": ("#requestInterval",), "fallback_providers": ("#fallbackProviders",),
    "translation_memory": ("#translationMemory",), "glossary_analysis": ("#glossaryAnalysis",),
    "context_token_budget": ("#contextTokenBudget",), "estimate_cost": ("#estimateCost",),
    "estimate_only": ("#estimateOnly",), "price_input_per_million": ("#priceInput",),
    "price_output_per_million": ("#priceOutput",), "recursive": ("#folderRecursive",),
    "selected_inputs": ("[data-folder-path]",), "skip_existing": ("derived:folderExistingSubtitles",),
    "existing_subtitles": ("#folderExistingSubtitles",),
    "episode_workers": ("#episodeWorkers",),
    "overwrite": ("#overwriteOutput",), "overwrite_policy": ("#folderOverwritePolicy",),
    "run_dir": ("#folderRunDir",), "resume_run": ("#folderResumeRun",), "resume": ("#resumeJob",),
    "checkpoint_dir": ("#checkpointDir",), "translator_note": ("derived:fixed-credit",),
    "contributor_opt_in": ("#contributorOptIn",),
    "translator_note_text": ("#translatorNoteText",), "review_csv": ("#reviewCsv",),
    "review_html": ("#reviewHtml",), "report_json": ("#reportJson",),
    "artifact_directory": ("#artifactDirectory",), "ocr": ("#ocrPanel",),
}

GUI_OCR_FIELD_SELECTORS: dict[str, str] = {
    "enabled": "#ocrEnabled", "language": "#ocrLanguage", "engine": "#ocrEngine",
    "components_dir": "#ocrComponentsDir", "allow_download": "#ocrConsent",
    "install_runtime": "#settingsOcrRuntime", "keep_intermediate": "#keepOcrIntermediate",
}

GUI_ACTION_CONTRACT: dict[str, str] = {
    "inspect-path": "/api/path/validate", "native-picker": "/api/picker",
    "scan-media": "/api/media/scan", "discover-folder": "/api/folders/discover",
    "estimate": "/api/estimate",
    "submit-job": "/api/jobs", "pause": "/api/jobs/{id}/pause",
    "continue": "/api/jobs/{id}/continue", "stop": "/api/jobs/{id}/stop",
    "retry": "/api/jobs/{id}/retry", "run-again": "/api/jobs/{id}/run-again",
        "retry-selected": "/api/jobs/{id}/retry-selected",
    "provider-configure": "/api/providers/{slug}/configure", "provider-health": "/api/providers/{slug}/health",
    "provider-transaction-test": "/api/providers/{slug}/transaction-test",
    "model-discovery": "/api/providers/{slug}/models", "model-select": "/api/providers/{slug}/model",
    "review-open": "/api/review/open", "review-save": "/api/review/{id}/save",
    "review-close": "/api/review/{id}",
    "tm-decision": "/api/review/{id}/tm", "glossary-decision": "/api/review/{id}/glossary",
    "benchmarks": "/api/benchmarks", "diagnostics": "/api/diagnostics", "cleanup": "/api/jobs/cleanup",
    "job-archive": "/api/jobs/{id}/archive",
    "jobs-list": "/api/jobs", "job-read": "/api/jobs/{id}",
    "job-artifact": "/api/jobs/{id}/artifacts/{kind}",
    "playback-open": "/api/playback/open",
    "playback-read": "/api/playback/{playback_id}",
    "playback-prepare": "/api/playback/{playback_id}/prepare",
    "playback-cancel": "/api/playback/{playback_id}/cancel",
    "playback-subtitle-add": "/api/playback/{playback_id}/subtitles/add",
    "playback-subtitle-select": "/api/playback/{playback_id}/subtitles/select",
    "playback-subtitle-remove": "/api/playback/{playback_id}/subtitles/{track_id}",
    "playback-cues": "/api/playback/{playback_id}/tracks/{track_id}/cues",
    "playback-search": "/api/playback/{playback_id}/tracks/{track_id}/search",
    "playback-content": "/api/playback/{playback_id}/tracks/{track_id}/content",
    "playback-undo": "/api/playback/{playback_id}/tracks/{track_id}/undo",
    "playback-redo": "/api/playback/{playback_id}/tracks/{track_id}/redo",
    "playback-save-track": "/api/playback/{playback_id}/tracks/{track_id}/save",
    "playback-save-all": "/api/playback/{playback_id}/save",
    "playback-ocr": "/api/playback/{playback_id}/tracks/{track_id}/ocr",
    "playback-close": "/api/playback/{playback_id}",
    "open-diagnostics-folder": "/api/diagnostics/open-logs",
    "support-bundle-preview": "/api/diagnostics/support-preview",
    "support-bundle-export": "/api/diagnostics/export",
    "settings-read": "/api/settings", "settings-save": "/api/settings",
    "settings-export": "/api/settings/export", "settings-import": "/api/settings/import",
    "data-inventory": "/api/data/inventory", "data-cleanup": "/api/data/cleanup",
    "repair-guidance": "/api/repair-guidance",
    "feature-availability": "/api/features",
    "projects-list": "/api/projects", "project-create": "/api/projects",
    "project-open": "/api/projects/open", "project-inspect": "/api/projects/inspect",
    "project-update": "/api/projects/update", "project-lifecycle": "/api/projects/lifecycle",
    "project-doctor": "/api/projects/doctor",
    "project-doctor-export": "/api/projects/doctor/export",
    "project-terminology": "/api/projects/terminology",
    "project-terminology-import-preview": "/api/projects/terminology/import-preview",
    "project-terminology-import-apply": "/api/projects/terminology/import-apply",
    "project-terminology-export": "/api/projects/terminology/export",
    "project-consistency-audit": "/api/projects/consistency/audit",
    "project-consistency-results": "/api/projects/consistency",
    "project-consistency-resolve": "/api/projects/consistency/resolve",
    "project-consistency-correct": "/api/projects/consistency/correct",
    "project-comparison-plan": "/api/projects/comparisons/plan",
    "project-comparison-start": "/api/projects/comparisons/start",
    "project-comparison-results": "/api/projects/comparisons",
    "project-comparison-rate": "/api/projects/comparisons/rate",
}
