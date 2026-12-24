# SubNyx Local Web GUI Guide

## Interface language

Use the language selector at the top of the page or in Settings. The current browser remembers the selection. No translation request is made to switch languages. Choosing an interface language leaves your subtitle targets, provider, translation quality and work in progress unchanged.

| Language | Name in the selector |
|---|---|
| English | English |
| Arabic | العربية |
| Persian (Farsi) | فارسی |
| Indonesian | Bahasa Indonesia |
| French | Français |
| Vietnamese | Tiếng Việt |
| Brazilian Portuguese | Português (Brasil) |
| Danish | Dansk |
| Spanish | Español |
| Italian | Italiano |

Arabic and Persian use right-to-left layout. File paths, timestamps, prices and editable subtitle content retain their own reading direction. If a catalog is missing or unusable, SubNyx falls back to English. You can return to English from the same selector.

## Inline emphasis in dialogue

In **Advanced → Style and wording**, choose how to handle bold, italics, underline and strikethrough inside dialogue.

- **Remove** is the default for a fresh setup. SubNyx removes safe inline emphasis locally before translation.
- **Keep** uses the existing formatting workflow. Previously saved `off` preferences appear as Keep, including defaults saved by older versions.
- **Automatic** checks the target script and removes risky emphasis, including markup inside words or joined characters. Safe whole words in Latin script can retain emphasis.

The choice persists across quality, Smart context and interface language changes. Fonts, positions, timing, base styles and special effects remain protected. Unsafe combinations stay intact.

## Local operation

SubNyx runs a private web interface on `127.0.0.1`. The page receives local
paths selected by SubNyx's native picker; it does not upload a movie to a website.
Check **What is sent** before starting. A local translator can have a remote
reviewer or a selected online backup. **Transfer details** shows the first-pass
counts by target, applicable context and available terminology. Context files,
selected NFO fields, approved cast facts and speaker hints can accompany
dialogue. Generic placeholders represent protected formatting. Configured
services can receive credentials for authentication. If review or backup
routes may incur separate charges, the GUI shows an unknown total fee.

A zero first-pass count can still mean a separate glossary or review request.
Counts for shortening and alignment describe candidates. Actual requests
depend on drafts, available context space and retries. The preview reads
approved memory and compatible checkpoints without updating either. It
cannot count unextracted subtitles. Model and OCR downloads have separate
permissions.

## Compare an original with its translation

In **Live Review → With video**, select the translated track under **Subtitle to edit** and choose the embedded or sidecar original under **Compare with**. The selected track drives playback and editing. Click either half of a paired row to pause at that cue. The comparison column is read-only. A dash means no single original cue could be matched safely. Save subtitle writes a reviewed copy.

On compatible AI providers, automatic character-name formatting writes names in parentheses for every target language. Explicit formatting choices and Off override that default. In **Quality checks**, Best or Full review allows a separate OpenRouter reviewer ID; omitting it keeps the configured reviewer. Review costs extra and suggestions are never applied without approval. CLI and agent CLI: `--best-review-model vendor/model`; MCP job: `best_review_model`. Ordinary Balanced translation does not invoke this reviewer.

## Start and stop

From the extracted source folder, run `python -m pip install ".[gui]"` in your virtual environment, then run `subnyx-gui`. Windows users may
instead use `install-windows-full.ps1`, which creates an isolated GUI/OCR runtime
and Start-menu shortcut without Docker or Node.js. Close the launcher window or
press Ctrl+C in its terminal to stop the local service.

For the easiest Windows workflow, double-click
`1 - Install SubNyx.cmd`. It installs requirements first, installs and
verifies SubNyx, creates shortcuts, and opens the browser. On later uses,
double-click `2 - Open SubNyx Web GUI.cmd`. Use
`3 - Open SubNyx CLI Menu.cmd` for the interactive terminal menu.

## Translate workspace

Choose a folder explicitly for a batch, or a parent folder when creating or
moving a project. Leaving the folder field empty stops the operation.

During startup, **Check** and **Start translation** wait for your settings and translator options. If the workspace shows **Unavailable**, choose **Retry**. Check your translator, model, languages and quality before starting. Refreshing provider details preserves your selections. Use the saved defaults action to reapply them deliberately.

Choose **From** before choosing an embedded track. Auto first looks for tracks labelled with that language. If none match, it considers untagged tracks and shows the assumed language. If every track has a conflicting label, choose a track number or change **From**. A number overrides the label, including track 0. With automatic source detection, preferred languages help rank tracks. Close scores can change after local sampling. MP4/MOV text tracks in `mov_text` format become SRT. Teletext and TextST require a separate supported subtitle.

1. Choose Subtitle file, Embedded subtitle, or Folder / batch.
2. Use Browse or paste a local path, then Inspect input.
3. For embedded media, keep Auto or choose a stable track. Image-based PGS/SUP
   displays the OCR panel; confirm the language visible in the images and consent
   before SubNyx downloads missing managed components.
4. Choose source/target languages and a provider. `auto` source is resolved and
   locked before translation where possible.
5. Choose Fast, Balanced, Refined or Best quality (experimental) and start the
   job. Progress survives reload; Jobs provides pause, continue, stop, retry, and
   restart recovery.

