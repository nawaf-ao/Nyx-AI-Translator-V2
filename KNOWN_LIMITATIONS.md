# Known limitations

## Upgrading to 0.22.0

Keep the active Jobs database on a local disk. Testing on a pooled Windows volume has produced intermittent SQLite lock errors. If an operation fails, check Jobs and the saved files before resubmitting work. A provider may already have received the request.

When reviewing glossary suggestions, check the selected file and language pair before saving. A matching filename alone cannot prove which job created a glossary. Reopen review if another editor changed a file.

Older versions may queue completed files again, especially SRT files with the new `Translated by SubNyx` opening credit. Review the [rollback safeguards](docs/MIGRATION_V0.21.0.md#before-a-rollback) before submitting a folder.

The platform and provider results below describe earlier builds. They do not certify 0.22.0.
Cast replacement warnings protect edits within the current page. Save or copy drafts
before closing the tab, reloading or restarting SubNyx. Older versions may be unable to
read updated data. Keep a private pre-upgrade backup and follow the
[upgrade and rollback instructions](README.md#upgrade-an-existing-python-installation).

## Where to keep active databases

Keep Jobs history and other active SQLite databases on a local drive with
reliable file locking. On one Windows DrivePool volume, two processes
creating the same database at once produced errors and, in a separate
SQLite test, left some databases unreadable at their original paths.
Missing progress or request history can lead to repeated work or charges.
A successful retry or integrity check cannot confirm that every job was saved.

SubNyx normally keeps Jobs in the configuration folder. On Windows this
is under `%APPDATA%`. Folder translations also keep a progress database
in `.nyx-runs` beside the inputs by default. If the input folder is on
storage with uncertain locking, use the CLI option `--run-dir` to select a dedicated local
folder for a new run. Keep that same folder for resume.

After a database error, close all writers and preserve the database and
its companion files. Check saved subtitles and provider usage before
retrying. If the history is damaged, recover from a known good backup.

## Diagnostic log rotation

If multiple jobs write diagnostics at the same time, SubNyx can retain an extra log backup when it cannot confirm ownership of a file. This can use extra disk space. The observed cases showed no subtitle loss. Close SubNyx before cleaning up old logs and leave unfamiliar files alone. See [diagnostics and support](docs/DIAGNOSTICS_AND_SUPPORT.md).

## Arabic listener count

English “you” can refer to one, two or more people. SubNyx requests a review of an Arabic
dual form only when it recognizes a conflicting listener count in the same subtitle.
If the number is clear only on screen, an incorrect dual may remain in the translation.
This also applies to Best mode. Other checks can still select the cue, and a full
review still covers every eligible cue.

## Interface languages

The eight new interface translations are model-authored. Automated checks can verify catalog structure and placeholders. Native speakers have not reviewed every label. Some provider errors, operating system messages, technical identifiers and user content remain in their original language.

## File safety and platform coverage

Windows qualification covered CPython 3.12.6 on build 26300, including a
local NTFS volume and a StableBit DrivePool volume that rejected hard links.
Other Python versions on DrivePool, Linux, macOS, SMB and exFAT have no
equivalent Phase 31b evidence. A Linux type check does not exercise a filesystem.
Phase 40 separately tested automatic saves on one Windows SMB share using
CPython 3.12.6 and synthetic subtitles. File IDs from the open handle and
filesystem must agree. Other SMB servers and versions remain unverified.
When a volume cannot safely claim a new name, check the reported recovery
location. Keep private stages and recovery files away from shared players.

Local ownership records do not travel with a copied cache. Unknown files,
unverifiable partial writes, old draft receipts and ambiguous workspaces may
require manual inspection. Close all SubNyx processes and back up uncertain files.
The Windows -RemoveUserData option removes only verified settings and their
backup. Retained files, histories and recovery data need separate review.
Build release staging in a fresh, separate directory without redirected
ancestors. Even --replace cannot authorize deletion of an earlier staging tree.

- **Apple Silicon:** SubNyx 0.19.1 was exercised on a physical arm64 Mac running macOS 26.4.1 with Python 3.12 and native media tools already installed. The pip install/launch/repair/uninstall lifecycle, WebKit navigation, ten Google Free translation cases and a subtitle agent handoff passed. Intel Macs, a clean prerequisite bootstrap, real Apple Keychain storage, and a signed Mac application were not certified.
- **Linux has no one-click desktop installer.** Use a Python virtual environment
  and install FFmpeg/MKVToolNix/Tesseract through the distribution when needed.
- **Hosted services can change.** Unofficial Google Translate and anonymous
  MyMemory access may throttle, reject, or change behavior without notice.
- **Provider badges describe test history, not today's account access.** OpenAI direct
  passed live small-subtitle tests on Windows and Linux. Google Cloud Translation
  remains unverified without a key. A local OpenAI-compatible server passed a
  smoke test; arbitrary custom endpoints are not certified. Azure rejected the
  available credentials in the latest audit, and MyMemory rate-limited some jobs.
- **Model quality is not pipeline certification.** The Ollama integration works,
  but the small `qwen2.5:3b` test model produced poor Arabic and mixed-script
  text. Choose a capable model for real media.
- **OCR accuracy depends on the source.** Stylized, animated, low-resolution,
  slanted, or overlapping image subtitles can require correction. SubNyx does not
  silently claim OCR text is authoritative. When reconstruction rules change,
  SubNyx may repeat local recognition instead of reusing an older cache entry.
  A misread word can look like a name and pass without a warning.
  Check the recognized text before starting a paid translation.
- **OCR language is user-confirmed.** SubNyx can provision the selected language
  model on demand, but it does not guess image text language from PGS pixels and
  download a model without confirmation.
- **Subtitle synchronization is out of scope.** SubNyx preserves input timings; it
  does not align a badly synchronized subtitle to audio/video.
- **Provider prices are advisory.** Token counts are primary; price estimates
  depend on user-supplied/current provider rates and may change. Estimates leave
  out unpredictable retries and validation splits, so the request count can be
  higher. A full Conan episode in v0.19 Balanced: 57 requests against 33
  estimated and $0.0253 against $0.0221 (14% over: four same-batch retries with
  the exact reason and seven validation splits). The job now shows estimate vs
  actual. The Best estimate still assumes every cue is reviewed, so it is high
  for the default risky-only review ($0.047 actual against $0.068).
- **Best quality is experimental.** Its review gets stronger instructions and
  more reasoning, so it costs more, but on SubNyx's private benchmark neither change
  reduced substantive errors (with Luna as reviewer the review changed only a few
  of the wrong lines). A stronger reviewer model may do better. The review and the
  Full review switch need an OpenRouter key and only suggest; nothing is applied
  until you accept it.
- **Best review covers risky cues only by default (v0.19).** It reviews about a
  third of the cues (those with a risk signal) for less than half the old cost;
  on the dev benchmark it left the same substantive errors as Balanced, and it
  leaves many Arabic addressee lines unchanged for lack of clear evidence (normal for
  dialogue; they keep the draft and are listed only as an optional check). Set
  `general.best_review_scope` to `all` to review every cue.
- **Optional features measured without a gain stay off.** The cast sheet's
  scene list did not improve held-out results (it is an opt-in for unusual names); caching
  saved nothing at SubNyx's prompt size in the live check (logging is in place).
- **Netflix-Arabic profile warnings are guidance.** They are dialogue-only
  warnings; optional shortening is one try per line and every shortened line
  is listed for review because small nuances can be lost.
- **RTL line direction is checked in two players only.** Each RTL line is wrapped
  in an invisible RLE…PDF pair. Mixed Arabic/Latin lines showed in the right order
  in VLC (libass, the engine of Plex/Jellyfin web and Kodi) and PotPlayer, for SRT
  and ASS. TV apps and other players were not checked.
- **Rechecking an existing subtitle can produce fewer warnings.** SubNyx has
  removed genre-specific checks and reduced false alarms for shared words
  and identifiers. Rechecking leaves the subtitle unchanged. Read short
  mixed-language lines yourself, since a real omission can still go undetected.
- **Automatic quality checks are limited.** The local speaker/addressee check
  flags few known addressee/gender/role errors (about 1% on the benchmark) and
  is a precision safety net, not a guarantee. Model-graded benchmark results are
  measurements with judge uncertainty, not certification.
- **Review from Jobs opens text-subtitle and Best-on-media jobs.** For other
  media jobs and folder jobs, open Subtitle-only review and browse to the text
  subtitle that was translated.
- **Agent-assisted translation is cooperative.** It requires a compatible,
  signed-in agent to pull and return bounded batches; SubNyx never borrows or reads
  subscription credentials itself.
- **Playback review edits subtitle text only.** It intentionally does not alter
  cue timing, styles, audio, or video and is not a nonlinear video editor.
- **Playback preparation can take time and disk space.** Unsupported browser
  codecs are converted to a temporary local H.264/AAC review proxy; the GUI
  shows progress and supports cancellation and later cache cleanup.
- **DVD VobSub is not a playback-review OCR input.** PGS/SUP is supported through
  Standard SubNyx OCR; VobSub remains an honest unsupported/deferred path.
- **macOS playback:** native WebKit navigation was tested; a full movie playback, subtitle edit and save round trip was not certified on macOS.
