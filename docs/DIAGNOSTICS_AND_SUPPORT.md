# Diagnostics and support

## Rotation and delayed logging

SubNyx keeps local records for the active log and its rotated backups. After a
restart it checks the directory and file identities, sizes and modification
times before reusing backup names. It leaves unmatched files in place and
chooses another numeric suffix. Those preserved files can take additional space.

If the storage lock is busy or rotation is unsafe, Diagnostics shows a delay
warning. The last record and any pending warning can cross the size limit.
While rotation is delayed,
SubNyx skips further events once the log reaches that limit. If the rotation
record is locked, SubNyx may also skip an event when it cannot verify the
active file. The same handler reports the count when it can write the warning.
That count is lost if the process exits first. A disk write error can also
leave gaps in the log.

Writes can overlap when a process cannot get the lock, and records can be
lost. Keep separate operating system profiles on separate log paths so they
do not compete without shared rotation records.

If a worker cannot start and the database also refuses the status update,
the job may still appear queued. Once storage is available, stop that job
or restart SubNyx to recover it. Check the saved output and recovery paths before retrying
a paid job. Never include subtitles, pending files or recovery contents in a
support request.

SubNyx v0.15.0 records bounded technical metadata so a failed translation or
playback preparation can be
diagnosed without collecting subtitle dialogue, translations, prompts, provider
responses, credentials, configuration values, databases, or full media paths.

## Manual cleanup

Settings counts only verified inactive application logs in the default
folder, including matching rotations from earlier sessions. Cleanup keeps the folder, active
logs, installer logs, older unverified rotations and other files. A custom
log directory disables this action. After restarting SubNyx you may see no
eligible files even when older logs are present. While SubNyx rotates logs or
reads them for a support bundle, cleanup may be busy. Refresh the inventory
after that operation finishes. If cleanup starts first, support collection
waits for it to finish. Viewing Data does not reserve the logs for deletion.
Changed or unverified files stay in place.

## Find the logs

In the Web GUI, open **Setup and diagnostics** and choose **Open logs folder**.

Default locations:

- Windows: `%APPDATA%\Nyx-AI-Translator\logs`
- Linux and macOS: `${XDG_CONFIG_HOME:-~/.config}/nyx-ai-translator/logs`

SubNyx maintains:

- `nyx.log`: compact human-readable stage and state metadata.
- `nyx-events.jsonl`: versioned structured application events.
- `nyx-installer-events.jsonl`: Windows installation/repair stages when present.

Application logs rotate at 1 MB and retain three backups. Failure to create or
write the log directory never blocks translation.

## Estimate evidence and recovery

Saved estimate JSON contains counts and encoding metadata. Local encoding
inspection can still show a dialogue preview. Keep the OCR cache private.
It holds recognized subtitles, and older entries may contain source paths.
An `estimate.cleanup.failed` warning means a lock or file error prevented
cleanup. Avoid sweeping temporary folders while other estimates may be active.

For a blocked historical record, report the validation key and support ID.

The job summary can include numeric request, retry, validation, token, cache and cost counters.
Missing data and incomplete subtotals are omitted. Raw job traces mark incomplete metrics.
The translation comparison reports `cached_input_share` only when reported cached tokens and
input tokens are comparable. The fraction measures reported reuse and cannot establish savings.
A numeric cue ID alone never establishes an HTTP error.
Stop polling when `runnable` is false. Invalid nonterminal records stay in
history. Never send the raw job database or subtitle as diagnostic evidence.
Keep CLI progress files separate from application logs. A fresh `--events-jsonl`
path is required even when retrying the same idempotency key.

## Support IDs

A failed GUI job and CLI/agent failure receives a short identifier such as:

`NYX-20260725-A1B2C3D4`

The identifier correlates the visible error with safe structured events. Copy it
from the failed job card or active job panel. The ID contains no credential,
filename, or subtitle information.

## Export a support bundle

Web GUI:

1. Open **Setup and diagnostics**.
2. Review the inclusion/exclusion preview.
3. Choose a `.zip` destination.
4. Select **Export support bundle**.

Failed GUI jobs also offer **Export support bundle**, which adds only the
selected job's states, progress counts, provider/model label, usage counters,
and support ID.

CLI:

```powershell
subnyx --diagnostics
subnyx --export-support-bundle "C:\Temp\nyx-support.zip"
```

Automation may isolate logs with `--log-dir` and select `--log-level` as
`info`, `warning`, or `error`. A different level never weakens privacy rules.

## Bundle contents

The ZIP can include:

- Bounded structured application and installer events.
- SubNyx, Python, operating-system, and architecture versions.
- Boolean media/OCR dependency readiness.
- Playback route/state/progress labels and bounded cache byte counts, without
  movie names, subtitle dialogue, edit text, or full paths.
- Provider route/model/readiness labels without keys or credential-bearing URLs.
- Optional selected-job states, counts, usage, and support ID.
- Privacy declarations and a SHA-256 file manifest.

It excludes:

- API keys, tokens, passwords, authorization headers, and configuration values.
- Subtitle dialogue, translations, prompts, and provider response bodies.
- Input/output paths and media filenames.
- Translation memory, glossary, context, project content, and checkpoints.
- Playback proxy files, extracted tracks, OCR text, and recovered edit drafts.
- SQLite databases, browser state, session cookies, usernames, email addresses,
  hostnames, and IP addresses.

The exporter parses and reconstructs allowlisted structured fields. It does not
copy the raw human log or arbitrary job error messages into the bundle.

## Reporting a problem

Include:

- The support ID.
- The exported support ZIP.
- What you expected and what happened.
- Whether the input was external text, embedded text, or PGS/SUP OCR.
- For playback review, whether SubNyx chose direct, remux, or proxy preparation.

Do not send a movie, subtitle, API key, configuration file, or SubNyx database
unless a maintainer explicitly explains why it is required and how it will be
protected.