Opening another GUI leaves live workers alone. Stop prevents the next request
and lets SubNyx finish saving a completed subtitle. The job shows the saved path.
If a worker cannot finish stopping, open its job details and choose **Stop now**.
A request already sent may still finish and incur a charge. Wait for the old
worker to exit or close its process before retrying. If Retry stays blocked even
after the original worker has closed, save your work and restart the computer.
For an interrupted Agent-assisted batch, submit the answer under the original job
ID and choose **Continue** in the job details.

**Retry** checks the original job and keeps verified subtitles. **Retry selected failures** limits the folder run to the checked files that failed or required OCR. You can edit, move or delete finished folder entries without blocking the rest. A missing or changed pending input, different translation settings or an unknown provider route can prevent reuse. A folder job stopped before translation can start its first run with Retry. Check the saved paths and choose only the remaining work for a new job. **Run again** on a completed translation deliberately starts a separate execution with the original output policy.

Retry costs marked **Includes completed work from the original job** are cumulative. Do not add the original cost again. Before retrying paid work, check your provider's usage. Requests that finished without a saved result may be billed again. If checkpoints were disabled, the entire unfinished target may need translation again. Opening Jobs alone never resends translation requests.

**Subtitle saved — review incomplete** means the translation passed local checks. Open the file shown in Jobs to review it. If the provider may have received a request before the connection dropped, check your usage first. **Run again** can pay for the entire translation again. **Retry** on an interrupted job can use compatible saved progress.

Changing **Bilingual** refreshes the folder scan. Check the selected files before starting, especially videos where the original subtitle cannot be compared during a scan.

If a job stops because it used an earlier translation policy, check the existing outputs first. To translate the remaining work, start a new job with **Continue from where an interrupted translation stopped** unchecked. For folders, leave **Continue an earlier run** blank. The new job can incur charges.

**Best quality (experimental)** runs Refined, then sends risky cues (all eligible cues if Full review is selected or source language is unresolved) to an
OpenRouter reviewer (default `openai/gpt-6-luna`, setting
`general.best_review_model`) for a bilingual review with stronger
instructions (report only clear errors; for Arabic, check who is addressed and
gender/number agreement) and more thinking time (`general.best_review_effort`:
`low`, `medium` default, or `high`). It costs more and **is not guaranteed to make
the translation better**: on SubNyx's private benchmark (Phase 23) neither the
stronger instructions nor more thinking beat the standard review with Luna, and
Balanced stays the default. It is kept because a stronger reviewer model (for
example a Gemini, DeepSeek or Claude model on OpenRouter) may do better; choose
one with `general.best_review_model`.

**Full review** (checkbox under the translation options, CLI `--full-review`,
agent CLI `--full-review`, MCP `full_review`) selects every eligible cue.
Balanced alone adds no second-opinion pass. Balanced + Full reviews every cue at standard depth.
Best alone reviews risky cues at enhanced depth; Best + Full reviews every cue at enhanced depth once.
If source detection is unresolved, Best uses all cues. Estimates allow for all cues because risk depends
on the translated draft. Estimates are not spending caps. Unreported tokens are unknown, not free.

Both need an OpenRouter API key even when another route translates. The
subtitle is saved first and is never changed by the review: open Review with the
same source and output to see the suggestions and accept or reject each one;
accepted edits are saved to a new reviewed copy. The estimate lists the extra
review requests, tokens and time before anything is sent.

When you open a different subtitle pair from **Jobs**, you can cancel to keep your
unsaved edits. The current pair, edits, review CSV and memory paths stay in place
until the new pair opens successfully. Opening it clears the previous pair’s CSV
and memory paths.

For an MKV or other media input, the subtitle SubNyx extracted and reviewed is kept
in SubNyx's app data (`bilingual-reviews/sources`), because the extraction itself
is temporary. The finished job's **Review** button in Jobs opens that kept copy
with the output, so the suggestions are waiting. For a folder job, the job log
prints the kept path ("Best quality review source kept for Review"); open
Subtitle-only review with that path and the output.

Outputs remain beside the input by default and use collision-safe names. Text
subtitle outputs use UTF-8 BOM. ASS/SSA styles, positioning, tags, timing, and
non-dialogue sections are rebuilt locally rather than entrusted to the provider.

## Provider status

Provider Center separates three facts:

- readiness: whether configuration appears usable now;
- health: whether the endpoint responds to a current check;
- certification: whether SubNyx completed a recorded real translation.

**Not tested by SubNyx — may fail** means the route is intentionally retained but
SubNyx lacked a real credential/endpoint for certification. It remains selectable
and stops with an honest preflight message when configuration is absent. It is
not equivalent to broken, configured, or tested.

**Historical test** identifies earlier evidence. Automatic refers to v0.6.2
on 2026-07-15 and now uses only the configured default. Open the setup panel
or hover over the badge for the recorded scope. Ollama is **Partially tested**.
With qwen2.5:3b it passed 9/10 inputs on Windows and Linux. Embedded ASS failed.
Arabic quality was poor in that separate assessment. Azure's latest check was
blocked by authentication.

After confirmation, **Run real transaction test** sends three synthetic cues.
A failed attempt can consume tokens. Inspect the recorded route, model, usage,
structure and target script separately. This test leaves certification unchanged.
See [Provider status](PROVIDER_STATUS.md) for dates and scope.

