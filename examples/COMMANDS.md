# Nyx command examples

[Install Nyx](../README.md#install) · [العربية](../docs/README.ar.md) · [Agent CLI and MCP](../docs/AGENT_INTEGRATION.md)

## Start with a local estimate

Open a terminal at the root of the extracted full source ZIP. Activate your Python environment. For the Windows full installer, use this PowerShell setup instead if the commands are missing.

```powershell
$scripts = Join-Path $env:LOCALAPPDATA 'Programs\Nyx-AI-Translator\runtime\Scripts'
$env:Path = "$scripts;$env:Path"
```

Replace `episode.en.ass` with the path to your own English ASS file. These checks need no key and send no dialogue.

```bash
nyx-translator --version
nyx-translator --check
nyx-translator --subtitle "episode.en.ass" --from en --to ar --provider free --estimate-only
nyx-translator agent capabilities
```

**Stop here for a preview.** Free would send dialogue to unofficial Google Translate, potentially also to MyMemory. The estimate reserves no destination. To see the original path, exact recipient details, cost basis and receipts by target, use the [agent walkthrough](../docs/AGENT_INTEGRATION.md#inspect-and-estimate-before-submission).

## Translate only after approval

Use one example at a time with files you have permission to translate. Change the paths and verify the services, model and output location before execution. On a single subtitle or video, append `--estimate-only` to preview. **`--estimate-cost` alone continues into translation.** Use the Web GUI for a folder preview.

A provider may receive dialogue, protected tokens, context, terms or speaker hints. Backups and reviewers can receive text even for a local translator. Review may send both originals and drafts. Missing prices mean unknown fees. Retries, additional languages and review can increase costs. Check [provider requirements](../docs/PROVIDER_STATUS.md) and configure credentials in Nyx. Keep them out of commands.

### One external subtitle

The Free route requires no key and uses online services. To choose just one backend, replace `free` with `free:google` or `free:mymemory`.

```bash
nyx-translator --subtitle episode.en.srt --from en --to ar --provider free --review-csv
```

### A track inside a video

Install FFmpeg with FFprobe. Confirm the track first. Even omitting `--track` can start a paid job if the selection is clear. In Bash, the backslash continues a command on the next line.

```bash
nyx-translator --video episode.mkv --track auto --subtitle-lang eng,en,und \
  --from en --to ar --provider openrouter --model openai/gpt-6-luna \
  --review-csv
```

### A folder with progress and reports

Review the selection in the GUI first. This Bash command translates with up to three parallel batches per eligible file. It can incur charges.

```bash
nyx-translator --folder "Season 01" --recursive --track auto \
  --subtitle-lang eng,en,und --from en --to ar --provider openrouter \
  --model openai/gpt-6-luna --parallel 3 --request-interval 0.5 \
  --context-memory none --resume --skip-existing --run-dir .nyx-run \
  --review-csv --review-html --report-json
```

Check the recorded paths. Subtitles are saved beside their inputs. If delivery is uncertain, check usage and [recover completed files](../docs/ADVANCED_USAGE.md#save-a-completed-translation-after-a-publication-failure) before any retry.

### Local or self-hosted providers

Install the required model or language pair first. Check that the endpoint, backup and review services are all local if you need offline translation. Choose one command.

```bash
nyx-translator --subtitle episode.en.srt --from en --to ar --provider local:ollama
nyx-translator --subtitle episode.en.srt --from en --to ar --provider local:argos
nyx-translator --subtitle episode.en.srt --from en --to ar --provider local:libretranslate
```

Other aliases include `ai:openrouter`, `ai:openai`, `ai:gemini`, `ai:deepl`, `ai:google_cloud` and `ai:azure`. See [all settings and examples](../docs/ADVANCED_USAGE.md).
