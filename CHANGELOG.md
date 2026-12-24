# Changelog

## 0.22.0

- Show one fixed SubNyx opening credit and optionally add a contributor underneath. Previous custom and off settings no longer apply to new jobs. On the translation CLI, `--translator-note-text` now adds a contributor and `--translator-note off` hides the visible cue for one run.
- Count accepted cues across languages and show quality checks and saving separately. Folder jobs show saved and skipped files. The progress bar reaches 100% only after all targets are saved with no unresolved cues.
- Fix a race that could prevent logging when two writers opened a new log at the same time. This prevents new failures. Existing empty rotation records are left untouched and can still prevent logging.
- Identify missing ffprobe as a local readiness problem with agent exit code 3.

- Review proposed names alongside matching subtitle lines. Edit the spelling before approval, choose between competing glossary files and reopen review if another editor changed the file.
- Roll back failed Jobs saves so a later action cannot apply a rejected submission, pause or archive change.
- Limit diagnostic log growth during storage contention and keep pending omission counts if the warning itself cannot be written.
- Keep the original and reviewed copy separate in Live Review, including when you add the original again. Distinguish tracks with duplicate names.
- Keep saved backup providers separate from one-run CLI options. Preview the destination and language pairs before importing project memory.
- Reconnect to an existing job after an interrupted status check. Warn before allowing another submission when the first response was lost.
- Recognize language tags in multi-track video and manual subtitle filenames more accurately. Keep videos whose titles end in a language code in folder scans.
- Search Jobs using literal text across writing systems. Distinguish cues considered for optional review from provider requests.

- Save a valid translation with a warning if optional review hits quota or loses its reply. With progress enabled, keep a record of each attempted review so uncertain requests are not automatically repeated.
- Reuse compatible primary translations when changing output preferences. Preserve prior progress on failed writes and distinguish a deliberate new run from a retry.
- Recognize complete bilingual subtitle pairs during folder scans. Reject unsupported folder estimates, mixed folder and single inputs, and folder `--checkpoint-dir` before translation starts.
- Folder jobs preserve existing files and save colliding outputs under distinct names, even during retries and simultaneous translations. Single-file overwrite is unchanged.
- Preserve standalone Arabic letters at line breaks and protect approved translations from automatic rewrites. Keep checks for confirmed split words.
- Folder scans retain explicit selections and refresh when the target changes. CLI review-all rejects range bounds without --scope range.
- Leaving a project now clears its inherited context and file paths while keeping manual edits and applied defaults.
- Opening a job in Review keeps the existing edits and file paths intact until the new pair opens successfully.
- Keep ordinary refusals and error labels as dialogue while checking for provider failures and assistant commentary.
- Preserve repeated words on separate protected subtitle lines.
- Translate clear bracketed and hash-wrapped speech while preserving genuine formatting and identifiers.
- Prevent whitespace-only lines from hiding WebVTT dialogue or joining adjacent cues.
- Keep ordinary speech intact in agent batches while protecting sensitive data.

## 0.21.0 — SubNyx

- Nyx AI Translator is now **SubNyx — AI Subtitle Translator**. Download `SubNyx-0.21.0-Public-Source.zip` for the full source and Windows launchers. The Python package remains `nyx-ai-translator`.
- Use `subnyx`, `subnyx-gui` and `subnyx-mcp`. Existing commands and scripts still work. Windows setup checks for command conflicts and migrates its own Start menu and desktop shortcuts.
- New default opening credits read `Translated by SubNyx`. Earlier versions may miss new SRT credits. Follow the [upgrade and rollback guide](docs/MIGRATION_V0.21.0.md) before resubmitting a folder.
- Keep your existing profiles, keys, projects, automation and job history. The rename introduces no new translation provider or model.

## 0.20.4

- Size newly generated opening credits at 70% of the `Default` style font size in ASS/SSA without changing shared styles. WebVTT uses 70% where the player supports cue styling. SRT credits are unchanged.

- Make GUI job tests wait for worker startup and completion on slower Windows runners.

## 0.20.3 — Local candidate