**Agent-assisted (Codex/Hermes subscription)** requires no provider API key.
After SubNyx starts the durable job, an active signed-in agent uses the displayed
job ID to pull bounded cue batches and submit exact translations. SubNyx never
reads or stores the agent application's sign-in credentials, and a ChatGPT
subscription is not represented as an OpenAI API credential. The agent consumes
its own subscription or configured-model quota; token and price fields stay
unknown unless that platform reports them truthfully.

## Advanced and Expert controls

Advanced exposes multi-target translation, optional bilingual output (local and
token-free), preferred embedded languages, context/style/profile/QA, glossary and
translation memory, scene/fixed batching, worker/interval controls, fallbacks,
resume/checkpoints, notes, and reports. Expert adds OpenRouter routing/reasoning
and estimate/price overrides. Every Advanced and Expert field has a keyboard- and
hover-accessible information button with plain guidance, token impact, and an
example where needed. Complex local paths also provide native Browse controls.
Every extra target creates a separate translated subtitle file and translation
pass; bilingual source+target composition is local. AI glossary analysis adds one
provider call per target.

### Leaving a project

**Translate without a project** clears the active project and restores the workspace values it replaced. If you changed a field yourself, your change stays. Applying saved defaults also keeps those defaults in effect. Before starting a job, check the provider and any paths you entered manually.

### Checking a project glossary

For a preferred name or spelling, approve the term in your project glossary. SubNyx ignores the retired Arabic pack in older jobs and does not convert its entries into project terms.

You can inspect project terminology and preview an import without changing project files. A TMX glossary or memory entry missing `x-nyx-status` appears as **Proposed**. Review it before approving it for use.

The project manager shows the source and target languages and any restricted cue range. New entries and imports without a target use the first project target unless a cue scope supplies it. If an estimate reports skipped entries, check the language fields before translating. Older entries may have been saved with an Arabic default. Correct the label only after verifying the rendering. A count covers all file and target combinations in the estimate.

If a glossary row is damaged, the manager shows its row number alongside valid entries. Repair the file before saving changes. SubNyx exports preserve explicitly unlabelled targets across CSV, JSON and TMX transfers.

Under **Translation memory**, **Suggestion only** means the row lacks context for automatic reuse. A target edit keeps the context. A source or language change clears it. The default **Skip** counts and skips each incoming row if the project already has the same language pair, normalized source and context. This preserves the translation already approved for reuse. Distinct alternatives can arrive together for a new match. Use **Replace** to change one unambiguous match. Identical targets keep their existing status. An invalid import leaves all stored rows intact.

The local consistency audit uses language suffixes such as `episode.en.srt` and `episode.fr.srt`, then unambiguous project defaults. Add language suffixes when the audit cannot confirm a pair. The audit recognizes a SubNyx opening credit and shows the output cue number for corrections. Saving creates a separate reviewed copy.

Scene-aware batching offers Tight (1 second), Normal (2 seconds), and Wide
(4 seconds) pause boundaries plus a validated custom value. This changes where
context batches break; it never changes cue timing. The optional reports and
artifacts folder receives JSON reports, estimates, and review CSV files while the
translated subtitle stays beside its source and OCR caches remain managed by SubNyx.

### New in v0.19 (all off or neutral by default)

- **Cast sheet / Cast sheet file / Series memory**: names, genders and aliases of
  the people in a show (one per line: `name, gender, aliases;separated, note`).
  SubNyx sends a person only for lines where they are named and never guesses who is
  spoken to. **Also send the cast list for each scene** (off by default) adds the
  sheet's people who appear nearby; it can help when names are unusual. Projects keep their own cast under **Projects → Project cast**
  (Preview changes, then Apply). See [PROJECT_CAST.md](PROJECT_CAST.md).
- **Style checks → Netflix-Arabic**: warnings only, dialogue only (line length,
  reading speed, two lines, punctuation). Signs, songs, titles and notes are never
  measured. **Offer shorter wording** (needs the profile) asks once per
  over-long dialogue line and keeps it only if every name, number, negation and
  the listener's gender and number survive; each shortened line is listed for review.
- **RTL ASS: let the player choose line direction** is on by default. It sets
  Arabic and Hebrew ASS styles to Encoding -1. RTL lines also carry invisible
  direction marks. You can turn off the style adjustment independently.
- Arabic, Persian and Urdu output uses Arabic punctuation (`؟ ، ؛`) in Arabic lines
  automatically (never inside numbers such as `1,000` or English-only lines).
- **Formality of "you"**: More/Less formal for languages with formal and informal
  address (Sie/du, vous/tu, usted/tú, вы/ты ...), with a softer register hint elsewhere.
  Prompt models receive a style instruction. DeepL receives an optional preference
  where supported (live-unverified). The default sends neither. Other direct
  translators ignore this control.
- **Use title, genre and plot from a local .nfo file**: adds Kodi/Jellyfin metadata
  to the context; the privacy receipt lists the fields sent.
- **Best quality** now reviews only cues with a risk signal (about a third) and
  rejects style-only suggestions; it stays experimental. Lines the reviewer cannot
  decide keep their translation and never block saving.
