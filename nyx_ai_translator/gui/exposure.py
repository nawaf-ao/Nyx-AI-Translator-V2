"""Authoritative user-interface exposure registry.

The registry answers a different question from the typed GUI job contract: where
can a person actually use or observe a capability?  It deliberately distinguishes
the complete Web GUI, the small terminal menu, automation CLI flags, and automatic
engine guarantees.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal


Surface = Literal[
    "web-gui", "terminal-menu", "direct-cli", "agent-api", "automatic", "internal",
]


@dataclass(frozen=True)
class FeatureExposure:
    id: str
    group: str
    label: str
    description: str
    surfaces: tuple[Surface, ...]
    cli_flags: tuple[str, ...] = ()
    gui_controls: tuple[str, ...] = ()
    note: str = ""

    def public(self) -> dict[str, Any]:
        return asdict(self)


# Every public core CLI flag appears exactly once across these entries.  Tests
# compare this registry with argparse so a new flag cannot silently disappear.
FEATURE_EXPOSURES: tuple[FeatureExposure, ...] = (
    FeatureExposure(
        "version", "Setup", "Application version",
        "Prints the installed SubNyx version for support, scripts, and release verification.",
        ("web-gui", "direct-cli"), ("--version",), ("#versionLabel",),
        note="The GUI displays the version automatically; the CLI prints it and exits.",
    ),
    FeatureExposure(
        "optional-tools", "Setup", "Install optional tools",
        "Shows whether FFmpeg, MKVToolNix and the picture-subtitle reader are installed, installs them after "
        "you confirm, and pre-downloads picture-subtitle language models.",
        ("web-gui",), (), ("#toolsPanel", "#installOcrModels"),
        note="Windows uses winget and macOS uses Homebrew. On Linux SubNyx shows the command to run; it never runs sudo.",
    ),
    FeatureExposure(
        "requirements", "Setup", "Requirements check",
        "Checks Python and required or optional subtitle tools.",
        ("web-gui", "terminal-menu", "direct-cli"), ("--check",),
        ("#refreshDiagnostics",),
    ),
    FeatureExposure(
        "diagnostics-support", "Setup", "Privacy-safe diagnostics and support",
        "Records bounded metadata, assigns support IDs, opens local logs, and exports a sanitized support ZIP without subtitle content or keys.",
        ("web-gui", "terminal-menu", "direct-cli"),
        ("--diagnostics", "--export-support-bundle", "--log-dir", "--log-level"),
        ("#openLogsFolder", "#exportSupportBundle", "#jobSupportActions"),
        note="The GUI uses the standard safe log location and information level; direct CLI can override them for automation.",
    ),
    FeatureExposure(
        "character-name-style", "Output", "Approved character name punctuation",
        "Wrap approved names at export or ask the translation model to recognize names without a cast list.",
        ("web-gui", "direct-cli"), ("--character-name-style",), ("#characterNameStyle",),
    ),
    FeatureExposure(
        "dependency-install", "Setup", "System dependency installation",
        "Installs FFmpeg and optionally MKVToolNix for headless or repair workflows.",
        ("terminal-menu", "direct-cli"),
        ("--install-deps", "--install-optional-deps", "--yes"),
        note="The Web GUI diagnoses and gives repair guidance; it does not execute these CLI commands.",
    ),
    FeatureExposure(
        "external-subtitle", "Input", "External subtitle translation",
        "Translates SRT, ASS, SSA, VTT/WebVTT, or PGS/SUP input.",
        ("web-gui", "terminal-menu", "direct-cli", "agent-api"), ("--subtitle",),
        ("[data-mode=subtitle]", "#pathInput"),
    ),
    FeatureExposure(
        "embedded-subtitle", "Input", "Embedded subtitle translation",
        "Scans media and translates an automatic or explicitly selected track.",
        ("web-gui", "terminal-menu", "direct-cli", "agent-api"),
        ("--video", "--track", "--subtitle-lang"),
        ("[data-mode=media]", "#trackSelect", "#subtitleLanguages"),
    ),
    FeatureExposure(
        "folder-batch", "Input", "Folder and batch translation",
        "Discovers and safely translates multiple inputs with resumable manifests.",
        ("web-gui", "direct-cli", "agent-api"),
        ("--folder", "--episode-workers", "--recursive", "--skip-existing", "--existing-subtitles", "--overwrite-policy", "--run-dir",
         "--resume-run"),
        ("[data-mode=folder]", "#folderPanel", "#episodeWorkers", "#folderExistingSubtitles"),
    ),
    FeatureExposure(
        "standard-ocr", "OCR", "Standard SubNyx PGS/SUP OCR",
        "Recognizes image subtitles locally before normal translation.",
        ("web-gui", "terminal-menu", "direct-cli"),
        (
            "--ocr", "--ocr-language", "--ocr-engine", "--ocr-components-dir",
            "--ocr-no-download", "--ocr-install-runtime", "--keep-ocr-intermediate",
        ),
        ("#ocrPanel", "#ocrLanguage", "#ocrEngine", "#ocrComponentsDir", "#ocrConsent",
         "#settingsOcrDownload", "#settingsOcrRuntime"),
    ),
    FeatureExposure(
        "languages", "Translation", "Source and target languages",
        "Uses explicit or automatic source resolution, strict input encoding detection, and one primary target.",
        ("web-gui", "terminal-menu", "direct-cli"),
        ("--from", "--input-encoding", "--to"),
        ("#sourceLanguage", "#inputEncoding", "#targetLanguage"),
    ),
    FeatureExposure(
        "multi-target", "Translation", "Additional target languages",
        "Creates a separate translated subtitle and provider pass for each target.",
        ("web-gui", "direct-cli"), ("--targets",), ("#additionalTargets",),
    ),
    FeatureExposure(
        "bilingual", "Translation", "Bilingual output",
        "Composes source and translation together without another provider call.",
        ("web-gui", "direct-cli"), ("--bilingual",), ("#bilingualOutput",),
    ),
    FeatureExposure(
        "provider-selection", "Providers", "Provider selection",
        "Selects Automatic, Free, AI/premium, or Local/offline translation.",
        ("web-gui", "terminal-menu", "direct-cli"), ("--provider",),
        ("#providerSelect",),
    ),
    FeatureExposure(
        "agent-assisted-provider", "Providers", "Agent-assisted provider",
        "Lets an active signed-in agent translate bounded cue batches with its own subscription or configured model access.",
        ("web-gui", "agent-api"),
        gui_controls=("#providerSelect", "#agentHandoff", "#agentJobId", "#copyAgentInstruction"),
        note="SubNyx never reads or stores the agent application's subscription sign-in; the agent pulls and submits each batch.",
    ),
    FeatureExposure(
        "provider-capabilities", "Providers", "Provider capabilities",
        "Shows supported authentication, models, languages, and source behavior.",
        ("web-gui", "direct-cli"), ("--provider-capabilities",),
        ("#providerCards",), note="The CLI emits JSON; the GUI renders a friendly table.",
    ),
    FeatureExposure(
        "provider-health", "Providers", "Provider health check",
        "Keeps configuration/endpoint readiness separate from an opt-in tiny real transaction that never claims semantic quality.",
        ("web-gui", "direct-cli", "agent-api"),
        ("--provider-health", "--provider-self-test"),
        ("#healthButton", "#transactionTestButton"),
    ),
    FeatureExposure(
        "model-selection", "Providers", "Model discovery and selection",
        "Discovers, searches, pages, or manually selects supported provider models.",
        ("web-gui", "terminal-menu", "direct-cli"), ("--list-models", "--model"),
        ("#modelInput", "#modelBrowser"),
    ),
    FeatureExposure(
        "openrouter-routing", "Providers", "OpenRouter routing",
        "Controls provider sorting, provider order, fallbacks, and reasoning effort.",
        ("web-gui", "direct-cli", "agent-api"),
        ("--openrouter-sort", "--openrouter-provider-order", "--openrouter-no-fallbacks", "--reasoning-effort"),
        ("#openrouterSort", "#openrouterProviderOrder", "#openrouterAllowFallbacks", "#reasoningEffort"),
    ),
    FeatureExposure(
        "performance", "Expert", "Performance controls",
        "Controls safe worker concurrency and minimum request spacing.",
        ("web-gui", "direct-cli"), ("--parallel", "--request-interval"),
        ("#parallelWorkers", "#requestInterval"),
    ),
    FeatureExposure(
        "context", "Advanced", "Context and terminology",
        "Adds context memory, text/file context, glossary, show name, cast sheet, series memory, and style guidance.",
        ("web-gui", "direct-cli", "agent-api"),
        ("--context-memory", "--context", "--context-file", "--glossary", "--show-name", "--cast", "--cast-scene-list", "--series-memory",
         "--translation-style", "--domain-pack", "--context-token-budget"),
        ("#contextMemory", "#contextText", "#contextFile", "#glossaryPath", "#showName", "#jobCastFile", "#seriesMemory",
         "#translationStyle", "#contextTokenBudget"),
    ),
    FeatureExposure(
        "quality-qa", "Advanced", "Quality profile and subtitle QA",
        "Selects the target profile, Arabic gender checks, inline emphasis in dialogue, quality mode, QA strictness, readability limits and line wrapping.",
        ("web-gui", "terminal-menu", "direct-cli"),
        (
            "--target-profile", "--arabic-gender-mode", "--rtl-inline-style-cleanup", "--rtl-ass-auto-direction", "--formality", "--nfo-context",
            "--confirmed-srt-speakers",
            "--qa-mode", "--quality",
            "--readability-profile", "--readability-config", "--reflow-target", "--full-review", "--best-review-model",
            "--style-profile", "--shorten-long-dialogue",
        ),
        (
            "#targetProfile", "#arabicGenderMode", "#rtlInlineStyleCleanup", "#rtlAssAutoDirection", "#formality", "#nfoContext",
            "#confirmedSrtSpeakers",
            "#qaMode", "#qualitySelect",
            "#readabilityProfile", "#readabilityCustom", "#reflowTarget", "#styleProfile", "#shortenLongDialogue",
        ),
        note="The terminal menu intentionally exposes only the quality preset.",
    ),
    FeatureExposure(
        "batching", "Advanced", "Scene/token-aware batching",
        "Chooses scene-aware or fixed batches, token budget, and pause sensitivity.",
        ("web-gui", "direct-cli"), ("--batch-mode", "--batch-tokens"),
        ("#batchMode", "#batchTokens", "#sceneGapPreset", "#sceneGapSeconds"),
    ),
    FeatureExposure(
        "request-budget", "Expert", "Whole-request estimate guard",
        "Checks instructions, context, cue payload, output allowance and safety margin before an AI call.",
        ("web-gui", "direct-cli"), ("--request-token-limit",), ("#requestTokenLimit",),
    ),
    FeatureExposure(
        "optional-batch-metadata", "Expert", "Rolling summaries and term proposals",
        "Opt-in bounded unverified summaries and approval-only terms returned with ordered AI batches.",
        ("web-gui", "direct-cli"), ("--rolling-summary", "--term-proposals"),
        ("#rollingSummary", "#termProposals"),
    ),
    FeatureExposure(
        "semantic-reviewer", "Expert", "Independent semantic reviewer and cue budget",
        "Routes optional review to an explicitly consented provider/model with a resume-safe cue-pass ceiling.",
        ("web-gui", "direct-cli"), ("--review-provider", "--review-model", "--review-max-cues", "--reviewer-consent"),
        ("#reviewProvider", "#reviewModel", "#reviewMaxCues", "#reviewerConsent"),
    ),
    FeatureExposure(
        "fallback-chain", "Advanced", "Cross-provider fallback chain",
        "Uses explicit fallback providers and records provenance.",
        ("web-gui", "direct-cli"), ("--fallback-provider",), ("#fallbackProviders",),
    ),
    FeatureExposure(
        "review-bulk-correction", "Review", "Preview-first bulk text correction",
        "Preview literal replacements in selected/filtered cues; apply and undo drafts before saving a separate copy.",
        ("web-gui", "agent-api", "direct-cli"), (), ("#bulkFind", "#bulkReplacement", "#bulkScope", "#bulkPreview", "#bulkApply", "#bulkUndo"),
        note="Machine CLI: agent review-edit. Menu stays focused on translation.",
    ),
    FeatureExposure(
        "fuzzy-memory-suggestions", "Review", "Similar approved memory phrases",
        "Read-only language-scoped suggestions with warnings, never automatic reuse.",
        ("web-gui", "agent-api", "direct-cli"), (), ("#fuzzySource", "#fuzzyTarget", "#fuzzyCue", "#fuzzySearch"),
        note="Machine CLI: agent memory-suggest; explicit copy and manual comparison.",
    ),
    FeatureExposure(
        "live-batch-draft", "Review", "Live validated-batch preview",
        "Local active-GUI preview of the latest 20 draft cues, cleared on finish/stop/failure; no provider token streaming.",
        ("web-gui",), (), ("#draftPreviewPanel",),
        note="Ephemeral, not stored in logs/history. Automation continues using durable status and final artifacts.",
    ),
    FeatureExposure(
        "translation-memory", "Advanced", "Translation memory",
        "Reuses approved context-safe SQLite entries.",
        ("web-gui", "direct-cli"), ("--translation-memory",), ("#translationMemory",),
    ),
    FeatureExposure(
        "glossary-analysis", "Advanced", "Automatic glossary analysis",
        "Produces local or optional AI terminology proposals for approval.",
        ("web-gui", "direct-cli"), ("--glossary-analysis",), ("#glossaryAnalysis",),
    ),
    FeatureExposure(
        "estimate", "Expert", "Token and cost estimation",
        "Estimates requests and tokens locally, optionally without provider work.",
        ("web-gui", "direct-cli", "agent-api"),
        ("--estimate-cost", "--estimate-only", "--price-input-per-million", "--price-output-per-million"),
        ("#usageEstimate", "#estimateOnly", "#priceInput", "#priceOutput"),
    ),
    FeatureExposure(
        "output-resume", "Advanced", "Output and checkpoints",
        "Choose how to handle existing files and resume compatible jobs.",
        ("web-gui", "direct-cli"),
        ("--overwrite", "--resume", "--checkpoint-dir"),
        ("#overwriteOutput", "#resumeJob", "#checkpointDir"),
    ),
    FeatureExposure(
        "opening-credit", "Output", "SubNyx credit line",
        "SubNyx appears for the first three seconds. You can add a contributor below it for this job.",
        ("web-gui", "direct-cli"), ("--translator-note-text",), ("#contributorOptIn", "#translatorNoteText"),
    ),
    FeatureExposure(
        "hide-credit", "Output", "Hide the opening credit",
        "Only a direct CLI translation can hide the SubNyx credit.",
        ("direct-cli",), ("--translator-note",),
    ),
    FeatureExposure(
        "reports", "Review", "Reports and review artifacts",
        "Writes cue CSV, HTML, and JSON reports.",
        ("web-gui", "direct-cli"), ("--review-csv", "--review-html", "--report-json"),
        ("#reviewCsv", "#reviewHtml", "#reportJson", "#artifactDirectory"),
        note="The direct CLI additionally accepts explicit individual report paths.",
    ),
    FeatureExposure(
        "editable-review", "Review", "Editable subtitle review",
        "Filters and edits cues, saves a separate reviewed copy, and approves memory or glossary entries.",
        ("web-gui", "direct-cli"),
        ("--review-ui", "--review-source", "--review-memory", "--review-port"),
        ("#reviewView", "#reviewSeverity", "#reviewRows"),
        note="The integrated GUI uses its existing random loopback port, so a separate review-port control is not applicable.",
    ),
    FeatureExposure(
        "review-presets", "Review", "Reusable correction presets",
        "Loads and saves portable ordered literal rules, previews their combined effect, and applies or undoes one safe draft transaction.",
        ("web-gui", "agent-api"), gui_controls=("#correctionMode", "#presetEditor", "#presetExport", "#presetImport"),
        note="Agent review-edit accepts a preset object in JSON/MCP. No automatic multi-file overwrite.",
    ),
    FeatureExposure(
        "review-language-aids", "Review", "Local spelling and word-form suggestions",
        "Optional dictionary checks with exclusions and approved glossary word-form suggestions. No AI calls or automatic edits.",
        ("web-gui",), gui_controls=("#spellRun", "#termRun", "#spellDictionary", "#aidGlossary"),
        note="Integrated subtitle-only Review. English US dictionary bundled with GUI extras; other languages require a matching local dictionary. Word-form matching is experimental and not universal morphology.",
    ),
    FeatureExposure(
        "memory-search-index", "Review", "Scalable translation-memory search",
        "Optional trigram index with transactional updates; legacy read-only databases keep full streaming search without the newest-5000 cutoff.",
        ("web-gui",), gui_controls=("#memoryOptimize",),
        note="Index construction is explicit and writes only a derived index. GUI and agent fuzzy retrieval both use an available index.",
    ),
    FeatureExposure(
        "playback-review", "Review", "Playback subtitle review",
        "Plays local media, discovers embedded and sidecar tracks, follows the active cue, preserves ASS rendering, and saves non-destructive reviewed copies.",
        ("web-gui", "agent-api"),
        gui_controls=(
            "#playbackReviewPanel", "#playbackVideo", "#playbackTrackTabs",
            "#playbackCueViewport", "#playbackOcrPanel", "#playbackIssue", "#playbackCueReading",
        ),
        note="Media is streamed only through the authenticated loopback session; incompatible files use a cancellable local proxy. Agent/direct-CLI inspect returns machine-readable playback route and track discovery, while editing remains the human Web GUI workflow.",
    ),
    FeatureExposure(
        "durable-jobs", "Jobs", "Durable jobs and recovery",
        "Preserves job history and supports pause, continue, stop, retry and selected-failure retry. In Jobs you can save a verified copy after a single-file save failure without another translation request.",
        ("web-gui", "agent-api", "direct-cli"), ("--list-recovery", "--save-recovered", "--operation", "--output"),
        gui_controls=("#jobsView", "#pauseJob", "#continueJob", "#stopJob"),
    ),
    FeatureExposure(
        "agent-integration", "Agent integration", "Machine CLI and MCP stdio",
        "Lets local AI agents inspect, estimate, start, monitor, recover, and retrieve subtitle jobs through versioned JSON or MCP tools.",
        ("web-gui", "agent-api"),
        gui_controls=("#agentIntegrationSetup",),
        note="The GUI documents availability; agents use the machine CLI or local stdio MCP server, never the browser API.",
    ),
    FeatureExposure(
        "benchmarks", "Projects", "Observed provider benchmarks",
        "Summarizes local completed-job requests, tokens, elapsed time, and observed cost.",
        ("web-gui",), gui_controls=("#benchmarkMatrix",),
    ),
    FeatureExposure(
        "project-workspaces", "Projects", "Movie and series projects",
        "Keeps local context, approved terminology, defaults, and episode history in a portable project directory.",
        ("web-gui", "agent-api"),
        gui_controls=("#projectsView", "#projectDashboard", "#activeProjectPath"),
        note="Machine jobs accept project_path; the terminal menu remains intentionally unchanged.",
    ),
    FeatureExposure(
        "project-terminology", "Projects", "Project terminology manager",
        "Searches, edits, approves, rejects, merges, imports, and exports glossary and translation-memory entries.",
        ("web-gui", "agent-api"),
        gui_controls=("#terminologyRows", "#terminologyEditor"),
        note="Machine CLI and MCP access is read-only; an agent cannot approve terminology for the user.",
    ),
    FeatureExposure(
        "series-memory", "Projects", "Series memory",
        "Shows, imports and exports one show's shared cast list and approved terms per language pair; "
        "copies older unassigned terms into a pair without replacing approved ones.",
        ("web-gui", "direct-cli"),
        gui_controls=("#seriesMemoryPanel", "#seriesShowName", "#seriesImportCast", "#seriesExportCast"),
        note="CLI: subnyx series. Local files only.",
    ),
    FeatureExposure(
        "season-terms", "Projects", "Season term pass",
        "Finds names and terms that recur across a season's episodes so they can be translated and approved once.",
        ("web-gui", "direct-cli"),
        gui_controls=("#seasonTermsPanel", "#seasonTermsInputs", "#seasonTermsSave"),
        note="CLI: subnyx season-terms. Local, no AI request.",
    ),
    FeatureExposure(
        "cast-draft", "Projects", "Cast list draft",
        "Drafts a cast list from a subtitle: names locally, genders only with evidence from an optional capped AI request.",
        ("web-gui", "direct-cli"),
        gui_controls=("#castDraftPanel", "#castDraftLocalOnly", "#castDraftMaxUsd"),
        note="CLI: subnyx cast-draft. The AI request needs explicit confirmation.",
    ),
    FeatureExposure(
        "project-consistency", "Projects", "Cross-episode consistency audit",
        "Locally finds approved-term violations and obvious source leftovers across matching episode subtitles.",
        ("web-gui", "agent-api"),
        gui_controls=("#consistencyFindings", "#runConsistencyAudit"),
        note="Direct agent access reads existing findings; audits and resolutions remain user-driven in the GUI.",
    ),
    FeatureExposure(
        "project-comparisons", "Projects", "Bounded provider comparison",
        "Compares the same 3–20 cues across explicitly confirmed routes and preserves historical observations.",
        ("web-gui", "agent-api"),
        gui_controls=("#comparisonHistory", "#planComparison"),
        note="Agent access reads observations but cannot multiply provider calls by starting a comparison.",
    ),
    FeatureExposure(
        "persistent-settings", "Settings", "Persistent new-job defaults",
        "Saves non-secret language, provider/model, quality, output, report, performance, batching, and OCR defaults.",
        ("web-gui", "terminal-menu"), gui_controls=("#settingsView", "#settingsForm"),
        note="The terminal menu intentionally manages only its small provider, quality, and OCR defaults.",
    ),
    FeatureExposure(
        "data-lifecycle", "Settings", "Storage, migration, and history lifecycle",
        "Inventories local SubNyx data, exports secret-free settings, imports compatible settings with backups, archives job history, and cleans only explicitly disposable data.",
        ("web-gui", "automatic"),
        gui_controls=("#dataInventory", "#exportSettings", "#importSettings", "#jobsView"),
        note="Projects, subtitle outputs, glossaries, and translation memories are protected from generic cleanup.",
    ),
    FeatureExposure(
        "structure-safety", "Automatic reliability", "Structure preservation",
        "Preserves cue identity, timing, ASS/SSA shell, tags, positioning, and WebVTT structure.",
        ("automatic",),
    ),
    FeatureExposure(
        "adaptive-recovery", "Automatic reliability", "Adaptive recovery",
        "Repairs malformed responses, retries missing cue IDs, splits failed batches, and reduces concurrency after rate limits.",
        ("automatic",),
    ),
    FeatureExposure(
        "safe-output", "Automatic reliability", "Safe output and privacy",
        "Writes UTF-8 BOM output, validates structure, and redacts secrets from artifacts and diagnostics.",
        ("automatic",),
    ),
    FeatureExposure(
        "same-format-policy", "Internal policy", "Same-format preservation policy",
        "Keeps supported subtitle formats unchanged; lossy conversion is not a user option.",
        ("internal",),
    ),
)


# Behavioral default_config keys.  Provider-specific values are covered by the
# Provider Center prefix.  A test flattens default_config() and rejects any new
# key that is not classified here or under an explicit prefix.
CONFIG_EXPOSURE: dict[str, str] = {
    "schema_version": "data-lifecycle",
    "projects.recent": "project-workspaces",
    "general.default_provider": "persistent-settings",
    "general.default_quality": "persistent-settings",
    "general.default_source_language": "persistent-settings",
    "general.default_target_language": "persistent-settings",
    "general.input_encoding": "gui-job",
    "general.default_review_csv": "persistent-settings",
    "general.default_review_html": "persistent-settings",
    "general.default_report_json": "persistent-settings",
    "general.default_artifact_directory": "persistent-settings",
    "general.overwrite_existing": "persistent-settings",
    "general.add_translator_note": "legacy-compatibility",
    "general.character_name_style": "gui-job",
    "general.translator_note_text": "legacy-compatibility",
    "general.parallel": "persistent-settings",
    "general.episode_workers": "gui-job",
    "general.request_interval": "persistent-settings",
    "general.context_memory": "gui-job",
    "general.target_profile": "gui-job",
    "general.arabic_gender_mode": "gui-job",
    "general.rtl_inline_style_cleanup": "persistent-settings-and-gui-job",
    "general.rtl_ass_auto_direction": "persistent-settings-and-gui-job",
    "general.formality": "gui-job",
    "general.nfo_context": "gui-job",
    "general.confirmed_srt_speakers": "gui-job",
    "general.context": "gui-job",
    "general.context_file": "gui-job",
    "general.glossary": "gui-job",
    "general.show_name": "gui-job",
    "general.cast_file": "gui-job",
    "general.cast": "gui-job",
    "general.series_memory": "gui-job",
    "general.cast_scene_list": "gui-job",
    "general.translation_style": "gui-job",
    "general.domain_pack": "legacy-compatibility",
    "general.context_token_budget": "gui-job",
    "general.price_input_per_million": "gui-job",
    "general.price_output_per_million": "gui-job",
    "general.preserve_format": "internal-required",
    "general.qa_mode": "gui-job",
    "general.readability_profile": "gui-job",
    "general.reflow_target": "gui-job",
    "general.style_profile": "gui-job",
    "general.shorten_long_dialogue": "gui-job",
    "general.full_review": "gui-job",
    "general.best_review_model": "gui-job",
    "general.scene_aware_batching": "gui-job",
    "general.batch_token_budget": "gui-job",
    "general.scene_hard_gap_seconds": "persistent-settings-and-gui-job",
    "general.fallback_providers": "gui-job",
    "general.translation_memory": "gui-job",
    "general.glossary_analysis": "gui-job",
    "general.bilingual_output": "gui-job",
    "ocr.enabled": "gui-job-and-menu",
    "ocr.engine": "gui-job-and-menu",
    "ocr.language": "gui-job-and-menu",
    "ocr.components_dir": "gui-job-and-cli",
    "ocr.allow_download": "gui-job-and-menu",
    "ocr.install_confirmed": "gui-job-and-menu",
    "ocr.keep_intermediate": "gui-job-and-menu",
    "ocr.confidence_threshold": "internal-ocr-quality",
    "ocr.cue_timeout_seconds": "internal-ocr-safety",
    "ocr.max_workers": "internal-ocr-safety",
}

CONFIG_EXPOSURE_PREFIXES: dict[str, str] = {
    "providers.": "provider-center",
    "general.readability_config.": "gui-job",
}


def public_feature_exposures() -> list[dict[str, Any]]:
    return [feature.public() for feature in FEATURE_EXPOSURES]


def all_registered_cli_flags() -> tuple[str, ...]:
    return tuple(flag for feature in FEATURE_EXPOSURES for flag in feature.cli_flags)