- Use a distinct package version so pip can upgrade both 0.20.1 and the earlier 0.20.2 candidate. See the [upgrade guide](README.md#upgrade-an-existing-python-installation) for backup, same-version repair and rollback.

- Ask before replacing an unsaved cast draft. Cancel keeps the draft and its preview. Reopening the cast list also preserves unsaved changes. Save or copy drafts before a page reload or restart.

- Show when Retry, Retry selected failures and Run again are temporarily unavailable for a job. Wait for the button to become available before submitting a different selection.

- Show saved cast names and aliases when opening or switching projects. Prevent delayed reads from replacing a new draft or an edit.

## 0.20.2 — Earlier local candidate

- Use 0.20.2 for the local candidate so pip can upgrade 0.20.1 installations. The installation guide also covers repairing a same-version build.

- Exit the interactive menu cleanly when input ends. The MCP launcher explains how to install missing agent support, and the reference lists all 23 tools.

- Explain when Nyx cannot confirm a recovery copy after a save error. Check for a verified copy before retrying translation.

- Require an explicit folder for batch discovery and project creation or relocation. The local API now rejects invalid history pages and accepts editable text transcripts for image subtitle tracks.

- Retrying selected batch failures now stops when that selection has no eligible files left. Use **Retry selected failures** to choose other files.

- Keep the requested translation style when translating a cue again to repair mixed writing systems.

- Wait for saved settings and translator options before enabling translation. If startup fails, retry from the workspace. Refreshing providers keeps your current choices.

- Nyx rejects settings imports with invalid provider switches or malformed OCR values before applying changes. A damaged saved setting now produces a warning while ordinary text subtitles remain usable.

- On Windows, saving a locked review draft now records the save even when its receipt path crosses the legacy 260-character limit. Reopening the subtitle leaves that draft available for explicit recovery.

- Arabic address review now leaves an ambiguous listener count alone. A clear conflict in the same cue can still trigger a review.

- Added Persian, Indonesian, French, Vietnamese, Brazilian Portuguese, Danish, Spanish and Italian to the local web interface. Interface language is independent of the translation target.

- New translations remove separable inline bold, italics, underline and strikethrough from dialogue by default. Keep uses the existing styling workflow. Automatic checks writing systems and word boundaries locally. Saved choices still apply.

- Retired the Arabic `fantasy-rpg` substitutions and related warnings. Older jobs and scripts can still supply the setting. Nyx ignores it and warns once per job. Approved glossary and memory entries stay intact.
- Rechecking an unchanged subtitle can show fewer QA warnings. Nyx handles isolated words shared by two languages more carefully and still checks for copied passages.
- Model prompts no longer suggest scene-specific wording. Connected agents receive the same nearby cast facts as other prompt models when you enable the scene list.
- Nyx stops affected older jobs before reusing translations made under the previous policy. It preserves the saved work. Starting fresh can cost money.
- If Nyx loses the connection while waiting for a translation response or reading a successful reply, it stops automatic resends. Check provider usage before retrying manually.
- Project terminology previews leave project files untouched. TMX rows without a Nyx approval status arrive as proposals.
- Updated OCR reconstruction can cause local recognition to run again for previously cached image subtitles.
- English-to-Arabic review keeps uncertain speaker-name matches as local notes. This avoids billed corrections that could turn ordinary words into names.
- Arabic address checks distinguish accusative tanwin from a dual ending.
- Subtitle review ignores saved CSV warnings when the recorded text no longer matches the cue. The subtitle supplies the current timing.
- Multilingual QA on a finished subtitle excludes a recognized Nyx opening credit when matching dialogue to source cues. Translation requests are unchanged.

## 0.20.1 — 2026-12-17

### Phase 40

- Jobs ignores repeat translation clicks from the same tab while a retry is being submitted and briefly after it succeeds. If a connection is lost, check Jobs and provider usage before trying again.

- Jobs updates visible progress automatically, keeps details open, distinguishes unreported usage from zero and can save a verified copy after a single-file save failure.
- Arabic job messages cover retries, validation and save failures. Help stays accessible on narrow screens.
- A damaged job database now produces startup guidance. Nyx leaves the database in place.

- A single `--video` can now start a billable translation without `--track` when the choice is clear. Preview with `--estimate-only`. Ambiguous choices require an explicit number or `--track auto`.
- A fresh GUI profile creates its job database folder even when logs are redirected with `NYX_LOG_DIR`.

- Review reports flag possible missing spaces across matching inline emphasis. This advisory does not edit dialogue or request another translation.

- List completed translations and save a verified subtitle copy from the CLI without another provider request. The original source and track still need a manual check.
- Failed saves preserve available usage, including on synchronous agent requests.

- Windows can now save subtitles on SMB shares that reject the extended file ID query with error 87, provided the share reports a consistent file identity.
- Windows cleans up the temporary file after a verified hard link even when a network share reports only one link.

## 0.20.0 — 2026-12-17

- New jobs use the selected preset for settings you leave blank. Fast uses larger batches and lighter checks. Refined and Best use smaller batches and stricter checks, which can cost more. Balanced stays the same.
- **Before resuming an older Fast, Refined or Best job, check the warning.** If settings differ, continuing can charge you again for completed work. Nyx keeps the old checkpoint so you can restore the original settings and reuse those batches for free.
- Estimates skip completed cues and show how context and batch size affect the work left to do.
- Nyx warns when another edit is using your project and checks backups before restoring them.
- Glossaries and translation memory keep language pairs, approvals and context when you move them between projects.
- Text Review and Live Review show reading speed, line length and line count. The Arabic interface now covers estimates, provider settings, job updates and review.
- Image subtitle review shows which cues need attention before translation. Subtitle layout keeps right-to-left direction on each ASS or SSA line.

### Phase 39 — Project integrity and interface consistency

- Arabic now covers estimate totals, provider settings, job messages, folder states, track recommendations, terminology, audit and review. Expand track scoring details to inspect the original evidence.
- Review opens completed subtitle jobs in Text only. Both editors show local reading speed, longest line and line count against the chosen limits. Use Style and readability to locate warnings.
- With omitted controls or untouched GUI presets, applicable non-project requests used to start at 900 tokens, Smart context and Normal QA. Fast now uses 1500, None and Relaxed without rolling summaries. Refined and Best now use 600, Smart and Pro. Smaller batches and stricter checks can increase request counts. Explicit choices override stored project controls, which override presets.
- **Resume cost warning.** Resubmitting a pre-upgrade Fast, Refined or Best job without its old controls can make its checkpoint incompatible. Nyx shows a notice and keeps the old checkpoint. Proceeding on a paid route charges again for repeated work. To reuse completed batches free, resume with the original effective controls and other settings. Unfinished work can still incur charges.
- Protect project and glossary updates against overlapping edits within one user profile. If a project is busy, reload and retry after the other edit finishes.
- Validate project, cast and glossary backups before repair. Interrupted recovery preserves the backup. Previewing cast changes leaves the files untouched.
- Keep the latest project defaults when selecting a comparison winner. Clear the model override when switching to a different provider.
- Save ASS line direction and provider-specific models in Settings. Applying a project restores its model and bilingual output. The menu offers the saved target and keeps the current quality on Enter.
- Use quality presets for omitted controls on new GUI and agent jobs. Preserve explicit values, stored project controls and retries. Check the estimate before resuming with changed settings, which may require additional paid requests.
- Use the project quality preset’s batch size for provider comparison samples unless you specify a size. For example, Refined uses 600 tokens per batch.
- Keep rolling summaries working with Fast when context is omitted. Show batch size overrides beside Quality and include incompatible checkpoint warnings in agent translation results.
- Restore the preferred worker count when a shorter input or a stricter context limit no longer applies.

### Phase 38 — Language checks, subtitle layout and review

- Keep numbers on different lines separate in QA. A normalized separator counts as one character for reading speed, which can expose previously missed warnings.
- Preserve long identifiers, combining marks and protected text during reflow. Keep RTL direction local to each ASS or SSA line, including bilingual output. Hard spaces stay within a line.
- Leave ambiguous emphasis in place and protect unrelated text from partial-word changes in the optional fantasy pack. Its repairs now cover standalone words only. Forms with attached prefixes or suffixes and chained repairs can be left unchanged.
- Count dash-led turns separately from wrapped continuations. Compatible checkpoints keep completed work and reserved review passes. Pending cues receive the corrected turn count without a prompt revision.
- Honor explicit Latin-script Arabic without Arabic-script repairs or automatic RTL formatting. Shared script alone no longer counts as leftover source text. Known English-to-Arabic copied fragments appear in cue reports and review CSV as advisories only.
- Auto considers every secondary language with enough evidence across cues. If a previously locked source becomes mixed Auto, Nyx keeps the original checkpoint and warns before using separate progress. Fresh requests can incur charges.
- Refined and Best use the active readability profile. Multiline separator counting and target limits can select more cues for paid optional review. Short replies, verbatim code and authorized sentence layout omissions no longer cause unnecessary selective calls. Independent warnings still apply.
- Best leaves linked corrections for a user decision unless the entire group is undecided and style-only. It never applies suggestions automatically.

### Phase 37 — OCR robustness

- Preserve readable OCR cues when individual images fail. Offer an editable review SRT and a partial local estimate. Block automatic translation until missing dialogue or timing is supplied.
- Reuse identical images, omit transparent presentations and keep bitmap evidence aligned. Playback separates OCR languages and drafts and can jump to flagged cues.
- Leave older cache entries in place and use a new cache key for verified results with presentation mapping and review status.
- Keep readable PGS images with undefined background colors or clipped objects. Flag affected cues, retry failed recognition attempts and refresh the OCR language name and findings when the interface language changes.
- Bound PGS decoding and check presentation timing before local recognition. Report unsupported sizes separately from malformed input.
- Check cached OCR identity and subtitle consistency. Preserve occupied files and report restore failures without repeating recognition.

### Phase 36 — Review editing, recovery and playback

- Follow unsorted and overlapping subtitles, leave uncertain comparisons blank and keep editing available after a comparison or styling failure.
- Skip cover art and use the default usable audio stream. Copy compatible video during audio conversion and verify prepared streams before playback.
- Keep the GUI responsive during playback work. Confirm before replacing unsaved Text Review edits and respect deliberate removal of inline tags.

- Preserve literal dialogue, style controls and existing RTL direction when editing subtitles. Keep explicit Text Review markup edits and save only changed rows in each request.
- Protect pending typing and isolate delayed replies. Identify failed tracks after Save All. Resume a live playback session on refresh when the tab holds exclusive access, and flag older edits that need checking.
- Match visible bilingual evidence to original spans, including VTT entities and canonically equivalent Unicode. New review packets use version 5. Earlier versions remain available for local replay.

### Phase 35 — Playback and output recognition

- Write ordinary SRT cues so players can detect translated and reviewed files. Keep reading older Nyx markers and remove standalone SRT markers on new copies. Fill ASS Actor credits.
- Keep older SRTs with a standalone Nyx marker and a localized opening credit aligned in folder reruns, review and project audits.
- Recognize exact default SRT credits across profiles. Keep a bounded local record of output hashes and credit types for custom and disabled credits. A missing record can require manual checking on a different machine.
- Restore plain embedded text extraction, protect short Hindi outputs, warn about control characters and explain when earlier drafts or CSV findings cannot follow a changed reading.
- Embedded text now uses its own encoding decision. An old embedded checkpoint created with a saved external encoding other than Auto can require one fresh translation. Check the estimate before resuming.

### Phase 35 — Decoding and subtitle preflight

- Offer local encoding choices before translating uncertain text. Apply folder choices only to uncertain files. Detect extracted tracks independently and keep generated OCR text in UTF-8.
- Warn on inherited U+FFFD, zero-duration ASS events, mismatched event fields, mixed ASS drawings and readable nonstandard WebVTT. Block unsafe timings and merged WebVTT cues in estimates, translation and review.
- Preserve indented ASS dialogue and isolate incompatible checkpoint, draft, review and project cue identities.

### Phase 35 — Source selection and extraction

- Match automatic embedded selection to the chosen source language across the menu, previews and execution. When no label matches, Auto can use untagged tracks and reports the assumed source language. Explicit track numbers override conflicting labels with a warning.
- Convert MP4/MOV `mov_text` to timed SRT, report unsupported codecs and use FFmpeg stream indices when Matroska track identities are uncertain.
- Discover TS/M2TS outside Blu-ray clip directories, distinguish Hindi from accessibility tags and avoid automatically queuing OCR and reviewed copies on rescans.

### Phase 34 — Terminology and consistency

- Filter approved glossary entries by language pair and disclose skipped entries in estimates and progress. Capitalized names no longer trigger reviews for lowercase words.
- Preserve approved aliases and cue scopes through project edits and JSON, CSV and Nyx TMX transfers. New entries follow the project target.
- Align the local audit with approved terminology and correct the intended output cue when Nyx adds an opening credit.

- Preserve translation-memory context, approvals and provenance across edits and transfers. Imports validate before writing and roll back together. Skip protects existing approvals even when the imported target differs. A memory key collision skips that proposal and leaves the finished translation usable. Distinguish first and last cues without rekeying existing rows.
- Apply explicit formality to prompts and DeepL preferences (live-unverified). Recognize regional English for Arabic agreement, distinguish mentions from direct address and discard unsupported cast-gender evidence.
- Keep matching audit dismissals and unlabelled glossary targets. Identify conflicting terms and list valid project entries alongside damaged row numbers.

### Phase 33 — Provider transport, capabilities and estimation accuracy

- DeepL checks ASS boundaries before full translations. With Nearby and an explicit backup it keeps scheduler batches for checkpoints and groups outstanding cues for the backup. Otherwise resume saves each completed group. Its endpoint is editable in provider setup. Batched transport remains live-unverified.
- Preview counts protected breaks, local request splits and response schemas. `estimated_cost`, `estimated_cost_all_targets` and GUI `estimated_provider_fee` can be null. `price_basis` explains why. Separate billing, pending inputs and partial observed costs no longer produce a misleading total.
- Usage summaries distinguish fee-free routes from missing cost data. Inactive reviewers no longer suppress estimates. Structured invalid requests stop without transient HTTP 400 retries.
- Gemini model lists follow bounded pagination. Free model labels require explicit pricing evidence. Ollama usage is supported. DeepL, Azure and Google Cloud no longer advertise unsent native glossaries.
- OpenAI-compatible request adjustments require a structured rejection identifying the unsupported parameter. Servers returning prose alone may need manual settings.

- Generic provider outages no longer trigger recursive batch splitting. OpenRouter upstream HTTP 400 retains up to two transport retries. Explicit size errors reduce the batch immediately. Provider diagnostics retain bounded identifiers and omit upstream messages. Filtered replies retain validated cues, with bounded recovery and visible unresolved work.
- Free translation and DeepL share classified transport handling. Gemini recovery keeps the requested model in settings. No new providers or automatic routes.
- Usage counts dispatched retries, parameter corrections and marker repairs separately. Missing or partial evidence is identified in reports. Historical readiness labels come from recorded route evidence. No new live qualification.

### Phase 32 — Context, batching and resume

- Resume reconstructs Smart and Full history from accepted first answers and restores conflicting term exclusions. Compatible older checkpoints keep completed translations. Nyx reports unavailable history before continuing and preserves incompatible checkpoints separately.
- Estimates and execution skip completed cues within the same batches. Duplicate detection keeps original neighbors and scoped cues. Extracted previews look for progress beside the media or in the selected checkpoint folder.
- Checkpoints and scoped terms use the exact bytes read for translation. Exact approved memory hits retain protection through optional review and shortening. Local memory updates commit once per pass.
- Smart retains recent accepted translations one cue at a time. Full adds a bounded source window around the requested cues. Existing checkpoint fingerprints and factory settings are unchanged. More context can increase input costs.
- On a synthetic 656-cue English-to-Arabic comparison with Phase 31f, all runs made 25 simulated requests. At the 800-token context budget Smart averaged 2,199 → 2,821 estimated input tokens per request (54,976 → 70,515 total). Full averaged 2,199 → 2,857 at 800 (54,976 → 71,415 total) and 6,605 → 7,124 at 5,000 (165,136 → 178,106 total). These estimates include instructions and the reply schema. Actual provider usage varies.
- Offline receipts distinguish planned context from counts observed in translation replies. Run-time first-pass estimates follow the configured batches. Packed recognizes WebVTT pauses without hours.
- Retries and rejected cues no longer supply terminology proposals. Unused proposals cannot erase a valid rendering. Short replies shared by short source lines no longer trigger selective review on repetition alone.

### Phase 31f — Release inventory and installation

- Release scans use the staging allowlist even under build or dist directories. Scans check filename components separately for high entropy. Findings withhold matched values.
- Both packaging workflows build and check the public staging tree. Assembly reports the failed check without printing private paths or values.
- Candidate verification checks packaged source and resources, archive membership, hashes and release metadata. The unsigned assembly statement identifies supplied archives and leaves build origin unverified.
- Historical provider labels distinguish the v0.6.2 matrix from later limited checks. Contributor setup includes constrained Ruff and mypy installs.

### Phase 31f — Provider checks and certification evidence

- Scoped GUI runs report unattempted cases separately. Provider checks distinguish HTTP errors from unknown delivery and show unchecked results when no translation arrives.
- Transaction tests keep recorded usage on failure, distinguish routing from cue and script checks, and leave certification unchanged.
- Provider labels now show historical dates and scope. GUI certification requires matching job and artifact evidence and reports configuration refusals separately.

### Phase 31f — Benchmark evidence

- Benchmark scoring, calibration and case labelling share a spending limit per invocation, including cross-checks. Reports separate reported charges from unresolved reservations. Cached-only runs stay offline.
- Benchmark requests use temperature and reasoning settings only where supported. CLI errors identify missing credentials, unsupported endpoints and invalid candidate files without exposing private inputs.
- Limited comparisons use the same cues across arms. With a candidate file, missing IDs and blank strings are unscored. Include stored text explicitly for unchanged cues in sparse files, or omit the file to evaluate the stored baseline.
- Verification checks dataset and split hashes, counts and evidence provenance. New judgements bind the speaker and neighbours. Older judgements remain usable with a context warning. Damaged cache lines and ambiguous reply rows no longer invalidate independent results.

### Phase 31e — Translation recovery and subtitle integrity

- Nyx checks reply text and cue identities before using them. Partial replies keep reliable cues. Empty output at the token limit stops without splitting the entire batch. Rate-limit waits over ten minutes stop with retry guidance.
- Final repairs target affected cues, including after resume. Unexplained structural failures stop automatic repair. When possible Nyx saves a separate `.failed` subtitle for inspection.
- Review saves reject invalid IDs and broken cue layouts. Text Review allows intentional style edits. Live Review protects hidden markup. Export checks cover timings, ASS fields, literal markers and WebVTT escaping.
- Selective review can correct numbers and addressees while retaining the draft when an edit conflicts with source evidence. Optional Arabic shortening allows implied subjects and checks the revised text before accepting it. Review and provider errors now include Arabic guidance for empty lines, excessive waits and exhausted output limits.

### Phase 31d — Agent contracts and durable execution identity

- Nyx links saved subtitles, companion files and reports to their job as each save succeeds. A crash just before recording a file can leave an unlinked copy. Inspect the output folder and any `*.recovery` files after Stop now.
- Invalid saved options remain read-only. Abandoned invalid entries now share the 90-day and 2,000-entry limits with terminal history. History cleanup leaves output files untouched.
- Event creation protects the authorized directory from substitution. Processes sharing a log coordinate appends and rotation to bound verified backups. If the rotation lock stays busy, Nyx appends the event and defers rotation.

- Retry verifies the original run, settings, pending inputs and reusable targets. Edited or missing finished folder entries no longer block unfinished work. Retry costs that include earlier work are labeled. Run again starts a new execution. Check provider usage before retrying interrupted work because unsaved requests can be billed again.
- Fixed unstable Automatic source selection on short, ambiguous subtitles and preserved valid parallel results when another batch fails.
- Keyed starts now reserve their job atomically. Retry keys include the parent job and selected inputs. Concurrent workers and restarts respect live ownership.
- Stop lets Nyx finish saving a completed subtitle and prevents the next provider request. Stop now revokes permission to publish. A request already sent may finish. Interrupted Agent-assisted jobs keep active batches. Agent-assisted translation must be the primary route.
- Fixed-rule comparisons count translation and repairs. Final totals also include new AI glossary and review calls. Targets have separate working state and folder accounting works without optional reports.
- Machine translation requires a provider and targets, supplied directly or through project defaults. Failure categories survive job reload. Artifact and report listings support pagination.
- Agent-assisted submissions reject conflicting cue keys and damaged placeholders. Long cue notes retain complete entries. OCR download permission appears only for OCR inputs.
- Folder report selections are independent in GUI and machine jobs. Folder reports and the jobs CSV are now opt-in. On the human CLI use `--review-html` for the previous full bundle or `--report-json` for JSON and CSV. Usage stays in the manifest. Discovery, folder, OCR and self-test errors have consistent exits.

### Phase 31c — Provider routing and privacy

- The final usage summary includes new Best and Full review requests, reported tokens and cost. Reopening an existing review adds no usage.

- Speaker hints retain names such as Ed and names with spelling joiners. Directional marks are stripped from hints only.
- Transfer details distinguish keyless optional authentication. Finished jobs label the fixed-rule estimate separately from the prepared preview.
- File protection checks avoid scanning the same source object twice per check for standalone subtitles.

- GUI, CLI and agent estimates now share offline preparation. Receipts cover mixed local and remote routes, context, cast, reuse, conditional draft processing and service authentication. The GUI shows details in English and Arabic.
- Translation and review omit unsafe ASS and WebVTT speaker hints while preserving the original subtitle fields.

- Provider edits require permission to reuse a credential at a changed endpoint. Keyless endpoint imports and clearing session or plaintext keys work without a system vault. Clearing refreshes both settings files once. Google Cloud uses a request header for its key.
- Provider requests refuse redirects across origins. Queued jobs and resumed batches verify their submitted routes. OpenRouter order and fallback limits also apply to glossary and review requests.
- Existing automatic checkpoints remain on disk when a fresh start is needed. Explicit backup attempts report affected cue IDs and the model when applicable.
- Restricted agents must have access to a job before controlling it or exchanging dialogue. Detached workers retain the submitter’s restrictions and recheck folder inputs on resume.
- Restricted sessions retain normal dialogue and job history cleanup. Folder scans skip unreadable subfolders while still rejecting paths outside the allowed roots.
- Agent estimates, translations and durable starts respect project provider, model, language and quality defaults when the caller omits them.
- Automatic translation stops if the configured default fails. The GUI checks that provider before submitting a translation. Older Automatic or blank defaults keep their first choice, Free online, if enabled. Nyx warns before saving this change and leaves previously ignored backups off.
- Privacy receipts include remote reviewers and explicit backups. Free translation uses unofficial Google Translate and may also contact MyMemory.
- Ordinary settings saves and exports preserve the settings underneath environment overrides. Imports cannot redirect an existing provider credential.

### Phase 31b — Integrated file safety

- Settings shows preserved files in mixed OCR storage. Interrupted cleanup
  ignores persistent locks in its scan budget. The cleanup wait limit no longer
  cuts off concurrent recognition, downloads or installs. Waiting jobs can stop.
- Rotation records survive restart. Nyx keeps unverified backups and uses
  another name when needed. Diagnostics flag delays and report omitted events
  when writing resumes. Refused report paths preserve an earlier run on resume.
- Fixed empty OCR inventory guidance, live language changes, Arabic estimate
  notifications and wrapping of Windows paths in job details.
- Windows verifies the extracted 7-Zip executable and library before use.
  Diagnostics pause at the size limit if rotation cannot proceed safely.
- Added Arabic errors, a bounded malformed Unicode retry, saved draft receipt
  cleanup and aborted folder preflight records. Single-file CLI runs warn when
  given folder report flags.
- Added native exclusive rename paths and player permissions on POSIX.
  Real filesystem qualification for this phase covers Windows only.

### Phase 31b — Companion files and corrections

- Generated reports, glossaries and review CSVs take independent free names. Explicit exports and report destinations must be new. Batch reviews read the recorded CSV only when its contents still match.
- `--overwrite` refuses unrelated symlinks, redirected outputs and multiply linked files. Omit it to save a numbered copy. Aliases of the source still get a numbered output.
- Invalid Unicode is rejected before accepting a translation. A failed companion leaves the saved subtitle available. Completed reports can outlive job history.
- Corrections require current findings in the GUI and preserve formatting in independent reviewed copies. Repeat the audit for findings created before this change. Playback reports a remaining draft separately after a successful save.

### Phase 31b — Managed OCR storage and verified extraction

- Windows OCR setup stops before acquiring packages if the runtime folder is occupied and detection failed. Failed installs remove verified staging files and leave unknown or redirected contents alone.
- Compatible custom cache entries remain readable after a profile reset. New cache writes, runtime downloads and cleanup in managed custom storage require local registration.
- Settings can clean registered cache and download files in new custom OCR storage. Compatible legacy caches remain readable. Unverified leftovers stay protected.
- Concurrent requests share completed cache entries. Interrupted writes can be cleaned when their creation records still match.
- Windows extraction uses protected, reverified installer and helper bytes. Nyx checks the staged runtime before publishing it and preserves existing runtime folders.

### Phase 31b — Playback recovery and preparation

- Reopen a matching playback track to recover edits. Choose between simultaneous drafts, then save or discard just the selected one.
- Settings can collect verified temporary files left by interrupted jobs. Older unregistered folders remain protected.
- Resume now separates targets and reads compatible legacy progress without modifying it. Overwrite can recover from an interrupted publication that left an extra verified link.
- Retained OCR copies inherit the destination folder’s permissions on Windows. Generated OCR is read as UTF-8 even when an input encoding override is set.

### Phase 31b — Subtitle publication and recovery

- Fixed intermittent false publication and ownership failures on Windows Python 3.12+ when two filesystem queries report different modification times for the same file. Nyx now uses the same timestamp source for both checks.
- Fixed a Windows publication error on StableBit DrivePool. Nyx now follows the staged file through a rename even when its file ID changes. This also covers overwrite, reviewed copies, OCR retention, estimate reports and recovery.
- On Windows, LF sources now produce LF output instead of CRLF. Translated and reviewed subtitles use the predominant source line ending, preserve the presence or absence of a final newline, and retain the original ASS and SSA dialogue prefix spacing.
- Completed translations have local recovery records during publication. Where atomic publication is unavailable, Nyx keeps the completed bytes for recovery and reports their location. A new final subtitle never appears partially copied.
- Concurrent review saves get separate completed copies. Playback keeps unsaved edits when validation or publication fails. Save All reports tracks still needing attention.
- Estimate reports, settings exports and agent corrections publish from synchronized sibling files.

### Phase 31b — Ownership, leases and safe removal

- Playback tracks the files it creates and waits for workers and streams to finish before cleanup. Unsaved drafts and unexpected files stay on disk.
- Settings checks default OCR data and inactive diagnostic rotations again at cleanup. Busy or unverifiable resources stay in place. Partial results show what Nyx removed.
- Opening Settings → Data allows OCR, component downloads and support collection to continue. New users of a folder wait for an active cleanup to finish.
- Windows playback recognizes installer-created default folders when an administrator starts Nyx without elevation.

### Phase 31b — Immediate loss prevention

- SUP and embedded translations resume from persistent checkpoints. OCR works privately, reuses identical retained copies and preserves edited copies.
- Settings exports and publish staging require fresh destinations. The Windows uninstall option `-RemoveUserData` now targets verified settings files only.
- Generic cleanup retains checkpoints, run manifests and playback data. Diagnostic cleanup offers only verified inactive rotations in the default log folder.
- Playback protects unsaved edits during timeouts and capacity eviction. Closing a session leaves unsaved drafts in per-user storage.
- Playback accepts relocated profile paths, checks the ownership of Nyx folders and reports a bounded cache size in Settings. If unsaved sessions belong to closed tabs, restarting frees the slots.
- Windows playback accepts the process user or default owner and recognizes default folders created by an elevated installer under a user-owned profile.
- Unsupported image tracks are refused before extraction. New retained OCR copies inherit the media folder's Windows permissions. Recognition and translation still use private working files.

### OCR permissions and GUI safeguards

- The workspace now honors saved Windows OCR installation permission separately from downloads. Existing settings are preserved. With installation enabled and downloads disabled, verified cached installer and extractor files can still be used.
- GUI requests reject malformed Boolean options before OCR, playback overwrite, provider changes or credential clearing. Send JSON `true` or `false`.

### Job contracts and history

- Job switches, including nested OCR permissions, require JSON booleans. GUI and agent job payloads now reject `"ocr": null`. Omit `ocr` or use `"ocr": {}` for defaults.
- Nyx refuses invalid defaults and settings imports before saving. When loading an existing file, Nyx disables malformed permissions and paid features and uses defaults for malformed output preferences. The GUI and diagnostics identify the affected keys. Automatic upgrades preserve the stored switch values for review.
- The agent request schema accepts all 82 current job fields for estimate, translate and start. Other actions retain their 80-field limit.
- Invalid saved jobs are read-only. Status and wait immediately report a blocked job with `runnable: false`. Invalid nonterminal records remain in history. Terminal cleanup limits still apply.
- Previously registered estimate jobs can no longer hand out pending dialogue batches.
- An invalid output switch can now activate its default. For example, numeric `0` in `rtl_ass_auto_direction` and `null` in `default_report_json` both fall back to enabled. Check the listed keys before saving. Explicit `false` is preserved.

### Agent identity and event files

- The agent CLI preserves identity flags before and after the action, rejects conflicting values and honors `wait --timeout-seconds 0` as an immediate status check.
- Each `--events-jsonl` invocation requires a new file. An occupied path returns `output_exists` and `choose_new_events_path` with exit code 2. Keep the same idempotency key for an identical retry and choose a fresh event path.
- Event paths can use short directory names and linked parent folders within the resolved allowed roots. Nyx rejects links at the final filename and conflicts with planned subtitle and report outputs.
- A missing `--request` file now returns `invalid_input` instead of `invalid_request` (exit code 2). The standalone agent CLI loads configuration once per invocation and shares it with the service and progress redaction.
- Progress records are serialized, redacted and flushed through one UTF-8 handle. Provider certification is unchanged.

### Bilingual review

- New version 4 packets keep source formatting and hidden metadata out of review dialogue. Quotations are checked against visible words and mapped back to the original cue locally.
- Existing version 1–3 receipts remain replayable locally. Best and Full review leave unreadable receipts blocked for manual review to prevent another automatic charge.
- ASS and SSA keep literal `<i>` and show `\h` as a space. SRT and WebVTT treat italic tags as formatting. Hidden-only quotes cannot support edits. Ambiguous cues can block automatic review.

### Source files and OCR cleanup

- A translation that would overwrite its source now uses a free numbered filename. Review CSV paths that alias an input are rejected.
- Without `--overwrite`, Nyx keeps an existing `episode.ar.failed.srt` and saves the next failed validation output as `episode.ar.2.failed.srt` if available.
- Windows translation output can use a no-replace move on drives without hard links. If publication fails, Nyx reports the recovery file or explicitly warns when it could not save a complete copy.
- Generic OCR cleanup requires verified cache or download folders in the default installation. Custom OCR directories remain available for recognition.
- Nyx skips cleanup if a cache or download folder exceeds the safety check limit of 20,000 files and subfolders.

### Estimate-only safeguards

- Jobs labels saved estimates and offers **Estimate again**. Retrying an estimate creates a separate report without translating. Workspace hints and folder status follow the selected mode and interface language.
- Video estimates detect embedded subtitle encodings, including Arabic Windows-1256. Short file locks trigger cleanup retries. If a folder blocks safe report publication, Nyx suggests another artifacts folder.
- Estimates clean up their own tracks and OCR subtitles while keeping the recognition cache reusable. Saved reports omit dialogue previews and use a fresh numbered filename when needed. The agent flags temporary inputs with `prepared_input_temporary: true` and an empty path.
- Estimate-only requests no longer start folder translation or connected-agent exchanges. The CLI requires one file and rejects conflicting actions. Synchronous agent callers should use `estimate`.
- In the Web GUI, **Estimate cost** previews selected folder files locally. Single videos and image subtitles use local preparation for preview.
- Saved text estimates can be stopped while queued or scanning. They finalize the report during validation without entering translation or waiting for a connected agent.
- Use `--estimate-cost` alone only when translation is intended. Folder previews count eligible text files and flag pending extraction. They cannot provide a complete price. Durable estimates accept one external text subtitle and save beside it unless `artifact_directory` redirects the report.
- OCR preparation can fetch permitted components. Recognition text stays in the local cache. Interrupted processes can leave temporary files. Older cache entries may contain paths.

## Unreleased — Phase 30C — Copied English words

- English to Arabic QA flags standalone lowercase English words copied into Arabic dialogue. This advisory adds no translation requests or edits. Existing checks for longer script leaks remain in effect.

## Unreleased — Phase 30B — Proper names

- In model name modes, the prompt requests quotation marks for named places, groups, organizations and departments in Arabic, Persian, Urdu, Hebrew, Chinese, Japanese and Korean. Nyx does not insert these marks or adjust wrapping for them.

## Unreleased — Phase 30A — Language prompts

- Model translation prompts display known language names with their language tags. Address rules use the source context across languages. Older model checkpoints restart when the prompt revision changes.

## Unreleased — Phase 30D — Dialogue layout

- Simple single-break ASS dialogue with a speaker can use sentence-first layout in prefixed and compound dialogue styles. This removes the break from the model input and restores layout locally. Complex or unidentified styles retain their original handling.

## Unreleased — Phase 29C: concurrent folder translation

- Run up to four independent episodes together in API folder jobs. Two is the default. Each file keeps its own context, reports and checkpoints. Provider limits and request spacing are shared. Choose one file for sequential translation.

## Unreleased — Phase 29B: subtitle integrity

- Use sentence-first layout for simple Flashback, Flashback Italics and Italics dialogue. Warn on newly punctuation-only lines and fragments. Retry connected fragments together within the current batch and preserve the draft for review when a safe group cannot be formed.
- Give the model a full-name example when parentheses are enabled. The updated prompt and sentence layout invalidate incompatible translation checkpoints.

## Unreleased — Phase 29A: dialogue preservation

- Keep repeated words, conjunctions and pronoun spacing as translated around inline styling. Arabic presentation cleanup no longer rewrites them, including with the optional fantasy terminology pack.

## Unreleased — Phase 28 part 2: names and Live Review

- When Nyx chooses dialogue line breaks, it now prefers to keep a short parenthesized name on one line if it fits. This changes local layout only, not the translated words or model instructions.
- Two-line dialogue now prefers a break after punctuation or a closing parenthesis when both lines fit the selected width and each contains at least a quarter of the cue. Otherwise the existing name-safe wrap stays in place. No additional model requests.

- Live Review keeps typed corrections in the local draft when using Next, Previous, or clicking a cue. Reviewed ASS files preserve pasted Unicode line breaks and editable nonbreaking spaces separately; saving checks the complete edited dialogue against the reparsed file before writing.

- Character names: the AI translator now writes names and nicknames directly in parentheses, like (Krai), in every language. The private ⟦n⟧ name markers from Phase 28 are removed; a model could garble them and they leaked into 52 lines of five episodes.
- A line whose brackets don't balance is asked again once, then kept with a warning. A leftover internal marker is never saved: it is asked again, fails the final check, and is not reused from translation memory.
- With an optional cast list and approved spellings, Nyx adds parentheses to listed names the model missed (0 tokens).
- Subtitle QA no longer warns when a translation adds balanced parentheses around names; a lost or unbalanced parenthesis still warns.
- Live Review: opening an episode now edits the translation beside the video and compares it with the original inside the video. Both subtitle choices are dropdowns next to the player above the line editor, which shows the compared line. One toolbar sits on the line list (search, previous, next, auto-scroll, undo, redo, save), the list has number and time columns, fills the rest of the window, and pairs lines whose timings differ slightly. Arabic labels are translated and the styles use the app's theme.
- Fixes from Codex's review: "Save subtitle" and "Save all edited" now apply text typed in the editor first (it used to be dropped unless "Apply edit" was clicked), and both return to the line you were on. "No comparison" stays chosen until the video is closed. A subtitle that cannot be read back now reports its real error instead of a crash in the marker check. The Settings label and CLI help describe the new name default.
- Live Review line breaks follow what you type: each line break in the editor is saved as a subtitle line break, an added one becomes a proper break, and a removed one is dropped. Before, retyping a whole line could leave a raw line break in an ASS file, which cut the subtitle line and silently lost the rest of the text, or put the old break inside the last word. A blank line typed into an SRT cue could split it into two cues. When a line is rewritten, styling such as italics is placed on word edges. Saving a reviewed copy again now makes `E07.ar.reviewed-2.ass` instead of `E07.ar.reviewed.reviewed.ass`, and reopening the video picks the newest reviewed copy.

## Unreleased — Phase 27: sentence-first dialogue

- Translate ordinary dialogue with mid-sentence emphasis as a whole. Match optional cosmetic spans against the finished translation; warn rather than splitting a sentence into words to recover formatting. Signs, placement, drawings, karaoke, ambiguous mixed overrides and whole-line styles remain protected.
- New jobs default to straight-quoted character names on prompt-capable providers. Direct translation doesn't receive AI instructions. Saved Off stays off, and approved translation memory still takes precedence over the factory preference.

## Unreleased - translation and series workflow fixes after the redesign

- Both name-formatting methods use straight double quotes for new name wrappers. The web workspace warns before Start if a backup translator cannot follow AI name instructions. Series glossary transfers use the shared language pickers, including custom language codes.

- Arabic and other RTL ASS/SSA exports now use automatic line direction by default, keeping italics. The translation form shows whether the saved opening-credit default is on or off.
- Character names can be quoted or parenthesized locally from approved names, or recognized in the original AI translation request without a cast list. Both are optional. Luna uses keyed structured responses for compatible translation batches.
- Projects → Terms can import and export an approved series glossary by language pair. Season drafts export edited translations without rescanning or approving them. Alternate tracks for the same episode do not get extra votes.
- Paid cast drafts check route prices and bound the output before sending dialogue. If Nyx cannot verify a route within the spending limit, it sends no paid request.

## Unreleased - web interface redesign

- New web interface in the same dark theme: a sidebar with Translate, Live Review, Projects, Jobs, Providers, Settings and Help; it opens straight on Translate.
- Translate is one page: source, languages, translator and quality, then optional Advanced settings in named groups; the cost estimate and Start stay in view.
- Jobs is a table with one action per row; Providers are grouped with set-up translators first; Projects has tabs, including series names, season terms, a cast draft and Compare translators.
- Review is now Live Review, with Text only as a mode inside it. Setup and Features moved into Help, with a Getting started checklist, "Show me" links and an optional-tools installer (FFmpeg, MKVToolNix, picture-subtitle reader and language models; it asks first).
- The whole interface is available in Arabic, including messages shown while a job runs. Your subtitle text and file names are never translated.
- The cost estimate is dimmed while it is being recalculated, so old figures are never read as current.
- The previous interface was removed from the app; earlier milestones keep it.

## 0.19.1 - release candidate

- Corrected the pinned FFmpeg download and Windows installer version diagnostics; verified the Windows x64 one-click lifecycle.
- Tested the pip lifecycle, native WebKit interface, ten subtitle input paths and an agent handoff on Apple Silicon macOS. Documented the limits of provider and platform coverage.
- Fixed early worker pause/cancel handling, credit detection, local endpoint privacy reporting, and isolated automated tests from the real credential vault.
- Raised the minimum to Python 3.11 to ship patched Pillow 13; refreshed the certificate bundle, MCP and HTTP test dependencies; made bidirectional formatting characters explicit in QA source without stripping them from subtitles.

- Series cast facts stay shared; translated terms use explicit source/target pairs. Legacy terms can be previewed and assigned without deleting them.
- Full review now means all eligible cues, including in Best. Scope changes reuse checked cues and replace stale ledger coverage.
- Dismissals are bound to the exact translated wording and variant. The old dismissal file remains untouched; concurrent writers use transactional hash storage.
- The estimate describes review scope and the job report separates review coverage from translation retries.
- Arabic output QA counts visible dialogue, not Nyx's internal style and line-break placeholders.

## 0.19.0 - local release candidate (Phase 24, 2026-12-05)

Not published. Summary: ideas from a review of other AI subtitle tools, rebuilt
Nyx's own way (no third-party code), each measured on Nyx's private benchmark
with dev/held-out splits. What did not measurably help is shipped off by default
and labelled.

### Output checks and retries (Gates 2-3)
- Output guards after ID/JSON validation on every route: wrong script, lines
  merged or padded, lines slid onto the wrong cue, duplicates, provider error
  text and chat filler. A flagged cue is re-asked once with the exact reason;
  it is never deleted. False flags: 0 of 940 benchmark controls; 0 false error
  claims on an 81,938-cue episode corpus after a hand audit.
- Retry ladder: same batch once with the reason, then halves, then single cues.
  A cue still bad after its re-ask keeps its source text and is reported (fail
  closed); a cue accepted on its first answer is never replaced. Translation
  memory proposals are withheld for failing lines.
- Earlier-translation history keeps first-answer cues only, each repeated line once.

### Cast sheet and series memory (Gate 4)
- Per-series cast sheet (names, nicknames, gender) in the TV/movie context: GUI,
  CLI `--cast`, CSV import, `cast-draft`, agent guidance. Who-talks-to-whom is
  never required. Series memory (`--series-memory`) reuses one show's cast,
  approved glossary and translation memory across episodes.
- The per-scene "people in this scene" list is **off by default** (the dev gain was
  not confirmed on held-out); it is an opt-in for unusual names: `--cast-scene-list`
  / GUI "Also send the cast list for each scene".

### Addressee notes (Gate 5): measured worse, removed
- An experimental option asked the model who each unclear "you" was spoken to and
  warned on unsure lines. On dev it left more lines wrong (23 vs 14) for about
  +50% tokens, so the owner removed it (2026-12-05). The risk detector it used
  stays: Best review uses it to choose cues.

### Glossary hygiene and source safety (Gate 6)
- AI term proposals are kept only if the source term is in the batch and the
  rendering is used in the reply (Arabic inflection tolerated); a term proposed
  with two spellings is dropped. False rejection 0.53% on 14,626 real batches.
- `nyx-translator season-terms`: a local glossary draft from a season (no request).
- Bidi overrides, direction marks, zero-width spaces and BOMs are stripped from
  the source before sending (ZWJ/ZWNJ kept). Windows-1256/1252 sources show a
  warning. ASS: Comment events untouched; identical stacked layers translated
  once; a sign layer never shares a dialogue translation.

### Arabic RTL and the optional Netflix-Arabic profile (Gate 7)
- Direction marks are never counted in line length or reading speed.
- `--style-profile netflix-arabic` (off): warnings only, dialogue only (42
  characters per line, 20 per second, two lines, punctuation and hyphen rules).
  Signs, on-screen text, songs, titles and notes are never measured.
- `--shorten-long-dialogue` (off, needs the profile): one request per over-long
  dialogue line, never retried; kept only if strictly shorter and every name,
  number, negation, marker and the addressee's gender and number are kept. Every
  shortened line is listed for review.
- `--rtl-ass-auto-direction` (off): Arabic ASS styles let the player choose line
  direction (Encoding -1). Player check: fixes VLC/libass, ignored by PotPlayer;
  no longer needed after the change below.
- Owner decision after Gate 10, measured in PotPlayer and VLC (libass 0.17.1) for
  SRT and ASS: each RTL line is now wrapped in an invisible RLE…PDF pair. Lines
  that mix Arabic with Latin names, numbers or codes (`Conan؟`, `Star Wars`,
  `ABC-123`) now show in the right order in both players. The former RLM marks
  did not fix them in either player. Arabic, Persian and Urdu output also turns
  English `? , ;` into `؟ ، ؛` (a simple list: never inside numbers like `1,000`,
  English-only lines, tags or Hebrew). Both are local and cost no tokens. Files
  written with the old RLM marks keep that style when edited in Review.

### Best review (Gate 8)
- Best now reviews only cues with a risk signal (QA flags, unclear addressee,
  lost negation, changed numbers, English left in the draft;
  `general.best_review_scope`, `all` restores the old behaviour). Style-only
  corrections are rejected in code. Review cost 0.045 vs 0.105 USD per 1,000
  cues, with the same substantive errors as Balanced on dev (14 = 14). Best
  stays experimental.
- Owner decision after Gate 10: lines the reviewer cannot decide (no clear
  evidence, common for Arabic "you") keep their translation automatically. They
  are listed only as an optional check and no longer block saving, and
  **Next unresolved cue** skips them.

### Cost, languages, metadata, warnings (Gate 9)
- Prompt order: run-stable text first, per-batch lines last (same lines).
  Cached tokens are logged; Anthropic models get a cache breakpoint. At Nyx's
  prompt size (about 800 tokens) providers cached nothing in the live check.
- Estimate vs actual (requests, tokens, cached tokens, cost) in the CLI and on
  the GUI job card.
- `--formality default|more|less` (Sie/du, vous/tu, usted/tú, вы/ты ...); short
  German, French, Spanish, Russian and Hebrew profiles chosen by `auto`. Arabic
  unchanged.
- `--nfo-context` (off): title, genre and a short plot from a local Kodi/Jellyfin
  `.nfo`, listed in the privacy receipt.
- A QA warning dismissed in the Review table stays dismissed when the same line
  is translated again (hashes only are stored).

## 0.18.0 - local release candidate (Phase 23, 2026-12-05)

Not published. Summary: review fixes certified live, existing-subtitle policy,
one source per episode, one cue-evidence builder, private real-corrections
benchmark, speaker/addressee check, model/reviewer comparison, Best quality
preset (experimental), honest labels and lint hygiene.

### Owner decision: Best quality and the Full review switch (2026-12-05)

- Best quality stays **experimental** and now reviews with stronger instructions
  (report only clear errors; for Arabic, who is addressed and gender/number
  agreement) and more reasoning (`general.best_review_effort`, default `medium`,
  sent to any reviewer model). It costs more and is not guaranteed to make the
  translation better; on the dev benchmark neither change beat the standard
  review with Luna. It is kept for stronger reviewer models
  (`general.best_review_model`).
- New optional **Full review** switch (GUI checkbox, CLI and agent CLI
  `--full-review`, MCP `full_review`): a standard second opinion on every cue
  after any quality. Suggestions only; never applied automatically.
- Estimates show the review for both (Best's deeper review counts ~200 answer
  tokens per cue). Review settings are not part of the translation contract, so
  turning them on or off never invalidates a resumable checkpoint.

### Phase 23 Gate 10: final certification fixes (2026-12-05)

- `agent:codex`, named in the agent CLI help, is now accepted as the agent-assisted
  route (it was rejected as an unsupported provider).
- CLI `--estimate-cost/--estimate-only` and the agent CLI/MCP estimate counted
  only subtitle characters plus 400 tokens once, so a full episode showed ~7,000
  tokens for a run that used ~84,000. They now count each batch (same chunking as
  the translation), ~1,100 prompt tokens per request and ~100 answer tokens per
  cue, report `estimated_requests`, and for Best add the review requests and
  tokens (shared with the GUI estimate).
- Best quality on an MKV/media input reviewed the temporary extracted subtitle,
  which is deleted after the job, so its suggestions could not be opened. Nyx now
  keeps that subtitle in app data, the job lists it as `review-source`, and the
  Jobs **Review** button opens it.
- The GUI declares its icon (the browser's automatic `/favicon.ico` request was
  the only console error).

### Phase 23 Gate 8: Best quality preset (experimental) (2026-12-04)

- New quality preset **Best quality (experimental)** in the GUI, CLI
  (`--quality best`), agent CLI and MCP job contract: Refined translation plus
  the speaker/addressee check, then a full bilingual review of every cue by an
  OpenRouter reviewer (`general.best_review_model`, default `openai/gpt-6-luna`).
  The subtitle is saved first and never changed by the review; suggestions wait
  in Review for accept/reject, and accepted edits go to a new reviewed copy.
  Never a default. Needs an OpenRouter key (checked before any request).
- The estimate lists Best's extra review requests, tokens and time before
  running.
- Fix: the GUI/MCP estimate under-counted prompt-model output about tenfold
  (JSON answers and reasoning tokens), so shown fees were ~30% low; it now
  assumes ~100 output tokens per cue for prompt models (measured).
- Measured on the private benchmark, Best was not better than Balanced, so it
  is labelled experimental. See the Phase 23 plan.

### Phase 23 Gate 7: targeted quality comparison (2026-12-04)

- `nyx-translator benchmark calibrate` measures a judge on known-wrong drafts,
  their accepted fixes and good cues before it is trusted for comparisons.
- `nyx_ai_translator.benchmark.arms` runs benchmark items through real Nyx
  routes (episode-shaped SRTs from the stored cues and neighbours; no owner
  memory, project or glossary) and through the bilingual review ledger.
- The benchmark judge tolerates reasoning models (low effort, larger answer
  budget) and leaves a malformed answer unscored instead of failing the run.
- Result: on 175 held-out cues no route (selective review, full review with
  Luna or a stronger reviewer, the Claude Code agent) was measurably better
  than Luna alone under either calibrated judge. Defaults are unchanged.

### Phase 23 Gate 9: honest labels and lint hygiene (2026-12-04)

- The Claude Code route now reads "Claude Code — agent-assisted (tested on
  Windows)" in the route picker, its help says "Tested on Windows; other
  platforms not tested.", and the same wording is in the Arabic interface,
  the agent CLI help and `docs/AGENT_INTEGRATION.md`.