- When you resume, the estimate skips compatible completed cues within their original batches. Planned context counts exclude future replies. Smart and Full can use more of the budget later. Older progress can retain completed translations even when prior translated history is unavailable. Check for a warning about new charges if the input or route has changed.
- Finished jobs show **Fixed-rule estimate vs actual** tokens (and cached tokens) on the job card. Estimated first-pass requests follow the configured batches for remaining work. Token estimates use a fixed rule. Actual counts include retries, repairs and selective review. The final usage total also includes new glossary and Best or Full review requests. The earlier preview uses the prepared request content and can differ. Older reports may show **Estimate vs actual** without the basis.

## Settings and feature availability

Settings stores only non-secret defaults for new jobs: languages, provider/model,
quality, batching, performance, output/reports, and OCR. Provider credentials
remain write-only in Provider Center. Per-job controls can always override these
defaults without changing the saved preference.

Job switches and default settings require JSON `true` or `false`. Quoted
values and numbers are rejected. Omit the `ocr` object to use the defaults.
An explicit `"ocr": null` is invalid.

SubNyx checks provider switches and OCR options before applying an import.
Use JSON booleans for provider switches. Set OCR confidence between 0 and
100, use a positive timeout in seconds and choose a positive whole number
of workers. Use a directory name for a custom OCR location. If validation
fails, the previous settings remain in effect.

If a saved OCR value is invalid, you can still estimate and translate
ordinary text subtitles. Correct the reported setting before running OCR.

If an existing settings file has invalid switches, SubNyx disables the affected
permissions and paid features. It uses the standard defaults for affected
output options, including WebVTT formatting and automatic ASS direction.
Explicit Boolean choices still apply. The workspace and System check list
the affected keys without showing their contents.

Automatic upgrades preserve the original switch values on disk. Review the
listed settings before saving. Saving writes the active values, including
any defaults you leave in place. To recover a choice that has no GUI
control, correct that key in the settings file before saving other changes.

Jobs with invalid saved options appear as **Read-only history**. Their original
state and timestamps are retained. Submit a new job with valid settings to run
the work. SubNyx cannot retry, resume, stop or archive a read-only entry. Normal
age and count limits still apply to terminal entries. Invalid nonterminal
entries stay in history until a separate repair or retention operation is available.

Features is the authoritative searchable capability catalog generated from SubNyx's
code registry. Surface badges distinguish **Web GUI**, **Terminal menu**,
**Direct CLI**, **Automatic engine**, and **Internal policy**. Automatic recovery,
structure preservation, safe encoding, and same-format preservation are described
there rather than exposed as switches that could weaken the pipeline.

The token-first preflight card above **Ready when you are** estimates input,
output, total tokens, and likely requests without contacting a provider. It
accounts for target count, batching, optional AI glossary analysis, and a
conservative Refined selective-review allowance, and Best quality's full review.
Prompt models are estimated at about 100 output tokens per cue (JSON answers and
reasoning tokens, measured in Phase 23). Current prices are optional and
secondary; unknown prices never suppress token estimates. Embedded/image sources
show that estimation will become available after extraction/OCR.

### OCR permissions

The workspace download checkbox covers missing language models and verified reader
components for this run. On a fresh setup, downloads are enabled and Windows
runtime installation is disabled. The workspace uses your saved download default.
A preview can download missing components when this is enabled. Turn downloads
off before previewing if the machine must stay offline.
Use **OCR installation settings** to reach the separate Windows installation checkbox.
Save defaults before starting the job or preparing an estimate. Applying defaults
without saving does not grant installation permission.

An existing compatible reader works without installation permission. If the reader
is missing, the workspace requires saved installation permission before acquiring the installer.
With downloads disabled, both the installer and extractor must already be cached and
pass verification. The selected language also needs an available local model.
If a cached file fails verification, move the named file out of the components
folder before retrying. SubNyx leaves the failed file untouched.

Playback has its own download and installation controls. **Help → Tools** asks
for separate confirmation to download and install the selected component.
That one-time action does not change workspace permissions.

After upgrading, check your saved installation choice. A checked download box alone
no longer permits installation. A saved installation permission can now take effect
even with downloads off if both verified files are cached.

Choose a new JSON filename when exporting settings. SubNyx refuses to overwrite
an existing file. Settings cleanup retains checkpoints, run manifests and
unregistered playback folders. For logs, only verified inactive rotations are eligible.

Playback keeps sessions with unsaved edits open. When all slots have edits,
save or undo edits in one session before opening another video. If those tabs
are already closed, save any other open work before restarting SubNyx to free
the slots. Reopen the same media and subtitle track to restore one matching
draft automatically. For OCR, recognize the same track again. When multiple
drafts match, select one by its ID, revision and edit count. Saving a reviewed
copy or confirming **Discard draft** retires just the selected draft. Changed
sources and unreadable drafts stay available for manual recovery. On Windows,
find these files under `%LOCALAPPDATA%\Nyx-AI-Translator\drafts`.

Playback follows a relocated user profile. SubNyx checks ownership and refuses
redirects inside its own playback storage. On Windows, the default storage
folders can also belong to Administrators after an elevated installation.
An administrator can then start SubNyx normally under the same user profile.
SubNyx waits
for active workers and media streams before removing registered playback
files. Files it cannot verify stay on disk. Settings shows the playback folder
and estimates its size from at most 20,000 entries, skipping links. An
interrupted scan can show a partial estimate. The folder itself is protected.

