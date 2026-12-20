# Nyx feature reference

[Back to the README](../README.md)

The 0.20.3 Help registry groups 105 command-line flags into 56 entries covering controls and automatic policies. Some features share a flag. Built-in policies apply without a switch.

[Browse all features by task](../README.md#features)

**Find the right context option**

- [Show and story context](../README.md#give-the-translator-the-story-behind-the-dialogue) · `--show-name` · `--context` · `--context-file`
- [Story details from a `.nfo` file](../README.md#read-a-synopsis-from-a-local-media-file) · `--nfo-context`
- [Smart context](../README.md#how-smart-context-works) · `--context-memory` · `--context-token-budget`
- [Running story summary](../README.md#carry-the-story-across-batches) · `--rolling-summary`
- [Cast lists and aliases](../README.md#cast-lists-and-speaker-labels) · `--cast` · `--cast-scene-list` · `--confirmed-srt-speakers`
- [Series memory](../README.md#share-terminology-across-episodes) · `--series-memory`
- [Preferred translations](../README.md#glossary-series-memory-and-translation-memory) · `--glossary` · `--term-proposals`

`--domain-pack` is accepted for older jobs only. Use notes and approved terms for new translations.

## Setup

### Application version

In practice · [System check](../README.md#trace-a-failed-job)

Prints the installed Nyx version for support, scripts, and release verification.

Web GUI · CLI · `--version`

### Install optional tools

In practice · [Media tools](../README.md#settings-tools-and-support)

Shows whether FFmpeg, MKVToolNix and the picture-subtitle reader are installed, installs them after you confirm, and pre-downloads picture-subtitle language models.

Web GUI

### Requirements check

In practice · [System check](../README.md#trace-a-failed-job)

Checks Python and required or optional subtitle tools.

Web GUI · Terminal menu · CLI · `--check`

### Privacy-safe diagnostics and support

In practice · [Support bundle](../README.md#trace-a-failed-job)

Records bounded metadata, assigns support IDs, opens local logs, and exports a sanitized support ZIP without subtitle content or keys.

Web GUI · Terminal menu · CLI · `--diagnostics` · `--export-support-bundle` · `--log-dir` · `--log-level`

### System dependency installation

In practice · [Windows setup](../README.md#install)

Installs FFmpeg and optionally MKVToolNix for headless or repair workflows.

Terminal menu · CLI · `--install-deps` · `--install-optional-deps` · `--yes`

## Output

### Approved character name punctuation

In practice · [Character names](../README.md#names-text-direction-and-credits)

Wrap approved names at export or ask the translation model to recognize names without a cast list.

Web GUI · CLI · `--character-name-style`

## Input

### External subtitle translation

In practice · [Text subtitles](../README.md#start-with-a-file-or-a-season)

Translates SRT, ASS, SSA, VTT/WebVTT, or PGS/SUP input.

Web GUI · Terminal menu · CLI · Agent API · `--subtitle`

### Embedded subtitle translation

In practice · [Embedded subtitles](../README.md#choose-a-track-and-read-picture-subtitles)

Scans media and translates an automatic or explicitly selected track.

Web GUI · Terminal menu · CLI · Agent API · `--video` · `--track` · `--subtitle-lang`

### Folder and batch translation

In practice · [Season folders](../README.md#folder-filters-and-multilingual-output)

Discovers and safely translates multiple inputs with resumable manifests.

Web GUI · CLI · Agent API · `--folder` · `--episode-workers` · `--recursive` · `--skip-existing` · `--existing-subtitles` · `--overwrite-policy` · `--run-dir` · `--resume-run`

## OCR

### Standard Nyx PGS/SUP OCR

In practice · [Read picture subtitles with OCR](../README.md#choose-a-track-and-read-picture-subtitles)

Recognizes image subtitles locally before normal translation.

Web GUI · Terminal menu · CLI · `--ocr` · `--ocr-language` · `--ocr-engine` · `--ocr-components-dir` · `--ocr-no-download` · `--ocr-install-runtime` · `--keep-ocr-intermediate`

## Translation

### Source and target languages

In practice · [Source language](../README.md#start-with-a-file-or-a-season)

Uses explicit or automatic source resolution, strict input encoding detection, and one primary target.

Web GUI · Terminal menu · CLI · `--from` · `--input-encoding` · `--to`

### Additional target languages

In practice · [Multiple target languages](../README.md#folder-filters-and-multilingual-output)

Creates a separate translated subtitle and provider pass for each target.

Web GUI · CLI · `--targets`

### Bilingual output

In practice · [Bilingual subtitles](../README.md#folder-filters-and-multilingual-output)

Composes source and translation together without another provider call.

Web GUI · CLI · `--bilingual`

## Providers

### Provider selection

In practice · [AI models and custom endpoints](../README.md#choose-a-translation-service)

Selects Automatic, Free, AI/premium, or Local/offline translation.

Web GUI · Terminal menu · CLI · `--provider`

### Agent-assisted provider

In practice · [Translate through an agent session](../README.md#use-nyx-with-an-ai-agent)

Lets an active signed-in agent translate bounded cue batches with its own subscription or configured model access.

Web GUI · Agent API

### Provider capabilities

In practice · [Provider readiness](../README.md#check-a-provider-before-translating)

Shows supported authentication, models, languages, and source behavior.

Web GUI · CLI · `--provider-capabilities`

### Provider health check

In practice · [Three-cue provider test](../README.md#check-a-provider-before-translating)

Keeps configuration/endpoint readiness separate from an opt-in tiny real transaction that never claims semantic quality.

Web GUI · CLI · Agent API · `--provider-health` · `--provider-self-test`

### Model discovery and selection

In practice · [Model discovery](../README.md#check-a-provider-before-translating)

Discovers, searches, pages, or manually selects supported provider models.

Web GUI · Terminal menu · CLI · `--list-models` · `--model`

### OpenRouter routing

In practice · [OpenRouter host selection](../README.md#check-a-provider-before-translating)

Controls provider sorting, provider order, fallbacks, and reasoning effort.

Web GUI · CLI · Agent API · `--openrouter-sort` · `--openrouter-provider-order` · `--openrouter-no-fallbacks` · `--reasoning-effort`

## Expert

### Performance controls

In practice · [Concurrent batches and pacing](../README.md#batch-size-scene-boundaries-and-speed)

Controls safe worker concurrency and minimum request spacing.

Web GUI · CLI · `--parallel` · `--request-interval`

### Whole-request estimate guard

In practice · [Whole-request token limit](../README.md#limit-the-complete-request)

Checks instructions, context, cue payload, output allowance and safety margin before an AI call.

Web GUI · CLI · `--request-token-limit`

### Rolling summaries and term proposals

In practice · [Running story summary](../README.md#carry-the-story-across-batches)

Opt-in bounded unverified summaries and approval-only terms returned with ordered AI batches.

Web GUI · CLI · `--rolling-summary` · `--term-proposals`

### Independent semantic reviewer and cue budget

In practice · [Selective revisions](../README.md#choose-a-reviewer-or-check-an-existing-draft)

Routes optional review to an explicitly consented provider/model with a resume-safe cue-pass ceiling.

Web GUI · CLI · `--review-provider` · `--review-model` · `--review-max-cues` · `--reviewer-consent`

### Token and cost estimation

In practice · [Local cost estimate](../README.md#estimate-costs-and-see-what-leaves-your-computer)

Estimates requests and tokens locally, optionally without provider work.

Web GUI · CLI · Agent API · `--estimate-cost` · `--estimate-only` · `--price-input-per-million` · `--price-output-per-million`

## Advanced

### Context and terminology

In practice · [Smart context](../README.md#how-smart-context-works)

Adds context memory, text/file context, glossary, show name, cast sheet, series memory, and style guidance.

Web GUI · CLI · Agent API · `--context-memory` · `--context` · `--context-file` · `--glossary` · `--show-name` · `--cast` · `--cast-scene-list` · `--series-memory` · `--translation-style` · `--domain-pack` · `--context-token-budget`

### Quality profile and subtitle QA

In practice · [Four quality presets](../README.md#fast-balanced-refined-and-best-quality)

Selects the target profile, Arabic gender checks, inline emphasis in dialogue, quality mode, QA strictness, readability limits and line wrapping.

Web GUI · Terminal menu · CLI · `--target-profile` · `--arabic-gender-mode` · `--rtl-inline-style-cleanup` · `--rtl-ass-auto-direction` · `--formality` · `--nfo-context` · `--confirmed-srt-speakers` · `--qa-mode` · `--quality` · `--readability-profile` · `--readability-config` · `--reflow-target` · `--full-review` · `--best-review-model` · `--style-profile` · `--shorten-long-dialogue`

### Scene/token-aware batching

In practice · [Scene-aware batching](../README.md#batch-size-scene-boundaries-and-speed)

Chooses scene-aware or fixed batches, token budget, and pause sensitivity.

Web GUI · CLI · `--batch-mode` · `--batch-tokens`

### Cross-provider fallback chain

In practice · [Backup translators](../README.md#compare-translators-and-choose-backups)

Uses explicit fallback providers and records provenance.

Web GUI · CLI · `--fallback-provider`

### Translation memory

In practice · [Translation memory](../README.md#reuse-a-line-or-compare-similar-wording)

Reuses approved context-safe SQLite entries.

Web GUI · CLI · `--translation-memory`

### Automatic glossary analysis

In practice · [Local glossary suggestions](../README.md#glossary-series-memory-and-translation-memory)

Produces local or optional AI terminology proposals for approval.

Web GUI · CLI · `--glossary-analysis`

### Output, checkpoint, and translator note

In practice · [Resume a translation](../README.md#when-a-job-goes-wrong)

Controls collision behavior, compatible resume, checkpoint location, and optional note.

Web GUI · CLI · `--overwrite` · `--resume` · `--checkpoint-dir` · `--translator-note` · `--translator-note-text`

## Review

### Preview-first bulk text correction

In practice · [Bulk corrections](../README.md#fix-repeated-wording-and-check-spelling)

Preview literal replacements in selected/filtered cues; apply and undo drafts before saving a separate copy.

Web GUI · Agent API · CLI

### Similar approved memory phrases

In practice · [Similar phrases](../README.md#reuse-a-line-or-compare-similar-wording)

Read-only language-scoped suggestions with warnings, never automatic reuse.

Web GUI · Agent API · CLI

### Live validated-batch preview

In practice · [Draft preview](../README.md#job-history-reports-and-benchmarks)

Local active-GUI preview of the latest 20 draft cues, cleared on finish/stop/failure; no provider token streaming.

Web GUI

### Reports and review artifacts

In practice · [Line-by-line CSV](../README.md#job-history-reports-and-benchmarks)

Writes cue CSV, HTML, and JSON reports.

Web GUI · CLI · `--review-csv` · `--review-html` · `--report-json`

### Editable subtitle review

In practice · [Text only](../README.md#review-two-files-without-video)

Filters and edits cues, saves a separate reviewed copy, and approves memory or glossary entries.

Web GUI · CLI · `--review-ui` · `--review-source` · `--review-memory` · `--review-port`

### Reusable correction presets

In practice · [Reusable corrections](../README.md#fix-repeated-wording-and-check-spelling)

Loads and saves portable ordered literal rules, previews their combined effect, and applies or undoes one safe draft transaction.

Web GUI · Agent API

### Local spelling and word-form suggestions

In practice · [Local spelling](../README.md#fix-repeated-wording-and-check-spelling)

Optional dictionary checks with exclusions and approved glossary word-form suggestions. No AI calls or automatic edits.

Web GUI

### Scalable translation-memory search

In practice · [Memory search index](../README.md#reuse-a-line-or-compare-similar-wording)

Optional trigram index with transactional updates; legacy read-only databases keep full streaming search without the newest-5000 cutoff.

Web GUI

### Playback subtitle review

In practice · [Live Review](../README.md#live-review)

Plays local media, discovers embedded and sidecar tracks, follows the active cue, preserves ASS rendering, and saves non-destructive reviewed copies.

Web GUI · Agent API

## Jobs

### Durable jobs and recovery

In practice · [Resume a folder](../README.md#resume-a-season-or-retry-selected-files)

Preserves job history and supports pause, continue, stop, retry and selected-failure retry. In Jobs you can save a verified copy after a single-file save failure without another translation request.

Web GUI · Agent API · CLI · `--list-recovery` · `--save-recovered` · `--operation` · `--output`

## Agent integration

### Machine CLI and MCP stdio

In practice · [JSON and MCP automation](../README.md#reconnect-to-an-automated-job)

Lets local AI agents inspect, estimate, start, monitor, recover, and retrieve subtitle jobs through versioned JSON or MCP tools.

Web GUI · Agent API

## Projects

### Observed provider benchmarks

In practice · [Benchmark saved corrections](../README.md#job-history-reports-and-benchmarks)

Summarizes local completed-job requests, tokens, elapsed time, and observed cost.

Web GUI

### Movie and series projects

In practice · [Movie and series projects](../README.md#keep-a-series-consistent)

Keeps local context, approved terminology, defaults, and episode history in a portable project directory.

Web GUI · Agent API

### Project terminology manager

In practice · [Project terminology manager](../README.md#choose-where-a-term-applies)

Searches, edits, approves, rejects, merges, imports, and exports glossary and translation-memory entries.

Web GUI · Agent API

### Series memory

In practice · [Series memory](../README.md#share-terminology-across-episodes)

Shows, imports and exports one show's shared cast list and approved terms per language pair; copies older unassigned terms into a pair without replacing approved ones.

Web GUI · CLI

### Season term pass

In practice · [Recurring season terms](../README.md#check-a-season-for-inconsistencies)

Finds names and terms that recur across a season's episodes so they can be translated and approved once.

Web GUI · CLI

### Cast list draft

In practice · [Local cast draft](../README.md#build-a-cast-list-from-subtitles)

Drafts a cast list from a subtitle: names locally, genders only with evidence from an optional capped AI request.

Web GUI · CLI

### Cross-episode consistency audit

In practice · [Cross-episode consistency checks](../README.md#check-a-season-for-inconsistencies)

Locally finds approved-term violations and obvious source leftovers across matching episode subtitles.

Web GUI · Agent API

### Bounded provider comparison

In practice · [Compare translators on your dialogue](../README.md#compare-translators-and-choose-backups)

Compares the same 3–20 cues across explicitly confirmed routes and preserves historical observations.

Web GUI · Agent API

## Settings

### Persistent new-job defaults

In practice · [Job defaults](../README.md#settings-tools-and-support)

Saves non-secret language, provider/model, quality, output, report, performance, batching, and OCR defaults.

Web GUI · Terminal menu

### Storage, migration, and history lifecycle

In practice · [Storage cleanup](../README.md#settings-tools-and-support)

Inventories local Nyx data, exports secret-free settings, imports compatible settings with backups, archives job history, and cleans only explicitly disposable data.

Web GUI · Automatic

## Automatic reliability

### Structure preservation

In practice · [Protected formatting](../README.md#how-nyx-protects-subtitle-formatting)

Preserves cue identity, timing, ASS/SSA shell, tags, positioning, and WebVTT structure.

Automatic

### Adaptive recovery

In practice · [Recover missing translations](../README.md#when-a-reply-skips-a-line)

Repairs malformed responses, retries missing cue IDs, splits failed batches, and reduces concurrency after rate limits.

Automatic

### Safe output and privacy

In practice · [Overwrite protection](../README.md#protect-existing-subtitles)

Writes UTF-8 BOM output, validates structure, and redacts secrets from artifacts and diagnostics.

Automatic

## Internal policy

### Same-format preservation policy

In practice · [Text subtitles](../README.md#start-with-a-file-or-a-season)

Keeps supported subtitle formats unchanged; lossy conversion is not a user option.

Built in
