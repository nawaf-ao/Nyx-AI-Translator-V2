# Advanced usage

[English overview](../README.md) · [العربية](README.ar.md) · [Web GUI guide](WEB_GUI_GUIDE.md) · [Command examples](../examples/COMMANDS.md)

Use [installation and upgrades](#install) for setup, [settings](#how-settings-apply) to check which defaults apply, and [recovery](#save-a-completed-translation-after-a-publication-failure) if a translated file could not be saved.

> **Before running commands**
> These examples are independent templates. Substitute paths to files you have permission to use. Run shell continuations in Bash. Translation commands send dialogue to the chosen service and can incur costs. Even Free is online. For a local preview use [an estimate](#choosing-a-local-estimate). Check the destination for each target, optional backups, glossary analysis and reviewers. Review [provider requirements and pricing limits](PROVIDER_STATUS.md) before starting. A new run or retry can repeat charges.

## Dialogue and names

**Dialogue layout.** Simple single-break ASS dialogue with a speaker can use sentence-first layout in prefixed and compound dialogue styles. This removes the break from the model input and restores layout locally. Complex or unidentified styles retain their original handling.

**Language prompts.** Model prompts use language names and tags, source context and your approved terms. SubNyx has retired the Arabic `fantasy-rpg` pack. Older jobs and scripts that select it get one warning per job. SubNyx ignores the setting and creates no glossary from it. To request a particular name or spelling, approve it in your project glossary.

**Proper names.** In model name modes, the prompt requests quotation marks for named places, groups, organizations and departments in Arabic, Persian, Urdu, Hebrew, Chinese, Japanese and Korean. SubNyx does not insert these marks or adjust wrapping for them.

**Name checks.** For English-to-Arabic subtitles, SubNyx may suggest checking a name when a word matches a speaker label elsewhere in the file. These notes appear in cue reports and the review CSV. They do not trigger a provider request. Approved glossary terms and explicit address conflicts still use the existing review rules.

**Copied English words.** English to Arabic QA flags standalone lowercase English words copied into Arabic dialogue. When the source is known and unmixed, cue reports and the review CSV carry this advisory. It adds no translation requests or edits. Existing checks for longer script leaks remain in effect.

**Translation preferences.** In Advanced settings → Style and wording, SubNyx asks compatible AI translators to write character names and nicknames in parentheses by default, like (Name), in every language. You can switch to quotes, wrap only approved names locally, or turn it off. The CLI equivalent is `--character-name-style off|quotes|parentheses|model-quotes|model-parentheses`. Automatic line direction is on by default for RTL ASS/SSA. Fresh installations remove safe inline emphasis, including italics. [Keep and Automatic](#inline-emphasis-in-dialogue) are separate choices. Use `--no-rtl-ass-auto-direction` to keep the source style encoding. New translations show `Translated by SubNyx` for three seconds. A contributor is optional for each job. Use a short plain name of up to 24 display columns and 96 UTF-8 bytes. The direct translation CLI accepts `--translator-note-text "Alex"` to add a contributor or `--translator-note off` to hide the visible cue for this run. Using a shipped credit label selects the brand alone. Earlier saved off and custom values are ignored for new exports.

If a previously entered custom label cannot be verified or is too long for the new contributor field, leave the checkpoint intact. Restore the matching backup and finish that job using the original version and its original settings.

Keep the pre-upgrade profile and checkpoints together for rollback. If the original translation settings cannot be verified, inspect the saved work before starting a new run. Repeating a translation may incur charges. Never import a newer checkpoint into an older installation and assume it will resume.

## How it works

SubNyx parses timing, placement and styling locally. The selected route can receive visible dialogue, cue IDs, protected tokens and bounded evidence such as nearby lines, speaker hints, approved terms, cast details or selected metadata. Reviewers may receive source and draft pairs. Read [how prompts use context](TRANSLATION_PROMPT.md) and [speaker labels and scene terminology](SOURCE_EVIDENCE.md).

Optional review reports contain local source and translation pairs, QA findings, usage and routing information. Keep them private. For support, use [diagnostics](DIAGNOSTICS_AND_SUPPORT.md). Busy storage can delay logging or leave extra backup files. Inspect the output itself before retrying.

## Structure-preserving translation

New SRT files contain ordinary timed cues. Players can detect the format automatically. SubNyx recognizes the exact default opening credit after a move to another machine. For legacy custom or disabled credits, SubNyx keeps up to 2,048 output hashes and credit types locally. This file contains no paths or dialogue. A changed file, a new profile or an evicted receipt can prevent automatic recognition. Check folder results before translating again.

ASS comments and WebVTT NOTE blocks remain supported. Reviewing an old SRT removes only the standalone SubNyx marker from the saved copy.

SubNyx checks cue IDs, timings, styles and complete subtitle text before saving. If a provider returns a partial answer, SubNyx keeps reliable cues and targets failed work. Unexplained file damage stops automatic repair. Inspect any `.failed` copy before retrying. Incompatible checkpoints are preserved, but starting fresh may cost additional requests.

Optional target reflow (`--reflow-target`) keeps existing line breaks and uses spaces or safe boundaries between CJK letters. A long number or unbroken word may still need manual layout. In bilingual ASS and SSA output, SubNyx sets direction per line and keeps hard spaces inside the line.

For Latin-script Arabic, use `ar-Latn`. SubNyx preserves the language instruction and structural checks, skips Arabic-script cleanup and automatic RTL formatting, and reports unsupported language detection as unevaluated. Shared writing systems alone do not establish copied text.

Refined and Best select cues using the active readability profile. Counting a separator between subtitle lines can raise the measured reading speed and add optional review requests. Repeated short replies may still appear in QA without triggering review on their own. Best leaves mixed groups of linked suggestions for your decision.

Selective review can correct a draft using the source while keeping numbers already written as words. Optional shortening keeps the longer draft if it detects lost information. These checks cannot confirm meaning. Use [Text Review](WEB_GUI_GUIDE.md#checking-a-translation-and-saving-corrections) to inspect the result and save a separate copy.

### How to check the saved file

Compare the source and target timing, positions, line breaks and visible text. See the [worked example](../README.md#how-a-subtitle-becomes-a-translation).

## Features

The local Web GUI is SubNyx's complete regular-user surface. Its **Help → All features** tab
is generated from the same registry that audits every public CLI flag and shows
whether a capability is available in the Web GUI, the deliberately small
terminal menu, the direct automation CLI, the automatic reliability engine, or
an internal mandatory policy. This prevents implemented features from becoming
invisible or being advertised on a surface that cannot use them.

- Interactive CLI for normal users.
- External subtitle translation: `.srt`, `.ass`, `.ssa`, `.vtt`, `.webvtt`.
- Identifier-safe embedded subtitle extraction with `ffprobe`, `mkvextract`, and FFmpeg fallback.
- Automatic track selection uses metadata and local samples for close scores. With an explicit source language, Auto prefers matching tracks. If none match, it uses untagged tracks and reports the assumed language. If all tracks have a different language label, Auto stops before extraction. Choose a track number if the language label is wrong.
- MP4/MOV `mov_text` is converted locally to timed SRT. TS and M2TS files are discoverable. Folder scans skip Blu-ray `BDMV/STREAM` clips and leave OCR and reviewed copies unselected.
- Optional native PGS/SUP OCR to a preserved source-language SRT, with no Docker or separate OCR application.
- Safe folder/batch mode with SQLite WAL manifests, resume, collision protection, and status buckets.
- Static HTML, JSON, job CSV, and per-cue review CSV reports. When reopening a review, SubNyx checks recorded cue text before reusing CSV warnings.
- Provider usage counts dispatched requests, including marker repairs and parameter corrections. Transport retries are counted separately. Check the [provider recovery and usage notes](PROVIDER_STATUS.md) for limits, partial usage and billing uncertainty.
- Offline estimates include known request splits and response schemas. Unknown fees stay unknown, including on local proxies. Usage summaries distinguish fee-free requests from missing prices. A single input/output price pair covers translation and review only when their provider, model and billing basis match.
- DeepL batches compatible dialogue. Set the Free or Pro endpoint in provider setup. The batched route has offline coverage only.
- Context-safe parallel chunk scheduling with stable ID merging and source-ordered checkpoints.
- Adaptive shared rate-limit control that applies global `Retry-After` cooldowns, reduces concurrent HTTP attempts, and restores capacity gradually after successful requests.
- OpenRouter sorting, provider order, fallback, model, and reasoning-effort controls.
- Recursive secret redaction across progress, errors, SQLite events, JSON, CSV, and HTML reports.
- Translate from/to any language supported by the selected provider.
- Provider capability registry, readiness checks, and live model discovery (`--provider-capabilities`, `--provider-health`, `--list-models`).
- Same-format SRT/ASS/VTT output, malformed-input preflight, and source-aware professional QA (`--qa-mode relaxed|normal|pro`).
- Scene/token-aware batching, missing-ID-only retries, opt-in fallback provenance, and pause/stop/resume controls.
- SQLite translation memory with proposed/approved/rejected entries and exact scene-local deduplication.
- Optional local glossary analysis (`--glossary-analysis local`) or opt-in LLM glossary proposals (`--glossary-analysis ai`); AI analysis records its additional request, tokens, time, and cost, while direct/free providers fail clearly because they cannot run an LLM analysis pass.
- Choose Fast, Balanced or Refined with `--quality`. Refined can revise flagged cues. Experimental Best (`--quality best`) and optional Full review (`--full-review`) request a separate paid OpenRouter review. Inspect the suggestions and accept or reject them in Review.
- Separate multi-target outputs (`--targets fr,ja`) and token-free bilingual composition (`--bilingual`).
- Localhost editable review UI with QA filters, TM/glossary approvals, and separate `.reviewed` output (`--review-ui`).
- In text review, check the source and translation examples when available. Confirm the target language and spelling before you approve a term. The decision updates the selected job glossary beside the translation. A numbered file requires explicit selection. If the files change in another window, reopen the pair. Pass the chosen file with `--glossary` in a later job to guide the model. To share terms across episodes, preview and confirm a separate Series memory import.
- Persistent, secret-free GUI defaults; scene-boundary sensitivity presets; and
  one optional folder for report/review artifacts while translated subtitles
  remain beside their source.
- Agent-friendly, versioned JSON commands and an optional local MCP stdio server
  with durable jobs, idempotency, typed recovery, bounded waits, and path-only
  artifacts.
- Agent-assisted translation through an active signed-in Codex, Hermes, or
  compatible agent subscription: the agent pulls bounded cue batches while SubNyx
  retains parsing, exact-ID validation, QA, retries, and subtitle rebuilding.

## Examples

Provider health and model discovery can contact the service. The next two subtitle commands can start paid translations. Run only the example you intend.

```powershell
subnyx --provider ai:openrouter --provider-health
subnyx --provider ai:openrouter --list-models
subnyx --subtitle episode.en.ass --from en --to ar --provider ai:openrouter --quality refined --translation-memory nyx-memory.sqlite --glossary-analysis local --review-csv
subnyx --subtitle episode.en.srt --from en --to ar --targets fr --provider ai:openrouter --bilingual
subnyx --review-ui episode.ar.srt --review-source episode.en.srt --review-csv episode.ar.review.csv --review-memory nyx-memory.sqlite
```

- ASS/SSA timing, placement and event fields stay local. Inline emphasis and RTL direction follow your selected settings.
- SRT preservation: cue numbers and timestamps are kept.
- VTT/WebVTT output stays VTT/WebVTT; headers, cue settings, notes, and identifiers are preserved.
- Same-folder output using language suffix naming, e.g. `Episode 01.ar.ass`.
- SubNyx-owned keyless Google and MyMemory clients for rough/testing translations with no API key.

## Requirements

Use CPython 3.11–3.13 and a virtual environment for manual installation. See [platform instructions and downloads](../README.md#install). For embedded media and playback, add FFmpeg and FFprobe. MKVToolNix provides optional `mkvextract`. Picture subtitles require the OCR extra, Tesseract and language data.

## Install

### Windows quick start

If you are on Windows, read [`WINDOWS_QUICK_START.md`](../WINDOWS_QUICK_START.md).

Recommended one-click path:

```text
1 - Install SubNyx.cmd
```

The installer uses an existing supported Python when available, otherwise it
downloads the matching official Python 3.12 x64 or ARM64 installer. It also downloads verified
portable FFmpeg and MKVToolNix builds into SubNyx's own isolated installation
folder. Winget, Docker and Node.js are optional. It then installs the
GUI/OCR runtime, verifies SubNyx, and creates shortcuts. Later, double-click
`2 - Open SubNyx Web GUI.cmd` or `3 - Open SubNyx CLI Menu.cmd`.

PowerShell alternative:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
$nyx = "$env:LOCALAPPDATA\Programs\Nyx-AI-Translator\runtime\Scripts\subnyx.exe"
& $nyx --version
& $nyx --check
```

The `run-windows.bat` launcher tries `py -3` first, then `python`, so it avoids the common Microsoft Store `python was not found` problem.

### Which download do I need?

- **Windows one-click:** download the full source ZIP, extract it, and double-click `1 - Install SubNyx.cmd`. The wheel is not the Windows installer.
- **Linux or macOS:** extract the same ZIP and install from its root into a virtual environment. To apply the release dependency constraints use `python -m pip install -c constraints/release.txt ".[gui,ocr,agent]"`.
- **Python packaging:** the `.whl` is the prebuilt Python package; the `.tar.gz` is the Python source distribution. Neither bundles Python or native media tools. Verify the download against the accompanying SHA-256 list.

### Manual install

Use CPython 3.11–3.13. For macOS, use a virtual environment rather than installing into the Homebrew interpreter itself (`python3.12 -m venv .venv`, then `source .venv/bin/activate`). Apple Silicon test coverage and the limits for Intel Macs and native playback are described in [Known limitations](../KNOWN_LIMITATIONS.md).

For development, use a current patch release (at least 3.11.5 on Python 3.11). The HTML test dependency requires it.

Install a supported Python before creating the environment.

- On Windows, use <https://www.python.org/downloads/windows/> or `winget install Python.Python.3.11`.
- On macOS, use <https://www.python.org/downloads/macos/> or `brew install python@3.12`.
- On Debian with a supported Python, run `sudo apt install python3 python3-venv`.

From the extracted ZIP, [create and activate your environment](../README.md#install). Run `python -m pip install --upgrade -c constraints/release.txt pip setuptools` to update its packaging tools. To install only the core CLI, use the following command.

```bash
python -m pip install -c constraints/release.txt .
```

This installs the `subnyx` command. For agent integration, use
`python -m pip install ".[agent]"`; for GUI, OCR, and agents together use
`python -m pip install ".[gui,ocr,agent]"`. For offline Argos support, use
`python -m pip install ".[argos]"`. The source launchers `python SubNyx.py`,
`python Nyx-AI-Translator.py` and `python -m nyx_ai_translator` remain compatible entry points.

### Upgrade an existing Python installation

For the 0.21.0 rename, see [SubNyx commands and profile compatibility](MIGRATION_V0.21.0.md). Keep your existing `nyx-ai-translator` installation identity.

1. Save settings and review edits in every open tab. In **Project cast list**, preview and apply changes to the intended project and wait for confirmation, or copy the text to a private file. **Copy standalone drafts before opening a project, stopping SubNyx or reloading.** Cancel a replacement prompt to keep editing. Closing the page can lose unsaved work.
2. Let jobs finish. If you need to interrupt one, choose **Stop** and wait for the worker to exit. A request already sent can still be billed. Stop the local GUI server with Ctrl+C in its launch window and close other SubNyx processes, including agent servers. Closing a browser tab alone leaves the server running.
3. Keep the previous installer or wheel. Privately back up the whole profile, including settings and job history, plus your project folders, custom storage, checkpoints, recovery files and subtitles. The default profile is `%APPDATA%\Nyx-AI-Translator` on Windows or `~/.config/nyx-ai-translator` on macOS and Linux (`$XDG_CONFIG_HOME/nyx-ai-translator` if configured). A settings export alone omits job history and credentials. System-stored keys stay in the operating system's credential vault, separate from the profile. Keep access to the original user account and vault. You may need to re-enter keys after a restore. Never export secrets.
4. For Windows Full, rerun the [one-click installer](../WINDOWS_QUICK_START.md) from the newly extracted source ZIP. For a manual install, activate the existing virtual environment and follow the wheel instructions below.

### Install or repair a local wheel

For a clean install, create a new environment with `python -m venv .venv`. Activate it with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` in Bash. A new environment can still use your existing SubNyx profile.

Check the wheel against the trusted SHA-256 list. From the wheel folder **outside the source tree**, run the same command for a fresh install or an upgrade from 0.20.1, 0.20.2, 0.20.3 or 0.20.4. Keep the extras you use, or omit the brackets and their contents for core only.

```bash
python -m pip install --upgrade "./nyx_ai_translator-0.22.0-py3-none-any.whl[gui,ocr,agent]"
```

**Same-version repair only.** A successful pip command can leave an older build of the same version installed. If the required dependencies are already present, replace the package explicitly using the verified wheel.

```bash
python -m pip install --force-reinstall --no-deps ./nyx_ai_translator-0.22.0-py3-none-any.whl
```

After installing or repairing the wheel, check dependencies, version and location. Both the CLI and Python should report 0.22.0. The import path should be inside the intended environment. If installation was interrupted or dependencies fail validation, reinstall with the required extras in a fresh environment and check again.

```bash
python -m pip check
subnyx --version
python -c "from nyx_ai_translator import core; print(core.VERSION, core.__file__)"
```

### Restart and verify

Start `subnyx-gui` if you installed the GUI, or use the Windows shortcut if the installer has not already opened SubNyx. Use the newly printed local address, which may use a different port. After saving or copying drafts, reload an existing tab at that address normally. If controls or labels still look outdated, force a reload or open the new address in a private window. Verify that the GUI reports 0.22.0 before submitting work.

Wait for settings to load. Check your saved translator, target, formatting and project cast. Review **Jobs** and provider usage before resuming interrupted work. **Retry** on a selective retry job stays within the previous selection. For other files, wait for the controls to become available, select those failures and choose **Retry selected failures**. Waiting alone sends nothing.

### Roll back safely

Before using 0.20.4, [check the older reader’s limits](MIGRATION_V0.21.0.md#before-a-rollback). Keep overwrite off and exclude completed translations from the next batch.

Save new work, stop SubNyx as above and set aside the current profile and changed projects. Restore copies of the matching pre-upgrade backups to their original locations. Use the previous trusted wheel in a separate environment, or reinstall the previous Windows Full build from its original ZIP. Verify the old version, settings, projects and job history before resuming. Keep both sets of files until you have reconciled newer work. An older build may be unable to read data written by a newer one.

## Native media tools

For embedded subtitles, install FFmpeg:

### Windows

```powershell
winget install Gyan.FFmpeg
winget install MoritzBunkus.MKVToolNix
```

### macOS

```bash
brew install ffmpeg mkvtoolnix tesseract
```

### Ubuntu/Debian

```bash
sudo apt update
sudo apt install ffmpeg mkvtoolnix tesseract-ocr tesseract-ocr-eng
```

MKVToolNix is optional but recommended. SubNyx uses `mkvextract` when the subtitle inventories match by count, codec and language with unambiguous track identities. Otherwise FFmpeg extracts by global stream index. Tesseract is required only for image-based subtitles. SubNyx reuses native language models installed by Homebrew or the Linux package manager; when the selected image language is missing, Standard OCR can download SubNyx's pinned, checksum-verified model after the user approves it.

## Check requirements

```bash
subnyx --check
```

## AI agent integration

Use the [local inspection and estimate walkthrough](AGENT_INTEGRATION.md) for CLI and MCP examples, schemas, permissions, idempotency and recovery. The optional [skill](../agent-skills/nyx-translate-subtitles/SKILL.md) is also available in the source ZIP.

Projects support [reusable cast sheets and approved terminology](PROJECT_CAST.md). Glossary selection follows the language pair and any approved cue range. Check the estimate for skipped entries before starting a job.

When another SubNyx process under the same user profile is editing a project, you may see “project is busy”. Wait for the edit to finish, reload the project and retry your change. Choosing a comparison winner as the project default clears the previous model override if the provider changes.

## Interactive use

```bash
subnyx
```

All examples below also work by replacing `python SubNyx.py` with
`subnyx`. See [`examples/COMMANDS.md`](../examples/COMMANDS.md) for concise
copy/paste examples and [`docs/MIGRATION_V0.3.1.md`](MIGRATION_V0.3.1.md)
for compatibility details.

Menu:

```text
[1] Embedded subtitle inside video
[2] External text subtitle (SRT / ASS / SSA / VTT)
[3] External image subtitle (Blu-ray PGS / SUP)
[4] Settings / Providers / Models
[5] Check requirements
[6] Diagnostics and support
[7] Exit
```

### How settings apply

For new GUI and agent jobs, an explicit choice wins over the project. A saved project keeps its recorded values, including Normal checks and Smart context on older Fast projects. Applying settings or a project loads choices into the workspace for inspection before submission. Changing quality updates controls you have not edited. Provider capabilities and safety limits still apply.

| Setting | Behavior |
| --- | --- |
| Provider and model | A model override belongs to its provider. Switching providers loads that provider’s configuration. In Settings, clearing a populated model removes the saved override. Some providers require a model. The terminal menu asks you to choose a provider. |
| Languages | The GUI starts with saved languages. The menu offers the saved target on Enter. The direct machine CLI still requires a target for subtitle translation. |
| Quality, token budget, context and checks | Omitted controls use Fast (1500, None, Relaxed), Balanced (900, Smart, Normal), or Refined and Best (600, Smart, Professional). With rolling summaries, omitted context defaults to Smart in the GUI and agent. An explicit batch size wins even when it equals 900. Best can incur additional review costs. |
| Workers and batching | The saved batch size is a GUI startup preference. When it differs from the preset, Quality shows both the size SubNyx will submit and the preset size. The direct CLI uses the preset unless you pass `--batch-tokens`. The scheduler limits parallel batches by context, metadata, provider and available work. |
| Character names and RTL | GUI and agent name style `auto` inherits the saved choice. CLI `--character-name-style auto` explicitly selects automatic formatting. Saved ASS direction initializes the GUI checkbox and applies to the direct CLI unless overridden. Agent jobs can send `rtl_ass_auto_direction` explicitly and default to true. |
| Credit, overwrite and reports | The opening line is fixed. Only the translation CLI can hide it for one run. GUI startup choices for overwrite and reports do not grant automation permission to overwrite files. Explicit report choices take precedence over project report settings. |
| OCR and review | Download and runtime installation have separate permissions. Project defaults cannot grant either or authorize a separate reviewer. Check consent again after applying settings or a project. |

For example, on routes using these controls, a non-project Fast agent request with no overrides
or rolling summary previously used 900 tokens, Smart context and Normal checks. It now uses
1500 tokens, None and Relaxed. This can change the number and cost of requests. Explicit
choices take precedence over project defaults. Stored project context and QA choices take
precedence over presets, even when you change quality. GUI batch size is shown before submission.
To continue an older run, enter its original values explicitly.

When resuming, check the estimate for a checkpoint warning. A changed effective request can require new paid work. SubNyx preserves incompatible progress separately. Use the original controls to resume the original work.

In [Review](WEB_GUI_GUIDE.md#review), compare reading speed, longest line and line count with
the selected limits. Choose **Style and readability** to find flagged lines. Changing the
interface language keeps typed corrections local. The [interface language selector](WEB_GUI_GUIDE.md#interface-language)
offers English, Arabic, Persian (Farsi), Indonesian, French, Vietnamese, Brazilian Portuguese,
Danish, Spanish and Italian. The interface choice is separate from the source and target languages.

## External subtitle example

```bash
python SubNyx.py --subtitle "Episode 01.en.srt" --from en --to ar --provider free
```

Output:

```text
Episode 01.ar.srt
```

## Embedded subtitle example

First check tracks interactively:

```bash
python SubNyx.py
```

For a single video, omitting `--track` allows SubNyx to start translation when the track choice is clear. **This can incur provider charges.** Preview with `--estimate-only` first. If tracks are too close to call, specify a zero-based position such as `--track 0`. The estimator can still recommend a track in a close race.

Use `--track auto` to accept the automatic choice even when tracks are close:

```bash
python SubNyx.py --video "Episode 01.mkv" --track auto --subtitle-lang eng,en,und --from en --to ar --provider free
```

Or use a numeric subtitle-list position:

```bash
python SubNyx.py --video "Episode 01.mkv" --track 0 --from en --to ar --provider free
```

Output:

```text
Episode 01.ar.ass
```

SubNyx prints the selected track, score, confidence, and identifiers. In the interactive embedded menu, selecting a PGS image track now opens the Standard SubNyx OCR setup directly: confirm OCR, identify the visible language, approve any missing component downloads, and continue into the normal provider menu. CLI users can enable the same path with `--ocr`. Standard SubNyx supports PGS/SUP first; DVD/VobSub remains deferred.

## Optional native PGS OCR

Install the lightweight image extra, then explicitly identify the language printed in the image subtitle:

```powershell
python -m pip install ".[ocr]"
python -m nyx_ai_translator --video "Movie.mkv" --track auto --ocr --ocr-language English --from auto --to ar --provider free
```

For embedded PGS or an external SUP, SubNyx decodes the images locally and runs Tesseract. Translation reads a private working subtitle and saves the result beside the original, for example `Movie.ar.srt`. The original movie is never changed. OCR and translation are cached separately, so switching from Free to OpenRouter does not repeat recognition.

If you keep the OCR subtitle, SubNyx reuses an identical `Movie.ocr.en.srt` or saves a numbered copy such as `Movie.ocr.en.2.srt` to preserve edits. Turning retention off leaves existing copies alone. With `--resume`, SUP and embedded tracks keep checkpoints under `.nyx-progress` beside the SUP or video unless you choose another checkpoint folder.

After an interruption on a paid route, check provider usage before choosing **Retry**. SubNyx skips finished folder entries and verifies saved targets before reuse. Requests without saved results may be billed again. When resuming a compatible checkpoint, at most one in-flight first-pass batch per worker can be billed again. Smart and Full use one worker per subtitle. With checkpoints off, an unfinished target can require translation from the beginning. Startup recovery sends no translation requests. **Run again** starts a separate execution and still respects the output policy.

For a folder resume, keep the same manifest, source folder, selection, languages, track preferences, output policy and translation settings. You can change worker counts and report selection. Editing or moving finished subtitles does not block the remaining files. Retry totals include previously completed work. If SubNyx cannot verify the remaining inputs or provider route, inspect the saved subtitles and start a new job for only the remaining files.

**If a save was interrupted**, check the output folder for numbered files and any `*.recovery` files. Ordinary Stop lets a completed save finish. Stop now revokes the worker, so a recovery copy can remain. A crash between saving a file and recording its location can leave a file missing from history. SubNyx never guesses which unrecorded copy belongs to the job. Keep a good subtitle even if an optional review or report failed.

If a job shows **Invalid saved options**, inspect available files and start a new translation with settings you choose. SubNyx keeps these entries read-only. Abandoned invalid records share the 90-day and 2,000-entry history limits with terminal jobs. Removing history leaves your files in place.

With `--resume` each target has its own checkpoint for the same input. You can share one `--checkpoint-dir` across targets. SubNyx reads a compatible older input-only checkpoint when the target has no state yet and leaves the old file intact.

Changing report options, artifact location, overwrite preferences or bilingual layout can reuse compatible primary translations. SubNyx still checks output permissions, existing files and the saved job's settings. When a completed output is already present, folder policies still apply. To recognize a bilingual result, SubNyx checks its source lines against the external subtitle and tests the target lines together. With bilingual output on, even `any-valid` requires paired text. A new folder run can translate videos or image subtitles again because the scan cannot verify the original track and layout. Check the preview and deselect finished inputs to avoid paying again.

If an optional review runs out of quota or its reply is lost, SubNyx stops further provider work for that translation. It saves the result with a **review incomplete** warning only when the whole file passes local checks. An authentication failure stops the original run. With compatible progress, a later resume can recover the validated translation locally. A single-file CLI `--resume` may retry a definitively rejected review within the remaining review budget. Use `--resume --estimate-only` first to preview this without sending anything. An unconfirmed delivery is never retried automatically from its saved reservation.

A conflicting checkpoint, an older unverified record with spent review attempts or an unreadable review history can block reuse even when another file looks compatible. Preserve the files and check provider activity. **Run again** deliberately starts new work. If a write fails, leave the previous progress file intact. A crash can leave temporary data. No restart can reliably account for a request that was never recorded, including when progress was off.

If SubNyx stops a resume because an older job used a different translation policy, it keeps the saved work. Check the existing subtitles and provider usage first. A new translation without `--resume` or `--resume-run` can incur charges again. Compatible progress and approved translation memory remain available.

To recover playback edits, reopen the same media and subtitle track. Choose a draft if several match. Settings → Data can remove verified temporary files left by interrupted work. Drafts, retained OCR copies, translation recovery files and checkpoints stay protected.

In the Web GUI, the workspace download checkbox controls missing OCR files.
To install a missing Windows reader, enable **Allow pinned Windows OCR runtime installation**
in Settings and save defaults. With downloads off, SubNyx can still install from a
verified cached installer and extractor. An existing reader needs no installation
permission. Each missing language model needs download permission.

Tesseract is resolved from a SubNyx-managed component or an existing native installation. The Windows Full installer downloads pinned, checksum-verified Tesseract and 7-Zip packages plus the verified default English OCR model, then uses Windows' built-in archive support to extract a portable runtime directly into SubNyx without administrator privileges. Windows 11 ARM64 runs the x64 Tesseract runtime through built-in Windows emulation. SubNyx retries only transient Windows access-denied, sharing, and lock errors while detecting, finalizing, and cleaning the runtime. The extracted payload is copied into a fresh staging directory before finalization so installed files inherit the current user's SubNyx permissions rather than temporary extractor ACLs. Other missing language models are downloaded from an immutable official `tessdata_best` revision and checksum-verified after the user enables OCR component downloads. Use `--ocr-no-download` to prevent OCR downloads. Use `--ocr-components-dir` to select an existing component cache. Check translation, backup and review services separately for an offline run. Manual/custom Windows installations can add `--ocr-install-runtime`; Linux/macOS use their normal system Tesseract package.

SubNyx checks PGS dimensions, decoder state and timing before recognition. SUP inputs are limited to 256 MiB, 500,000 segments and 50,000 display sets. A canvas or object may contain up to 16,777,216 pixels. If SubNyx reports a limit, select a smaller track or a text subtitle. If the last image lacks an end time, correct the source timing before translation. SubNyx never guesses a duration.

Choose the language drawn in the images. Auto uses supported embedded language tags only. For an external SUP, specify the language explicitly. SubNyx reuses identical cropped images within a run, keeps each occurrence's timing and skips fully transparent images before numbering the SRT. Undefined palette colors are drawn transparent and flagged. Recognition continues if any text pixels remain visible. If the composition is blank and uses an undefined color, SubNyx stops instead of assuming a fade. Clipped objects are flagged. Wholly off-screen dialogue needs manual review. Structural corruption or an unsupported limit stops the track.

If only some images are readable, a local estimate covers the recognized dialogue and omits the total price. Translation stops before sending text. With **Keep OCR intermediate** (`--keep-ocr-intermediate`), open the reported `*.ocr.<language>.review.srt`, fill the empty timed cues and select the corrected SRT directly. A collision can add a number before `.srt`. If the last image has no end time, add the reported final presentation manually with the correct timing and text. Without retention, enable it and rerun to get a copy. For timeouts, retry with a longer cue timeout. If nothing was readable, check the track and language and retry.

SubNyx checks the OCR cache key and compares the UTF-8 subtitle with its cue metadata before reuse. Missing, incompatible or damaged pairs trigger fresh local recognition. SubNyx leaves occupied entries alone, so recognition may repeat. To clear verified entries, use **Settings → Data** where available. This also removes other reusable recognition results in that cache.

For custom OCR storage, choose a dedicated folder. The cache key leaves older entries untouched and allows a fresh result alongside them. Verified current entries can also be read from the previous directory layout. Partial entries keep their review status. Runs with timeouts or failed engine attempts are never cached. Cache entries over 16 MiB of metadata or 8 MiB of SRT are skipped with a warning. SubNyx writes new cache and installer downloads under `.nyx-ocr-v1` when it can verify the location. Settings → Data can clean registered files there and verified default storage after confirmation. SubNyx leaves existing custom folders, installed runtimes and language models alone.

If SubNyx cannot register the folder (for example, Downloads, a redirected folder or a location overlapping protected data), it cannot download a missing runtime installer or extractor there. After a profile reset or a move to another PC, compatible cache entries remain readable, but SubNyx needs local ownership records to save new entries or clean up. Choose the default location or a new dedicated local folder to resume downloads and writes.

If cleanup is blocked, close active jobs and inspect the location shown in Settings. A lone cache file or `.part` file without a matching creation record stays protected. Never infer ownership from its name. If an existing runtime prevents installation, inspect the folder or choose a new dedicated location.

In a mixed folder, review the count of unverified files SubNyx will keep.
A changed inventory requires a fresh confirmation. Jobs wait up to 30 seconds
per lock held by cleanup. If another job is recognizing the same subtitles,
downloading components or installing the runtime, SubNyx waits for the result
and checks whether it can be reused. You can stop a waiting job.
Keep partial writes for manual inspection when creation evidence is incomplete.

## Folder mode and review reports

With `--folder`, `--report-json` writes JSON and a jobs CSV. The human CLI's
`--review-html` adds an HTML review and includes both files. Leave both flags
off to skip optional reports. Folder usage remains in the manifest. A single-file
run warns on stderr and writes no folder report. Folder preflight failures
after run creation are recorded as aborted.

Even with `--overwrite`, SubNyx preserves the source subtitle. If the output would
replace it, SubNyx saves the translation under the next free numbered name, such
as `episode.ar.2.srt`, and reports that path. Choose a separate destination for
`--review-csv`. Give explicit CSV, folder report and export paths new filenames.
SubNyx refuses occupied destinations, including when resuming a folder run.
For multiple targets, let SubNyx generate the companion names or run each
target separately with its own explicit filenames.

`--overwrite` applies to the translated subtitle. SubNyx refuses to replace
an unrelated symbolic link, redirected entry or file with multiple hard
links. Omit `--overwrite` to keep it and use a free numbered name.

Generated review CSVs, proposed glossaries and reports each take their own
free name. Check the job's recorded paths, since their numbers can differ.
If a companion fails, keep the saved subtitle at the reported path. You
do not need to pay for another translation to recover that subtitle.
A completed report can survive an interruption before job history records
its path. Check the chosen artifacts folder or `.nyx-runs` manually and
keep the reports you need. Clearing history leaves published files in place.

On Windows drives without hard links, SubNyx can move a complete staged file
to a free name in the same directory. It checks the original open handle
when a rename changes the file ID, as observed on StableBit DrivePool. On
Windows with Python 3.12 or later, SubNyx also uses matching timestamp queries
for the open handle and the destination path.

### Save a completed translation after a publication failure

Check the output folder first. If SubNyx finished translating but could not save, **avoid Retry** while a completed copy may exist. Retry can send dialogue again and incur charges. The failure receipt shows the available usage even when saving failed. A missing cost means the price is unknown.

In the same SubNyx profile, list verified copies for the original input. For an embedded track, use the original video's path. For a folder run, use the individual source file.

```powershell
subnyx --list-recovery "D:\Shows\episode.mkv"
subnyx --save-recovered "D:\Shows\episode.mkv" --operation "ID_FROM_LIST" --output "D:\Subtitles\episode.ar.ass"
```

In the web GUI, open **Jobs**, expand a failed single-file job and choose **Find recovered copies**. Select the matching operation, optionally enter a full destination path, then choose **Save recovered copy**. This keeps the original failure in history. **Retry** can send new billable requests. For a folder run, use the CLI with each input.

If a job was interrupted before SubNyx recorded the failure, the Jobs page may have no recovery action. Use the CLI to look for a verified copy. Older records for the same input can belong to different jobs. Select the operation explicitly.

If SubNyx could not verify recovery, keep any `.pending` and `.recovery` files. Restore access to the output folder and check for verified copies again before translating. An empty list means SubNyx could not verify a match. It does not prove the files are gone.

Choose the matching operation and language, and use its original subtitle extension in an existing folder. SubNyx checks the saved subtitle's size and SHA-256. It makes no translation requests, leaves the recovery data intact, and preserves existing files. It reports an identical copy as already saved or picks a numbered name if the requested name has different contents. Check the returned path. The original video, track and input bytes cannot be verified from an older recovery record. Check the episode and timing before using the copy.

An empty list can mean an active job, unavailable source, missing record, failed validation or damaged data. Keep the original files. If the error gives a recovery location, inspect the file there or in the profile's `recovery` folder. For manual recovery, verify the size and hash against the matching record when available and copy the file to a new subtitle name. Keep `.failed` in the name for failed validation. Never assume an unverified `.pending` file is complete. If SubNyx could not retain any completed copy it reports that separately. Settings → Data protects recovery files and records from generic cleanup.

### Inline emphasis in dialogue

In **Advanced settings → Style and wording**, choose how to handle bold, italics, underline and strikethrough inside dialogue.

- **Remove** is the default for a fresh setup. SubNyx removes safe inline emphasis locally before translation.
- **Keep** uses the existing formatting workflow. Previously saved `off` preferences appear as Keep, including defaults saved by older versions.
- **Automatic** checks the target script and removes risky emphasis, including markup inside words or joined characters. Safe whole words in Latin script can retain emphasis.

The choice persists across quality, Smart context and interface language changes. Fonts, positions, timing, base styles and special effects remain protected. Unsafe combinations stay intact.

The CLI accepts `--rtl-inline-style-cleanup remove`, `keep` or `automatic`. The older `emphasis` option retains its Arabic-only behavior. Changing settings can make previous progress incompatible. Check the estimate and any resume notices before starting a paid job.

Review reports can flag a possible missing space across inline emphasis. Check the phrase in context. Attached prefixes and suffixes can be intentional. The warning never changes the text or starts another provider request.

Translated and reviewed subtitles use UTF-8 with a BOM and the predominant
source line ending. If two endings occur equally often, the first wins.
SubNyx preserves whether the source ended with a newline.

### Folder commands

```bash
python SubNyx.py --folder "Season 01" --recursive --track auto --from en --to ar \
  --provider openrouter --skip-existing --resume --run-dir ".nyx-run" \
  --review-csv --review-html --translator-note on
```

Folder jobs always save to a free name. The default is `--overwrite-policy never`. For compatibility, `--overwrite-policy always` requests another translation unless skipping is enabled. It cannot replace a file. For example, a second Arabic output can be saved as `Episode.ar.2.srt`. It records progress in SQLite. With the report options shown above, expect these outputs.

- One translated sidecar per completed input
- Per-cue review CSV files
- A self-contained RTL-aware HTML review
- A JSON evidence report and job-summary CSV
- Explicit `completed`, `skipped-existing`, `needs-ocr`, and `failed` statuses.

Resume a previously interrupted folder run using the run ID printed at startup:

```bash
python SubNyx.py --folder "Season 01" --recursive --track auto --from en --to ar --provider openrouter \
  --run-dir ".nyx-run" --resume-run RUN_ID --resume --review-csv --review-html --translator-note on
```

## Provider, estimate, and speed controls

Estimate an external subtitle without contacting a provider or writing a translation:

```bash
python SubNyx.py --subtitle episode.en.srt --to ar --provider openrouter \
  --estimate-only --price-input-per-million 0.15 --price-output-per-million 0.60
```

The CLI rejects folder runs with either estimate flag. Use the Web GUI folder preview instead. For folder progress, use `--run-dir` with `--resume`. Folder mode rejects `--checkpoint-dir`. Use it only for single files. Folder runs warn when given `--overwrite` and use `--overwrite-policy` while preserving existing files.

Use `--estimate-only` with one `--subtitle` or `--video` input. It rejects folders
and separate actions such as provider checks. `--estimate-cost` prints the estimate
and then continues with translation. In the Web GUI, **Estimate cost** previews
the selected folder files locally. Videos and image subtitles use local extraction
or OCR for a single-file preview. External text subtitles support saved estimate
reports. Neither preview nor saved estimates request a translation.

SubNyx reads external subtitles using the selected encoding. Auto checks Unicode
and common legacy encodings. If the reading is uncertain, compare the local
previews and choose the encoding before translation. The CLI accepts
`--input-encoding`, for example `cp1251` or `shift_jis`. Extracted tracks are
detected independently. A choice for this run can resolve an uncertain track.
For folders, the encoding choice applies only to uncertain files.
SubNyx always reads its OCR subtitles as UTF-8. SubNyx removes working files after
parsing when possible. The local OCR cache can retain recognized text for a
later translation. Saved estimate reports omit dialogue previews and use a
numbered name if a report already exists.

### Choosing a local estimate

| Interface | Supported input | Result |
|---|---|---|
| Human CLI `--estimate-only` | One `--subtitle` for SRT, ASS, SSA, VTT/WebVTT or SUP, or one `--video` for a selected embedded track | Prints an estimate and exits. Add `--resume` to check saved progress. Folder runs and setup actions are excluded. |
| Web GUI preview | One file, or selected files inside a folder | Counts text locally. A folder lists pending media separately. Open a single video or SUP for explicit extraction or OCR. |
| GUI **Only estimate the cost, don't translate** → **Estimate cost** | One external text subtitle | Saves a report. A folder, video or SUP uses preview instead. |
| Agent `estimate` or MCP `nyx_estimate_translation` | One external subtitle or one video, with track and OCR options where needed | Returns local counts. No saved translation job. |
| GUI jobs API, agent `start` or MCP `nyx_start_translation` with `estimate_only: true` | One existing external text subtitle in auto or subtitle mode, cost estimation enabled | Saves an estimate. Folder selection, resume, video and SUP are refused. |

Use `estimate` for a synchronous agent request. `translate` rejects `estimate_only: true`.
`--estimate-cost` alone continues into translation and can incur charges.
Estimates include a content-free `privacy_receipt` for the first target and
`target_receipts` for multiple targets. The Web GUI shows combined token totals.
Machine estimates retain first-target counts and report combined token and
priced cost totals separately. Target profiles, terminology and reuse can differ.
Open **Transfer details** to check the planned destinations and evidence.
The CLI reports Best and Full review usage separately, then includes new
review calls once in the final usage summary. Totals include only reported
tokens and costs. An unknown review cost can leave a partial subtotal.
The preview counts prepared requests. A finished job’s **Fixed-rule estimate
vs actual** compares a rough allowance for the remaining cues with translation
and repairs. Separate AI glossary and Best or Full review calls count toward
the final usage total only. The comparison can differ from
the preview, especially with context, review or retries.

First-pass counts exclude approved memory matches, compatible resumed work
and duplicate cues. Their text may still appear in neighboring context,
AI glossary analysis, draft shortening or bilingual review. Best review can
select cues after translation. Full review can send every eligible source
and draft pair to OpenRouter. Repairs, retries, alignment, future context,
provider batching and final usage depend on the responses.

Local estimates are approximate. Folder previews omit the cost of pending
extraction and OCR. OCR needs an identified language for external SUP and
can fetch missing components if permitted. Disable downloads to stay offline.
The download checkbox cannot grant permission to install a missing reader.

Saved reports use `episode.en.nyx-estimate.json` beside the input or in
`artifact_directory`, then `episode.en.nyx-estimate.2.json` and so on.
Use the returned path. Choose another folder if safe publication is unavailable.

Use OpenRouter routing controls:

```bash
python SubNyx.py --subtitle episode.en.srt --from en --to ar \
  --provider openrouter --model openai/gpt-6-luna --openrouter-sort price \
  --openrouter-no-fallbacks --reasoning-effort none
```

Parallelize independent chunks while preserving subtitle ID order:

```bash
python SubNyx.py --folder "Season 01" --track auto --from en --to ar \
  --provider openrouter --parallel 3 --request-interval 0.5 --context-memory none \
  --run-dir ".nyx-run" --review-csv --review-html
```

Safety caps are applied automatically: no-context mode allows up to 4 workers, nearby context up to 2, and smart/full evolving context remains sequential. Free translation is sequential unless parallelism is explicitly requested. Parallel requests can reduce wall time but repeat prompt overhead, so they may use more tokens and cost more.

When concurrent OpenRouter/OpenAI-compatible requests receive HTTP 429 responses, SubNyx applies the provider's `Retry-After` delay as a shared cooldown, reduces the live request gate approximately by half, and restores one slot only after several successful requests. JSON, HTML, and job CSV reports include the initial, minimum, and final limits plus rate-limit, reduction, recovery, and cooldown totals.

## Bilingual review evidence

New review packets (version 4) include visible source dialogue, nearby
dialogue and the protected draft. Depending on the cue, they can also
include a bounded speaker label, listener evidence and approved terms.
ASS comments, overrides, karaoke timing and drawing events stay local.
In ASS and SSA, `<i>` is literal text and `\h` becomes a space. In SRT and
WebVTT, italic tags are formatting and backslashes remain literal.

A suggested change must quote a continuous passage from its own visible
source cue. SubNyx keeps the original span locally for inspection. Existing
version 1–3 receipts can still be checked locally. If a Best or Full review
response cannot be verified, check the review ledger before requesting
another review.

### Terminal settings and job recovery

Saving a menu preference keeps the backup list on disk. CLI translations still require explicit `--fallback-provider` choices for that run. A one-time reviewer consent flag stays with the current command.

Jobs searches input paths and stored messages literally, including percent and underscore. The stored message may differ from the translated text on screen. A count of cues being checked for optional review includes candidates that may already have a saved outcome. Check request counts in the report before drawing conclusions about usage.

## Provider configuration

**OpenRouter** uses GPT‑6 Luna (`openai/gpt-6-luna`) by default. You can save another model in Providers or override it for one job. Automatic bilingual review also starts with your configured OpenRouter model. Free is the initial provider. Select OpenRouter explicitly to use it.

In the interactive menu, closing the input stream exits normally. Ctrl+C exits with status 130. An unanswered prompt does not accept its default.

To open settings, start the interactive menu.

```bash
python SubNyx.py
```

Then choose:

```text
[4] Settings / Providers / Models
```

The provider menus are grouped into Free online, AI/premium, and Local/offline
routes and show a readiness label before translation. Settings can also change
the default quality mode. For OpenRouter, Gemini, OpenAI,
Ollama, and custom OpenAI-compatible endpoints, model discovery is available
from the menu. Models are shown 10 at a time with next/previous/search/manual
controls; OpenRouter starts with the service's most-popular-this-week order.

Config is stored at:

- Windows: `%APPDATA%\Nyx-AI-Translator\config.json`
- macOS/Linux: `~/.config/nyx-ai-translator/config.json`

Environment variables override config:

```text
OPENROUTER_API_KEY
OPENROUTER_MODEL
OPENAI_API_KEY
OPENAI_MODEL
GEMINI_API_KEY
GEMINI_MODEL
DEEPL_API_KEY
GOOGLE_TRANSLATE_API_KEY
AZURE_TRANSLATOR_KEY
AZURE_TRANSLATOR_ENDPOINT
AZURE_TRANSLATOR_REGION
LIBRETRANSLATE_URL
LIBRETRANSLATE_API_KEY
OLLAMA_BASE_URL
OLLAMA_MODEL
ARGOS_URL
NYX_TRANSLATOR_PROVIDER
NYX_TRANSLATOR_MODEL
```

## Provider notes

The default `free` route uses an unofficial Google endpoint, which may change or throttle requests. Check both the service and any fallback before sending.

The interactive provider picker is grouped into **Free online**, **AI / premium**, and **Local / offline** categories. The keyless Google and MyMemory choices are contacted directly by SubNyx and require no extra translation package.

- `openrouter`, `openai` and `gemini` use API credentials.
- `ollama` and `custom_openai` use configured servers. Verify who operates them.
- `deepl`, `google_cloud` and `azure` are direct translation APIs. They accept different settings from prompt-based models.
- `auto` uses the configured default only. If that provider fails, SubNyx stops instead of searching for another provider. Choose a concrete default in Settings.

On upgrade, a saved Automatic or blank default becomes Free online if that route is enabled. This was the first service Automatic tried. SubNyx warns before saving the change. Previously ignored backup lists are cleared on save so they cannot start sending text after an upgrade. If Free is disabled, choose a translator in Settings.

The `free` route uses unofficial Google Translate. With a known source language it may also send a cue to MyMemory if Google fails or leaves text untranslated. A local translator can still have an online reviewer or an explicitly selected online backup. The privacy receipt includes these destinations and OpenRouter for Best or Full review.

SubNyx can send ordinary speaker names and short roles from ASS Name/Actor or
WebVTT voice labels as context. It omits labels longer than 64 characters,
markup, unsafe controls, obvious notes, URLs and email addresses from
speaker hints. SubNyx keeps spelling joiners and removes directional marks
(LRM, RLM and ALM) from these hints. Original subtitle fields stay intact. A private value that
looks like a name can still pass the filter. Remove such values before using
an external service.

Environment overrides apply to the current process. Ordinary saves and settings exports keep the underlying configuration. Settings imports cannot change a provider endpoint while retaining an existing credential.

The provider manager shows the effective server origin and where the endpoint and key came from. SubNyx asks for confirmation when an existing key would go to a changed endpoint. You can supply a replacement instead. Clearing removes saved and session keys even on systems without a vault. SubNyx verifies removal from an available vault and refreshes both settings files. The next save resumes normal backup rotation. An environment key remains active until you remove it from the process environment.

Choose backup providers explicitly for each job. A queued job, retry or resumed folder run stops if its authorized provider, model or endpoint changes. Submit a new job to authorize that change. Rotating the key alone keeps compatible progress.

For non-Latin targets, SubNyx warns when lowercase Latin words or a foreign script leak into the output and records the affected cue IDs in the review CSV. Proper nouns and acronyms can still be valid and may remain untranslated.

## Provider aliases

- `free` / `free:auto`
- `google_free` / `free:google`
- `mymemory` / `free:mymemory`
- `libretranslate` / `free:libretranslate` / `local:libretranslate`
- `argos` / `local:argos`
- `openrouter`
- `openai`
- `gemini`
- `deepl`
- `google_cloud`
- `azure`
- `ollama`
- `custom_openai`
- `auto`

Provider alias examples:

```bash
python SubNyx.py --subtitle episode.en.srt --from en --to ar --provider free:google
python SubNyx.py --subtitle episode.en.srt --from en --to ar --provider free:mymemory
python SubNyx.py --subtitle episode.en.srt --from en --to ar --provider local:argos
python SubNyx.py --subtitle episode.en.srt --from en --to ar --provider local:libretranslate
```

The optional [Docker local-provider stack](../packaging/docker/README.md) runs Ollama, LibreTranslate and Argos outside the host Python environment. Install the required models before going offline. SubNyx reads `OLLAMA_BASE_URL`, `LIBRETRANSLATE_URL` and `ARGOS_URL` for custom endpoints. Check the configured destination and disable remote review and backups for offline work.

## Live Review with video

Open **Live Review → With video**, choose a local movie and select **Open
video**. SubNyx streams the file to the authenticated localhost player. Pick an
embedded or matching sidecar track, or add another subtitle manually.

SubNyx skips cover art and selects the default usable audio track, then the first
usable track. Subtitle language preferences do not change the audio. Compatible
media plays directly or is remuxed. For compatible video with unsupported
audio, SubNyx copies the video and converts the audio to AAC. Incompatible video
uses a cancellable local H.264 proxy. Preparation requires FFmpeg and probing
requires FFprobe. All generated playback media is temporary.

ASS/SSA uses packaged JASSUB/libass and local fonts. If styling fails, editing
continues with plain text. SRT and VTT stack overlapping lines as plain text.
The preview never installs fonts or changes the saved style definitions.
Playback and editing need no CDN, Node.js, provider request or tokens.

While media plays, the active cue follows in the centred cue list. Manual scroll,
search, or editing pauses follow mode until **Auto-scroll** is restored.
Clicking a cue pauses and seeks to it. **Apply edit** updates the player and
stores a local recovery draft. Undo and redo inside the text box work on your
typing. Apply changes before reloading. A refresh can resume the live session
when the browser grants the tab exclusive access. After restart, reopen the
same media and track. Check any flagged edits from older drafts against the
original before applying them.

**Save subtitle** and **Save all edited** write separate UTF-8-BOM `.reviewed`
subtitles atomically. Embedded and OCR-derived tracks also save as sidecar
copies. SubNyx never modifies the movie or original subtitle.

PGS/SUP tabs remain non-editable until **Run OCR** succeeds. Confirm the language
visible in the images and explicitly allow a verified model/runtime download if
required. DVD VobSub, timing/style authoring, synchronization repair, simultaneous
multi-track rendering, and video editing are outside this workspace. Playback
cache appears under **Settings → Data** and cannot be cleaned
while a playback session is open.

A saved copy stays selected. Add the original file again to compare it with the copy. The embedded original remains available in the same video session. An explicit overwrite cannot replace an open track or its original source. Earlier copies and files from removed tracks can still be overwritten with explicit confirmation, so keep separate filenames.

If saving succeeds but the draft cleanup and its recovery marker both fail, an older draft may appear after reopening. Check the file and the draft before applying further edits.

## Multilingual intelligence

SubNyx resolves Auto once per subtitle from representative beginning, middle, and ending cues using an offline detector. Explicit `--from` remains authoritative. Embedded language metadata is corroborating evidence rather than unquestioned truth, and materially mixed dialogue stays Auto for providers that can detect each cue. Each secondary language is checked across cues. If Auto changes a previous language lock, SubNyx preserves the incompatible checkpoint and warns that fresh work may be billed. MyMemory and Argos require a resolved or explicitly selected source; SubNyx never silently assumes English.

Provider adapters receive canonical language codes and a truthful source mode. DeepL, Google Cloud, and Azure omit their source parameter only for genuine Auto; otherwise SubNyx sends the locked source. LibreTranslate supports its native Auto mode, and LLM/local-model routes receive model-level detection instructions only for unresolved or mixed runs.

Project memory reuses approved text only for the same language pair, exact source (including case after Unicode and whitespace normalization) and matching context. Manual entries without context are suggestions only. Editing the source or pair clears its old context. Existing approvals stay usable across providers. New first and last cues record which side the neighbour is on. SubNyx skips an old edge match when the two ends are indistinguishable. Historical rows cannot show which side the neighbour was on in another file.

Project memory transfers preserve context and scope in JSON, CSV and SubNyx TMX properties. By default, Skip preserves every existing row for the same language pair, normalized source and context, even if the imported target differs. Alternatives can arrive together for a new match. Replace changes only one unambiguous match. Identical targets never overwrite an existing status. Invalid memory imports leave the database unchanged. Existing rows need no conversion. If the manager reports invalid glossary rows, repair those rows in a backed-up copy of `glossary.json` before editing.

`--formality more` and `less` guide prompt models and request DeepL’s `prefer_more` or `prefer_less` where supported (live-unverified). The default adds no preference. Other direct translators ignore this option. Arabic agreement checks also recognize regional English such as `en-US`. Cast drafts require matching evidence and still need your review.

Target profiles keep universal audiovisual rules separate from Arabic-media rules. Optional context and glossary controls are available to prompt-capable providers:

```bash
subnyx --subtitle episode.srt --from auto --to ar --provider ai:openrouter \
  --context-file context.md --glossary glossary.json --show-name "Example Show" \
  --translation-style natural --target-profile auto --context-token-budget 900
```

Smart reserves space for a recent accepted translation after the approved glossary and explicit context. At budgets up to 200 tokens, a nearby source cue gets priority when it fits. Full also draws from a wider source window around the requested cues. The context budget applies to each request. Both modes can use more input tokens than earlier releases that omitted entire sections. Planned context counts include available history. Future replies can fill more of the budget. The run reports counts across translation replies, including repairs, separately from conditional review.

With `--resume`, SubNyx keeps completed cues in compatible checkpoints and skips them within their original batches. Smart and Full rebuild eligible history in source order. If older progress lacks that information, SubNyx tells you before continuing with an empty translated history. Changed input or settings can require new paid requests. SubNyx preserves incompatible progress separately.

An exact, currently approved memory match protects a saved translation from optional semantic review and shortening. Mandatory structure and language checks still apply.

Scene uses the selected pause threshold. Fixed ignores pauses. Packed prefers larger batches and separates long pauses, including WebVTT times without hours. The first-pass request estimate uses the selected mode. Actual usage can also include retries and review.

Gender handling is an optional, language-specific aid rather than a universal
translation requirement. SubNyx uses normal multilingual context handling for
every language pair. For English-to-Arabic prompt-capable translation,
`--arabic-gender-mode` adds three choices:

- `off` (**Standard**) trusts surrounding source context and uses normal prompt
  volume.
- `targeted` (**Smart check**) locally detects possible feminine carryover and
  asks the model to re-evaluate only those cues using a bounded window of nearby
  English source cues. It keeps feminine agreement when source context supports
  it and uses masculine only when the referent is genuinely unresolved.
- `strict` (**Strict fallback**) adds per-cue agreement metadata and explicitly
  defaults unresolved human gender to masculine. It can substantially increase
  input tokens and should be reserved for troublesome material.

The setting is ignored for non-Arabic targets, non-English sources, and direct
machine-translation providers that cannot accept prompts. The Web GUI shows the
same choices under **Advanced settings → Style and wording**, disables the control
when it is inapplicable, and explains why.

Direct machine-translation providers do not consume prompt-only context or glossary instructions; SubNyx reports them as QA/repair-only instead of claiming generation enforcement. Context/glossary contents are fingerprinted for resume compatibility, while traces record only sanitized presence, counts, style, and fingerprints.

Multilingual QA always checks the subtitle shell, cue identity/order/timing, empties, placeholders, Unicode damage, and control characters. Maintained target scripts or offline language detection add conservative language checks, source-copy detection excludes likely names/acronyms, and intentional mixed input is allowed. Language/script checks do not prove meaning: semantic correctness is explicitly reported as `not-evaluated` and still requires human review.

## Translating episodes together

In folder mode, **Files at a time** sets the maximum number of files translated together. The default is 2. Choose 1 for sequential files or up to 4 for independent episodes. The CLI option is `--episode-workers 1` through `--episode-workers 4`. GUI and agent job specifications accept the integer field `episode_workers`.

OpenRouter, OpenAI, custom OpenAI-compatible endpoints and Gemini support concurrent episodes. Each file keeps its own Smart context, translation batches, checkpoints and output. In concurrent mode each file processes one batch at a time. The files share request spacing and rate-limit backoff. A failed file is reported separately. Use resume for interrupted jobs and explicitly retry failed files.

SubNyx uses sequential files for other provider routes (including agent-assisted translation), OCR, shared series or translation memory, and files with overlapping output names. Ordinary read-only glossaries can be used concurrently.

## Dialogue and formatting checks

A short line about being unable to help or a sign that starts with the word Error can be real dialogue. SubNyx keeps these lines when the provider returns them as the requested cue. It still checks for service diagnostics and unrelated assistant commentary. An unlabelled refusal can sound just like speech, so check the scene in Review if a line seems out of place.

When both lines of a sign repeat the same words, SubNyx keeps a valid line break between them. A repeated word alone cannot justify moving a break. Missing or damaged markers can still require repair.

For SRT, ASS and SSA, clear sentences in angle brackets and phrases enclosed in paired hash marks can be translated with their delimiters intact. Tags, handles, single hashtags and ambiguous markup remain protected. If a change affects how a file is parsed, check the restart notice before submitting it again.

WebVTT files can contain lines made of spaces or tabs. SubNyx keeps the words on either side with their cue unless the line separates cues or a metadata block. When editing a cue, keep any original whitespace-only lines in the same positions with their spacing intact. Check the reported location if the file cannot be read safely.

Agent batches preserve ordinary spoken phrases. If a cue contains sensitive material or cannot be delivered intact, check the warning and the original file before continuing. Never paste credentials into subtitles. After an upgrade, fetch a pending batch again before submitting it. If SubNyx withholds a batch, keep the original, cancel the parked job and start a new job with a separate safe copy.