After a crash, open **Settings → Data → Interrupted workspaces** and confirm
cleanup to remove verified, inactive playback and preparation files, including
unfinished OCR staging files. Refresh the list if it changes. This never
removes drafts, checkpoints, translation recovery files or retained subtitles.

For older unregistered folders, exit every SubNyx process before inspecting the folder shown in
Settings. On Windows the default is `%LOCALAPPDATA%\Nyx-AI-Translator\playback`.
The cache path on other systems is configured under `$XDG_CACHE_HOME` or
`~/.cache` in `nyx-ai-translator/playback`. Inside a session, remove only a
generated video proxy you recognize in `media`. Keep the session folder,
`tracks`, drafts and anything you cannot identify.

OCR uses a private working file. When keeping an OCR subtitle, SubNyx reuses
an identical copy or adds a number to preserve an edited file. Disabling
retention leaves earlier copies alone. On Windows, a newly retained copy
inherits the media folder's permissions. An interruption during publication
may leave a `.nyx-ocr-*.srt.tmp` file beside the media.
SubNyx never deletes files on the strength of that name alone.

In **Settings → Data**, confirm each OCR cleanup separately. For a dedicated
custom location SubNyx registers a new `.nyx-ocr-v1` folder on first use for
new cache entries or downloads. Legacy cache hits need no enrollment.
SubNyx never adopts existing custom `cache` or `Downloads` folders. The runtime,
language models and adjacent files stay protected. A redirected folder, a broad
profile location or an overlap with protected data can prevent registration.

Without registration, SubNyx cannot download a missing Windows runtime installer
or extractor into that folder. After a profile reset or a move to another PC,
SubNyx can still reuse compatible cache entries. It cannot add entries to or
clean the old managed folder without its local records. Choose the default
location or a new dedicated local folder for new downloads and cache entries.

SubNyx checks up to 20,000 entries per category. Cleanup recognizes verified
default cache pairs and installer packages. A half-written cache pair or
interrupted download needs the matching local creation record. For older
unregistered leftovers, close all jobs, inspect the displayed folder and keep
anything you cannot identify. A filename alone proves nothing. For mixed contents,
review the count of unverified files SubNyx will keep. The result shows how many
it preserved. SubNyx keeps their containing folders and removes only verified
items. Unsafe paths, active users and unsupported filesystems block cleanup.
Viewing Data can run alongside OCR and downloads. Cleanup checks again for
active users when you confirm. If cleanup has already started, new users of
that folder wait up to 30 seconds per cleanup lock. Recognition, downloads
and installation can take longer. Other jobs waiting for those operations
check for a reusable result after the first job finishes. You can stop a
waiting job. An unused default OCR location shows zero files. A folder with
unrecognized contents can still show its size if SubNyx completed a safe scan.
If contents change after inventory, refresh Settings and review the new
inventory before confirming again. A partial result means SubNyx removed some
verified items before it had to stop. Review the remaining items in Settings.

## Folder batches

SubNyx includes TS and M2TS. Select individual Blu-ray clips under `BDMV/STREAM` directly. Folder scans leave OCR intermediates and reviewed copies unselected, including numbered copies. Check an individual copy to include it where available. A bare `.hi` suffix needs Hindi dialogue evidence. Use `.hin` or `.hindi` for explicit Hindi and `.en.hi` for English hearing-impaired subtitles.

Select the files to include, enable **Estimate only** and click **Estimate cost**.
The local preview counts selected text subtitles and shows how many videos or
image subtitles still need extraction. It starts no translation job and creates
no batch manifest. To include an embedded track or image subtitle in a separate
preview, open that file individually and choose the track or OCR settings first.

The folder preview gives an approximate count for eligible text files. It
does not price pending extraction or OCR. A folder, video or SUP cannot be
submitted as a saved estimate. An ordinary preview writes no report.

For an external text subtitle, **Estimate cost** saves a report. You can stop
a queued or scanning estimate. Once validation starts, SubNyx finishes writing the
report. Estimates have no pause, continue or connected-agent handoff.

In **Jobs**, look for **Estimate** under the filename. **Target language**
shows what you estimated. The translator column stays blank (—).
**Estimate again** repeats the saved estimate without starting a translation.

SubNyx saves completed reports beside the subtitle or in the chosen artifacts
folder. If `Episode.en.nyx-estimate.json` exists, the next report uses
`Episode.en.nyx-estimate.2.json`, then `.3.json` and so on. Reports omit
dialogue previews. If the folder prevents safe publication, choose another
artifacts folder that supports hard links and retry.

If Auto is uncertain, compare up to three local samples and select the
encoding that makes the dialogue readable. Use **Extract and estimate** for
embedded tracks. The choice applies to this run. In a folder, the choice applies
only to files that Auto cannot identify. If uncertain files need different
encodings, open them individually. Live Review asks again when needed
before opening an editable track. Generated OCR text stays UTF-8.