- Ruff findings cleared (26 → 0) without behaviour changes: compound
  statements split, one lambda turned into a function, an unused import and
  an ambiguous variable name. The CI lint step (`ruff check nyx_ai_translator
  tests scripts` + `mypy nyx_ai_translator`) passes again.

### Phase 23 Gate 6: speaker/addressee check (2026-12-04)

- New local check for English→Arabic drafts (`pipeline/address_check.py`):
  a title or polite vocative rendered with the wrong gender (Ms. → سيد,
  ma'am → سيدي), explicit second-person forms of the wrong gender for a
  listener whose gender the cue states, Arabic dual address with no source
  evidence of exactly two listeners, a known name (speaker label, approved
  cast or glossary) missing from the Arabic, and the existing reply-evidence
  contradiction.
- Flags feed the existing selective review: the flagged cue goes back to the
  model with the reasons (`address_check`) and is never rewritten locally. In
  Balanced quality this runs for prompt-capable providers; with no flag there
  is no extra request.
- Measured on the private benchmark: no false flags on 940 good controls, but
  only about 1% of known addressee/gender/number/name/role errors are caught —
  most need scene knowledge a local check does not have. See the Phase 23 plan.

### Phase 23 Gate 5: real-corrections benchmark (2026-12-04)

- New `nyx-translator benchmark` command (`import`, `verify`, `stats`,
  `score`, `seed-phase21`, `phase21-check`) and item format
  `nyx-benchmark-item/1`: source cue, neighbours, speaker, delivered Nyx
  output, accepted correction or confirmed finding, severity, failure type and
  evidence file + SHA-256. See `docs/BENCHMARK.md`.
- Importers for Dexter S02 (Phase 21 R0), the Phase 21 qualification, *The
  Odyssey* and Dragon Ball Super/Kai evidence; fixed dev/held-out split by item
  ID. Data stays in a private folder; no evidence path ships with Nyx.
- Blind, randomized scoring with the Phase 21 rubric, a judgement cache (stored
  outputs re-score for free) and a hard spending cap per run.

### Phase 23 Gate 4: one cue-evidence builder (2026-12-04)

- **One source of per-cue evidence.** Speaker, approved cast, scene terms,
  reply evidence, retry/repair reasons and wrap requirements are declared once
  in `pipeline/cue_evidence.py`. The API prompt, agent cue notes and context,
  privacy receipt, translation-memory fingerprint and in-run dedup key all read
  them from there; the retry producers in `core.py` and `pipeline/quality.py`
  share one `retry_unit` helper (`core.py` −24 lines). No behaviour change: 
  golden tests frozen before the refactor reproduce the prompts, agent
  guidance, receipts, fingerprints and dedup results byte for byte, and a live
  OpenRouter run sent requests identical to the Gate 2 capture.
- A new test fails if any consumer ignores a hint another consumer sends,
  unless the registry states why (style names never leave the machine; DeepL's
  nearby context is already covered by the fingerprint's neighbour text).
- **Faster folder preview.** Videos are probed four at a time: the default
  preview of a 35-episode NAS season went from 15.9 s to 3.6–6.2 s.

### Phase 23 Gate 3: one source per episode, one listing per folder (2026-12-04)

- **One paid job per episode.** Folder runs group files by episode name
  (`Ep.mkv`, `Ep.en.srt`, `Ep.ja.srt`, `Ep.en.sdh.srt`, `Ep.ara.alt.ass` are one
  episode) and queue one source: an embedded full-dialogue text track in the
  source language, else a full sidecar in that language, then image subtitles
  (OCR), unlabelled sidecars, SDH, other languages, and forced/signs only as a
  last resort. The others appear in the preview as "not queued" with the
  reason and can be ticked to add them. An explicit selection is never
  regrouped. "Select ready files" leaves not-queued extras unticked.
- **Never translate a subtitle into its own language.** Subtitles already in
  the target language are not queued, including variant names
  (`.ara.alt.ass`) and names without a language code whose text is Arabic. On
  the real Conan Season 34 folder the old preview offered 14 Arabic files as
  sources; now none.
- **One directory listing per folder per scan.** Preview, machine inspect,
  cost estimate and folder runs share one index (`os.scandir`, no per-file
  stat/resolve), so a NAS season folder is listed once instead of once per
  input (Conan Season 34: 50 listings to 1).
- The no-selection folder cost estimate counts only the sources a run would
  queue.

### Phase 23 Gate 2: quality defaults (2026-12-04)

- **Existing-subtitle policy for folders.** One option in the Web GUI
  ("Existing subtitles"), the CLI (`--existing-subtitles`), the machine CLI
  (`agent start/inspect --existing-subtitles`) and MCP (`existing_subtitles`):
  `nyx-only` (default) skips only files Nyx already translated, so Nyx adds its
  own subtitle beside a downloaded one; `any-valid` (the previous behaviour)
  also skips when one valid, complete subtitle exists; `never-skip` always
  translates. Existing files are never modified; a new file takes the next free
  name (`.ar.2.srt`). The folder preview, machine `inspect --to LANG` and the
  run use one decision function and show the reason per file. "Overwrite"
  replaces only Nyx's own output, never a downloaded subtitle.
- **Balanced now gives AI models context.** Balanced quality (the default) and
  the Web GUI default use `smart` context memory for prompt-capable providers
  (OpenRouter, OpenAI, Gemini, Ollama, custom, agent-assisted): nearby source
  cues plus recent translated pairs. Without them a model cannot tell who is
  addressed; on Conan 1221 Luna wrote the dual "أنتما" for five girls, and with
  context it writes "أنتن المحققات الصغيرات". Free, DeepL and other
  machine-translation routes keep `none` (DeepL may use `nearby`), so their
  parallel speed is unchanged. A job saved part-way before this change restarts
  instead of resuming, because its context fingerprint differs.
- **Arabic addressee number.** The arabic-media profile tells the model that
  English "you" does not mark number: dual only for exactly two clear
  listeners, plural for a group (feminine only for an all-female group).
- **Script leakage is always repaired.** In every quality mode, a prompt-capable
  model gets one targeted repair for Latin letters inside Arabic words (e.g.
  "سونoko"). Refined/Pro still fail the job if leakage survives; other modes
  keep a warning.
- **Provenance marker without the credit.** Nyx's invisible marker is written
  even when the visible "Translated By Nyx" credit is off, so reruns and the
  folder workflow recognize Nyx output in every case. The stranded-SRT-text
  preflight ignores this marker line.
- **Review table no longer shows unchecked cues as "ok".** Every row gets Nyx's
  per-cue check even without a review CSV. The per-cue check (also used for the
  job's review CSV) now ignores the cue's own markup, so styled SRT cues such as
  `<font face="Trebuchet MS">` are no longer all reported as script leakage.

### independent code review fixes (2026-12-04)

- Folder reruns recognize Nyx's own earlier output (by its provenance marker)
  when a downloaded subtitle for the same language sits beside it. Previously
  the pair counted as ambiguous, so every rerun paid again and saved `.ar.3`,
  `.ar.4`, ... Conflicting non-Nyx candidates are still never skipped.
- Project cast names written with a capital (Will, Hope, Grace) only match
  capitalized mentions, so "I will"/"I hope" no longer receive gender hints.
  The translation prompt now explains `cast_for_this_cue`.
- Agent-assisted batches (Codex, Claude Code) carry Nyx's translation rules and
  per-cue notes: speaker, project cast, scene terms and, on a retry, the
  rejected draft and QA reason. Before, the agent saw only ID/text while the
  privacy receipt reported cast hints as sent, and QA retries were blind.
- SRT preflight warns about text lines stranded after a blank line inside a
  cue; they are kept unchanged and are not translated.
- Bilingual-review SQLite connections are closed after each use.
- mypy is clean again; Ruff skips private `.certification` scripts.

### OpenRouter default

- GPT-6 Luna is now the recommended OpenRouter model for fresh configurations. Paid bilingual review uses the saved OpenRouter model unless explicitly overridden. Existing user-selected models, Free routing, and direct OpenAI settings are unchanged.

### Dragon Ball Kai Arabic review

- Propagate intentional inline-emphasis cleanup into selective-review candidate
  selection and both review acceptance checks. Removed italics no longer cause
  paid false-positive retries or rejection of improved Arabic wording. Required
  line breaks and non-emphasis formatting remain protected.

### Kingdom S6 glossary and QA fixes

- Select approved glossary terms relevant to the current batch, speaker metadata,
  and nearby source cues before free-form context. Large project glossaries can no
  longer disappear silently when the context budget is exhausted. An oversized
  relevant glossary produces an actionable budget/batch-size error; previews mark
  truncation explicitly. Context fingerprints invalidate pre-fix checkpoints.
- Detect short English interjections left in Arabic output, including hyphenated
  mixed text such as `أه-huh`, without rejecting all short names and acronyms.
- Catch partial Latin transliterations joined to target-script words through
  apostrophes or hyphens (for example `جين'an`); separate names and uppercase
  acronyms remain allowed.
- Do not reject a valid Arabic preposition followed by digits after a subtitle
  break (for example `لـ 200`). Real split Arabic words remain QA findings.
- Move a subtitle break before a stranded first-person future prefix `سأ`,
  preserving letter order and every break marker. Ambiguous forms such as
  `ست` (which may mean six) are not blindly joined.
- Handle stranded Arabic conjunctions touching punctuation (such as `--و`)
  with the same break-preserving repair.
- After an unsuccessful strict morphology retry, eligible break-only cues use
  one bounded whole-cue translation without markers, then restore breaks at
  complete-word boundaries. Complex style controls are excluded; failed recovery
  retains the previous mapping and final validation remains blocking.
- Agent review saves work on Windows filesystems without hard-link support:
  unsupported link operations fall back to Windows no-overwrite rename. Existing
  destination/race protection and staged-file cleanup are retained.
- Diagnostic flush/close/reconfiguration failures (including a full log disk)
  no longer interrupt translation or GUI/agent operations. Failed handlers are
  detached safely and a sanitized diagnostic-health error remains visible.

### Kingdom S5 field validation

- Preserve leading ASS overrides even when the same override recurs later
  within a cue; avoid dropping the first italic/style transition on rebuild.
- Retain original boundary whitespace in protected-segment fallback, without
  adding spaces to intentionally joined word fragments. ERAI styled-sentence
  translation still requires whole-cue review; spaces alone do not guarantee
  correct meaning when a model falls back to independent fragments.

- Arabic prefix line-break repair handles an Arabic comma/sentence terminator
  before the stranded conjunction, retaining punctuation and every line break.

- Hard script-only repair requests use a concise fresh-translation prompt,
  explicit project facts and matching approved terminology. Failed target text,
  unrelated glossary entries and adjacent cues are omitted on this repair path
  and natural style is used to reduce repetition of corrupted output. Normal and semantic-review prompts
  retain their configured context; strict output validation remains mandatory.

- Final script-leakage repair handoff retains the failed draft for diagnostic
  and mixed-review paths and supplies cue-specific approved glossary entries.
  Script-only model requests omit that draft as described above. Final
  validation rejects unresolved corruption rather than installing it.
- Strict non-Latin script QA catches short English clauses such as "I am ..."
  that previously slipped through the lowercase-word length heuristic; genuine
  standalone proper names and acronyms remain allowed.
- Protected-marker fallback honors the same optional emphasis cleanup as the
  initial request; removed italic spans no longer force independent translation
  of sentence fragments. Non-emphasis controls and cleanup-off behavior remain.
- Numeric QA describes digit/word differences as a value to verify, not a proven
  meaning change. Existing finding codes remain compatible.

- Preserve approved project facts, glossary and nearby source cues during
  semantic review, without carrying earlier generated translations into it.
- Detect missing approved terminology as a targeted review hint; legitimate
  inflection still requires review rather than blind replacement.
- Keep approved exact/context-matched translation memory out of optional AI
  rewriting; final validation remains mandatory.
- Recover damaged break-only cue requests by translating the full sentence
  and restoring line breaks at word boundaries instead of translating English
  sentence fragments independently.
- Repair narrow Arabic prefix/article splits at line breaks, including tatweel
  variants, and report restored ASS break defects in review exports.
- Show per-cue semantic-review progress. Season validation is still in progress;
  these changes do not establish unattended semantic accuracy.
- Detect accented Unicode Latin letters spliced into Arabic/other target-script
  words, including decomposed spellings; separated proper names remain allowed.

## 0.17.0 - local release candidate

- Reusable ordered correction presets with preview, apply, undo and portable JSON.
- Optional local dictionary spelling checks with explicit language selection,
  approved terminology exclusions and bounded, suggestion-only processing.
- Optional FTS5 translation-memory search index; older unindexed memories remain
  searchable without the previous newest-5000-entry cutoff.
- Language-aware word-form terminology suggestions, separate from exact reuse.
- See `docs/review-assistance.md` for limitations. Nothing is published or uploaded.

## 0.16.0 - local release candidate

- Preserve valid partial provider results and retry only invalid cue IDs.
- Case-sensitive, context-safe exact memory with safe legacy handling.
- Packed batch planning and optional whole-request token estimate guard.
- Bounded per-model parameter compatibility negotiation without model switching.
- Optional rolling summaries, unapproved term proposals and separately consented
  semantic reviewer/model with a resume-safe cue-pass budget.
- Preview-first bulk correction, selected/filtered scope, paging and undo;
  separate reviewed-copy saves, plus CLI/MCP preview/apply tools.
- Read-only fuzzy memory suggestions, explicitly separate from exact reuse.
- Ephemeral validated-batch draft preview in the GUI (not token streaming).
- Shared Windows diagnostic rotation and approved glossary loading fixes.
- Nothing is uploaded or published by this update. See engineering-upgrade.md
  for option limits and the recorded certification scope.

## 0.15.0 - release candidate

- Hardened checkpoint compatibility, concurrent scheduler recovery, provider response classification, and fallback/control boundaries.
- Added real context modes, speaker-aware translation payloads, deterministic numeric/bracket/dialogue/consistency QA, and honest mixed-provider usage provenance.
- Made legacy Fantasy/RPG terminology repair an explicit opt-in domain pack so general subtitles cannot receive genre-specific rewrites.
- Fixed literal placeholder loss, multi-line RTL punctuation, ASS inline-style review preservation, strict SRT/VTT timing recognition, and short-output batch promotion.
- Isolated and cleaned embedded subtitle extractions, bounded playback/review session retention, prevented FFmpeg pipe deadlocks, and enforced agent-exchange retention.
- Repaired menu-certification freshness checks, expanded GUI action/exposure contracts, added Agent API discoverability, and updated JavaScript CI coverage.
- Updated release dependency constraints for audited pip and cryptography versions.

All notable changes to Nyx AI Translator are recorded here. The project uses
semantic versioning once a version is published.

## 0.14.2 - release candidate

- Corrected RTL subtitle punctuation rendering in Playback Review: cue rows,
  the current-cue strip, editable text, and the plain-text player overlay now
  use an explicit RTL base direction for RTL-script content plus Unicode
  plaintext isolation instead of the invalid CSS declaration
  `direction: auto`.
- Stabilized actual ASS/SRT/VTT playback for RTL targets by adding a balanced
  renderer-only RLE/PDF boundary to each RTL visual line after translation.
  This preserves normal logical punctuation order, fixes mixed Arabic with
  Latin names or numbers in libass, adds no provider tokens, and keeps the
  controls out of checkpoints, translation memory, and retry prompts. Newer
  isolate controls were rejected because released libass builds can display
  them as visible square glyphs.
- Hid renderer-only bidi controls when generated subtitles are reopened, so
  providers, semantic QA, search, and review editors receive clean visible
  text; Playback Review reapplies balanced controls when an RTL cue is saved.

- Certified the embedded-subtitle pipeline across all 26 episodes of Kingdom
  Season 3 (9,266 cues), including exact timing/order/metadata/drawing checks,
  all-cue semantic review, RTL punctuation checks, and terminology auditing.
- Added optional RTL inline-emphasis cleanup for ASS/SSA and SRT/WebVTT while
  preserving line breaks and preventing Arabic prefix/suffix word damage.
- Hardened provider-response parsing for concatenated JSON, identical duplicate
  documents, retryable OpenRouter upstream HTTP 400 responses, truncated HTTP
  bodies, remote disconnects, connection resets, and TLS read failures.
- Made semantic review fail softly for retryable provider transport errors and
  ensured resumed jobs still execute final document QA when no base cues remain.
- Added static QA for Arabic clitics or bound suffixes stranded across subtitle
  line breaks and removed disposable emphasis placeholders before Arabic
  provider requests when RTL emphasis cleanup is enabled.
- Made stranded Arabic clitics and bound suffixes blocking final-QA failures,
  with targeted cue-only retries and a dedicated line-break morphology repair
  contract instead of silently accepting the warning.
- Fixed ASS `\\N`/`\\n` line-break controls being misclassified as Latin
  leakage in Arabic subtitles.
- Enforced exact placeholder and final ASS/inline control ordering so styled
  spans cannot be silently nested or reordered during translation or repair.
- Made unresolved script leakage a blocking QA failure in refined and pro
  workflows; affected cues receive a targeted last retry and failed output is
  kept separate from accepted subtitles.
- Added bounded, redacted provider error details and actionable recovery choices
  for HTTP 400 failures.
- Split transport retry accounting from validation splits, protected-segment
  fallbacks, semantic-review retries, and styled-span alignment work.
- Added translation-memory status reporting and a clear notice when proposed
  entries remain intentionally unavailable until approval.

## 0.14.1 - release candidate

- Added a Basic-mode concurrent-batch control. Nyx keeps batch boundaries
  stable, caps active workers to the number of real batches and the selected
  context mode, and continues to reduce concurrency after rate limits.
- Added local embedded-subtitle extraction to the provider-usage preflight, so
  media inputs can report cue, batch, request, and token estimates without
  contacting a translation provider.
- Added source-aware terminal-punctuation repair for Arabic, Persian, Hebrew,
  and Urdu provider output without injecting bidi control characters.
- Added a direct completed-translation handoff to Playback Review with the
  current media, original embedded tracks, and translated sidecar ready.
- Moved Review to the second navigation position, clarified its watch-and-edit
  purpose, added explicit subtitle-loading feedback, removed the outer nested
  editor scrollbar, and kept follow mode enabled after cue-click seeking.
- Enabled the default three-second top credit `Translated By Nyx Translator`
  and a non-rendered provenance marker. The credit is preserved in saved
  subtitles but omitted from the editable Review cue list.

## 0.14.0 - release candidate

- Added a local Playback Review workspace that opens media by native path,
  discovers embedded and matching sidecar subtitles, recommends but never hides
  tracks, and provides one tab per subtitle.
- Added authenticated byte-range streaming plus direct, lossless-remux, and
  cancellable H.264/AAC review-proxy routes without uploading a movie.
- Added synchronized cue following, bounded search and virtualization, cue-click
  seek, live text editing, per-track undo/redo, atomic draft recovery, and safe
  Save active/Save all reviewed copies.
- Added faithful offline ASS/SSA rendering through pinned JASSUB 1.8.8/libass,
  packaged Arabic fonts, lightweight SRT/VTT rendering, and existing Standard
  Nyx PGS/SUP OCR as an editable derived track.
- Added playback cache diagnostics/cleanup, English/Arabic/RTL/responsive help,
  renderer licensing/provenance, and clean-package coverage. Playback/review by
  itself makes no provider request and consumes no translation tokens.
- Fixed the JASSUB canvas wrapper anchoring so styled ASS/SSA subtitles remain
  aligned to the video instead of shifting and clipping beyond the right edge.

## 0.13.0 - release candidate

- Replaced the original Web GUI with the complete Cut Room interface while
  preserving Basic, Advanced, Expert, Providers, Jobs, Review, Features, and
  Diagnostics workflows.
- Added explicit Arabic agreement modes: contextual (default), masculine
  fallback, targeted review, and deep agreement analysis. These controls are
  shown only when translating to Arabic and are opt-in beyond the default.
- Added source-aware subtitle QA, scene-aware batching, selective semantic
  review, translation memory, glossary workflows, multi-target and bilingual
  output, durable folder jobs, pause/stop/resume, and recovery controls.
- Added native PGS/SUP parsing, rendering, and optional managed Tesseract OCR,
  including on-demand language-model provisioning.
- Added provider capability, health, certification, model-discovery, fallback,
  usage, token, and estimate reporting.
- Added agent-friendly machine JSON commands, durable jobs, an MCP stdio
  server, and agent-assisted translation for authenticated Codex/Hermes agents.
- Added privacy-safe diagnostics, support IDs, sanitized support bundles,
  credential redaction, secure credential storage, and release secret scanning.
- Hardened Windows x64/ARM64 one-click installation, isolated tools, repair,
  and uninstall behavior.

## Earlier milestones

Earlier pre-public milestones are retained in the private development archive.
They are not separate supported releases.