Use **Check folder again** after changing the source language or encoding.
With `nyx-only`, a complete matching SRT can show `skipped-existing`.
The fixed three-second SubNyx credit travels with the file. You can add a contributor name for a single translation. Previous settings do not apply a name automatically. For older custom or disabled
credits, SubNyx checks the published bytes against local records. If SubNyx cannot
recognize a copy, inspect it before starting another paid job. `any-valid`
also accepts a complete matching downloaded subtitle. `never-skip` requests
another translation. Folder jobs always preserve existing files, including previously generated ones. A new result gets a free name such as `Episode.ar.2.srt`. Use **Translate everything** to translate again.

Older SRTs with the standalone SubNyx marker and a custom opening credit
still align in review and audit. Saving a reviewed copy keeps the credit
and records the new file locally after removing the old marker.

Live Review leaves older drafts separate when a different reading could move
an edit to the wrong cue. Keep the previous review CSV if you need its earlier
rows. A saved warning for different source or translated text does not carry
over to a corrected cue. Review uses the timing in the current subtitle.
Review saves preserve dialogue and remove standalone legacy SubNyx notes
from SRT copies.

A warning identifies control characters, inherited Unicode replacement
characters, zero-duration ASS events, mismatched event fields, mixed ASS
drawing events left intact, and readable WebVTT files missing a header or
using comma timestamps. Repair invalid time ranges or merged WebVTT cues
in the source before opening them. Previously skipped indented ASS dialogue
now appears in the cue list. SubNyx keeps incompatible drafts and progress
separate. Repeat a project audit after a cue or encoding change.

Single-file previews detect embedded text encodings, including Arabic
Windows-1256. SubNyx retries cleanup after brief file locks. A persistent lock
or a forced shutdown can leave subtitle text or images in a `nyx-estimate-*`
folder in the system temporary directory. SubNyx does not delete folders by name
on startup because another preview may still be using them.

Set the visible language for a standalone SUP. For embedded images, **Auto** uses
a supported track tag. Check the tag visually. An explicit choice survives
inspection. Component downloads and runtime installation have separate controls.

In playback, choose **Run OCR**. Switch languages by selecting the original
image track again. Each result keeps its own edits. **Next OCR issue** visits
the original recognition findings, including low confidence, differing line
or word counts, blank cues and raw-line recovery. **Inspect original bitmap**
loads just that presentation on demand. Check flagged images where part of
an object fell outside the screen or a palette color was undefined.

Live Review requires text in every blank cue before saving, even for an
image-only logo or an unreadable music symbol. Inspect the image and enter
the intended symbol or a description if appropriate. To leave a slot blank,
use the retained review SRT in an external subtitle editor. If the last image
lacks an end time, add its text and timing manually before translation.

Without video, keep the intermediate text and rerun to obtain the reported
review SRT. Correct it and select it directly. Folder discovery excludes
generated review files. An incomplete estimate counts only recognized text
and shows no full price. Translation waits for correction. A failed recognition
attempt can recover on another image variant. The cache retains recognized text,
including partial results, and skips runs with timeouts or engine errors. Pre-Phase-37 entries may include paths and remain on
disk unused. **Settings → Data** offers cleanup for verified files.

For translations, SubNyx selects a free numbered output and warns you if the
generated name would replace its source, even with overwrite enabled.
Turn off overwrite for an unrelated linked destination. Choose a new file
when exporting. Automatic reviews, glossaries and reports can have different
numbers. Use the paths in the job. A report failure leaves the saved subtitle
in place. After an interruption, inspect the artifacts folder or `.nyx-runs`
for completed reports. Clear history separately and remove unneeded reports
manually.

Repeat a consistency audit after either subtitle changes or when using older
findings. Keep the existing markup and line breaks when correcting a cue.
Each save produces a separate `.consistency-reviewed` copy. If updating
history fails, check that copy and resolve the open findings manually.
Playback can also warn that a saved copy still has an old draft. Check the
saved copy before choosing whether to restore the draft.

Discovery classifies ready, needs-OCR, malformed, unsupported-image,
skipped-existing, not-queued and no-subtitle items before work begins, and shows
the reason beside each file.

**Existing subtitles** decides when a file is skipped. The default, *Skip only
files SubNyx already translated*, skips an episode only when SubNyx's own valid output
is already there; a downloaded subtitle is kept unchanged and SubNyx adds its own
file under the next free name (for example `.ar.2.srt`). *Skip when any valid
subtitle exists* also skips when a valid downloaded subtitle for this episode is
present (one for another episode, or with different cues, does not count).
*Always translate* never skips. No existing file is overwritten, renamed or
edited, and the preview uses the same decision as the run.

**One source per episode.** When an episode has several inputs (for example an
MKV with an English track plus `.en.srt`, `.en.sdh.srt` and `.ja.srt`), SubNyx
queues one: your explicit pick, else the embedded full-dialogue track in the
source language, else a matching sidecar, else other languages. SDH, forced and
signs-only tracks are not auto-picked when a full track exists. The others are
listed as **not-queued** with the reason; tick one to add it as an extra
(paid) job. **Select ready files** leaves not-queued extras unticked. Select files, choose
recursion/overwrite/run options, then start. Results and usage are durable.
Folder usage includes recorded requests from failed and stopped attempts,
even with optional reports disabled. JSON and HTML are independent. Either
selection writes a jobs CSV. The batch results JSON is saved separately.
After **Retry selected failures**, ordinary **Retry** stays within that selection.
While SubNyx submits a retry and briefly after it succeeds, **Retry**, **Retry selected
failures** and **Run again** are unavailable for that job in this tab. Wait for the
buttons to return before making another request. If the connection drops, check
Jobs and provider usage before retrying.
If all selected files succeeded, no new job starts. To retry a different failure,
open **Jobs → Details → Per-file results** on the retry job, check the remaining
files and choose **Retry selected failures**. If another file was interrupted,
use **Retry** on the original stopped job. If SubNyx cannot verify the saved
run, check the output files before starting a new job for the remaining work.
Translated subtitles are written beside each source and displayed as individual
output links. `.nyx-runs` (or a custom run metadata directory) contains manifests,
checkpoints, and reports—not the only translation result. A batch with no
QA-passing output is a failure, while valid outputs with QA findings remain
available and are explicitly marked **completed with warnings** per file.

## Review

**Review** from a completed subtitle job opens **Text only** with the files loaded.
Both editors show visible characters per second (CPS), characters on the longest
line (CPL) and line count. Each pair shows the measurement followed by its limit.
Choose **Reading speed rules** and **Style checks** before opening the review.
Reopen after changing those settings. Missing or invalid durations have no CPS.
While typing, the measurements are pending. Apply an edit or save the reviewed
copy to refresh them. These are local comparisons. Translation QA also considers
the source and can reach a different conclusion.

In **Text only**, use **QA filter → Style and readability** with search. Expand
**Local context** for nearby source lines, available speaker names and matching
approved terms in the attached glossary. This shows the local material available
for reference. It cannot establish which text was sent to a provider. Dismissals
apply to the original line. Edited text is checked again.

With video, select **Style and readability** beside **Previous** and **Next**.
Tab to either button and press Enter to cycle through matching cues in the current
track and search. Apply or discard typed changes first. Choose **All cues** to
return to ordinary navigation. OCR issues and unresolved review decisions keep
their own controls. No provider request is needed for these checks.

Choose **With video** and **Open video** to review a local movie. Pick a track
in **Subtitle to edit**. SubNyx ignores cover pictures and uses the default usable
audio stream, otherwise the first available one. A video without audio plays
silently. Browser-ready files play directly. When preparing a local copy,
SubNyx copies compatible video and converts unsupported audio to AAC. Video such
as 10-bit H.264 needs a full proxy. You can cancel preparation.

Click a cue to pause and seek, edit
its text, and apply to refresh the player immediately. Follow mode centres the
current cue until you scroll, search, or edit. Save subtitle/Save all edited write
separate UTF-8-BOM `.reviewed` files and never alter the movie or source subtitle.
If another save takes the same filename, SubNyx tries `.reviewed-2` and later
numbers. If a source has changed or validation fails, the edits stay unsaved.
Save All keeps successful copies and names the tracks still needing attention.

Use **Apply edit** before refreshing. Only applied edits have a recovery draft.
Ctrl+Z in the text box undoes typing. The Undo and Redo buttons operate on the
track. A duplicated tab cannot take over the original tab’s live session. If
the browser cannot resume the session, close playback in the original tab or
restart SubNyx and reopen the same media and subtitle. Choose a draft if prompted.
**Check recovered cues** identifies older edits whose visible text may have
changed. Compare each with the original, correct it and select **Apply edit**
before saving. Unresolved cues preview the original in the styled ASS player.

In **Jobs**, progress updates automatically. Open details stay expanded when you refresh. Pending usage means the count has not been reported. A zero means SubNyx received a zero count.

If a single-file translation fails to save, expand the job and choose **Find recovered copies**. Check the language, operation and episode before selecting a copy. SubNyx can verify the subtitle bytes but cannot confirm the original episode or track. Enter a full path with the same extension or leave the destination blank to save beside the source. Choose **Save recovered copy** and check the returned path. SubNyx keeps both the failed job and the recovery data. Existing files are preserved. A matching file counts as already saved and a different file gets a numbered neighbor. Saving a copy uses no provider requests. **Retry** can cost money.

If translation finishes but the file cannot be published, check the reported
recovery path before repeating a paid run. Settings → Data shows the protected
recovery directory. A `.recovery` file contains a completed subtitle. Keep
`.failed` in its name if present. A `.pending` file may be incomplete after
interruption. Compare its size and SHA-256 against its local JSON record when
available, and keep the file until you have checked it.

ASS/SSA uses the packaged libass worker with Liberation Sans and Noto Sans
Arabic. Unavailable families may look different. The player does not load MKV
attachments or provide full CJK coverage. Style names in your file stay intact.
If the renderer fails, the player shows plain text. SRT/VTT previews stack
simultaneous lines without styling or positioning. A cue ends at its end time.
The latest start takes focus in the list, with file order breaking ties.
A missing comparison leaves a dash. You can continue editing the primary track.
PGS/SUP remains image-based until you confirm the visible language and run
Standard SubNyx OCR; a successful OCR result becomes a new editable SRT tab.
Information help opens only from the small `i` control beside each playback
field. Playback itself makes no provider request and consumes no tokens.

Choose **Subtitle-only review** for the established source/output comparison:

Open the original and translated SRT/ASS/SSA/VTT. Optionally attach the cue-review
CSV and translation-memory SQLite file. Filter QA severity/search, edit cues in
automatic RTL/LTR fields, approve or reject memory/glossary proposals, and save.
All four input paths use native Browse buttons and their information buttons
explain the expected file and how SubNyx creates/manages translation-memory SQLite.
SubNyx writes a separate `.reviewed` UTF-8-BOM copy; it does not overwrite the first
translation. **Dismiss warning** on a cue hides that cue's QA warnings, and they
stay hidden when the same line is translated again (SubNyx stores only fingerprints
of the line and warning, never the text; a changed line shows its warnings again).
The benchmark matrix summarizes observed local job history and is
not a promise of provider quality.

## Setup and diagnostics

Setup runs sanitized first-run checks for Python, FFmpeg/FFprobe, optional
MKVToolNix, loopback binding, and database migration. It never returns keys or
media paths. Old terminal history can be cleaned by age; active/recoverable jobs
are never aged out. Diagnostics rotate locally at 1 MB with three backups and
redact configured secrets.
The Repair requirements panel shows the correct explicit Windows, macOS, or
Linux action. The browser does not silently run package managers: Windows points
to the bundled one-click/PowerShell repair installer, while macOS and Linux show
copyable operating-system commands.

## Accessibility and keyboard use

Use Tab/Shift+Tab to move through native controls, Enter/Space to activate, and
the first focusable Skip link to reach content. Focus has a high-contrast cyan
outline. Errors move focus to a text summary instead of relying on color. Status
badges always include words. Review text uses automatic direction without
rewriting the subtitle.

## Troubleshooting

- **Provider HTTP 401/403:** replace the write-only key in Provider Center.
- **Provider HTTP 404:** refresh models and choose a current model ID.
- **Playback preparation failed:** confirm FFmpeg/FFprobe readiness in Setup and
  diagnostics, close the media, and retry; include a sanitized support bundle if
  the same local remux/proxy route fails again.
- **PGS/SUP is not editable:** confirm the language visible in the images and run
  OCR; SubNyx does not silently guess/download an OCR language.
- **Not tested / needs configuration:** the route was not live-certified; provide
  the required key/endpoint or choose a tested route.
- **Needs OCR:** enable Standard SubNyx OCR and confirm the image language. DVD
  VobSub `.sub/.idx` remains unsupported; PGS/SUP is supported.
- **No subtitle track:** choose another media file or supply a synchronized
  external subtitle.
- **Wrong symbols in playback:** use the BOM-encoded SubNyx output and a player that
  honors Unicode; do not re-save it using an ANSI editor.
- **Interrupted job.** Check saved files and provider usage before choosing **Retry**. Folder retries use the prior run manifest. If the reply was lost, a manual retry could be billed again, including completed DeepL groups in the unfinished batch.
- **FFmpeg missing:** run Setup/Windows installer, then reopen SubNyx.

For evidence and limitations, consult the phase acceptance reports under
`Media test/test-runs`. Pipeline compatibility and translation quality are always
reported separately.

## Translating episodes together

In folder mode, **Files at a time** sets the maximum number of files translated together. The default is 2. Choose 1 for sequential files or up to 4 for independent episodes. The CLI option is `--episode-workers 1` through `--episode-workers 4`. GUI and agent job specifications accept the integer field `episode_workers`.

OpenRouter, OpenAI, custom OpenAI-compatible endpoints and Gemini support concurrent episodes. Each file keeps its own Smart context, translation batches, checkpoints and output. In concurrent mode each file processes one batch at a time. The files share request spacing and rate-limit backoff. A failed file is reported separately. Use resume for interrupted jobs and explicitly retry failed files.

SubNyx uses sequential files for other provider routes (including agent-assisted translation), OCR, shared series or translation memory, and files with overlapping output names. Ordinary read-only glossaries can be used concurrently.

## Checking a translation and saving corrections

Open the completed job in Text Review. Keep every cue nonempty and remove blank lines within a cue before saving. Text Review shows raw tags. Keep any markup you want in the copy. Removing the last italic or voice tag removes it from the copy. Plain ASS corrections retain leading placement and existing RTL direction. Explicit ASS overrides take precedence. For example, replace `{\an8}` with `{\an2}` to move a top-centred line to the bottom centre. Deleting the block alone keeps the original placement. Live Review protects hidden tags. Use Text Review to change ruby annotations. Each Text Review save includes all changes since opening. Save before leaving the page. Reopen review if the file changed on disk. Save writes a separate reviewed copy.

In English-to-Arabic review, a possible-name note asks you to check whether a word really refers to a person. Speaker labels can also be ordinary words, and names can have several valid Arabic spellings. The note alone leaves the draft unchanged and incurs no charge.

Selective review can correct a mistaken number or addressee. SubNyx keeps the draft when an edit introduces a number mismatch, loses a speaker or contradicts protected evidence. A reviewer can keep numbers already written as words. Optional Netflix-Arabic shortening checks for a shorter line, retained names, numbers, negation and address signals, then rechecks the revised output. Inspect flagged lines for meaning.

A failed job may list a separate `.failed` subtitle. Inspect it before retrying. A compatible checkpoint can reuse saved cues. SubNyx preserves incompatible checkpoints, including those affected by changes to how source lines or ASS fields are read. Starting fresh can incur new charges. Check provider usage first.
