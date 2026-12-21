# Moving from Nyx AI Translator to SubNyx 0.21.0

Use your existing account and profile. **Leave the Nyx folders and keys where they are.** SubNyx reads the same settings, project files, cast, glossaries, history, checkpoints and recovery copies.

## Upgrade and verify

1. Save drafts and edited subtitles. Let jobs finish or stop them and wait for workers to exit. Close the GUI server and any agent processes. Keep a private backup of your profile, projects and work, plus the previous installer. See [what to back up](ADVANCED_USAGE.md#upgrade-an-existing-python-installation).
2. Get `SubNyx-0.21.0-Public-Source.zip` from [GitHub Releases](https://github.com/nawaf-ao/SubNyx-AI-Subtitle-Translator/releases/latest), verify the published SHA-256 and extract it to a fresh folder. Follow the [Windows quick start](../WINDOWS_QUICK_START.md) or [Python installation steps](../README.md#install). For a wheel upgrade keep your current extras and use [the local wheel](ADVANCED_USAGE.md#install-or-repair-a-local-wheel).
3. Check `subnyx --version` and `subnyx --check` in the intended environment. On Windows Full, use [the private launcher](../WINDOWS_QUICK_START.md#run-the-tool). Verify version 0.21.0, saved providers and project settings, then review Jobs and saved results before resuming. If the profile looks empty, check the user account and profile path first.

## Which names change?

| Action | Preferred | Still supported |
|---|---|---|
| Terminal menu and CLI | `subnyx` | `nyx-translator` |
| Web GUI | `subnyx-gui` | `nyx-translator-gui` |
| MCP over stdio | `subnyx-mcp` | `nyx-translator-mcp` |
| Run from source | `python SubNyx.py` | `python Nyx-AI-Translator.py` and `python -m nyx_ai_translator` |
| Windows setup | `1 - Install SubNyx.cmd` | `1 - Install Nyx AI Translator.cmd` |
| Windows GUI | `2 - Open SubNyx Web GUI.cmd` | `2 - Open Nyx Web GUI.cmd` |
| Windows menu | `3 - Open SubNyx CLI Menu.cmd` | `3 - Open Nyx CLI Menu.cmd` |

Keep the Windows launchers together. The full installer checks for command conflicts and uses `%LOCALAPPDATA%\Programs\Nyx-AI-Translator`. It migrates its own shortcuts to **SubNyx**. They target the private `nyx-translator-gui.exe` so the launcher is still present after a wheel downgrade.

The Python distribution stays `nyx-ai-translator`. The import, wheel and source distribution use `nyx_ai_translator`. Windows keeps `%APPDATA%\Nyx-AI-Translator` and `%LOCALAPPDATA%\Nyx-AI-Translator`. macOS and Linux keep `~/.config/nyx-ai-translator` or the configured XDG location. Keyring entries, `NYX_*` variables, `.nyx-project` folders, Docker volumes, JSON identifiers such as `nyx_version`, the MCP server identity and `nyx_*` tools keep their names.

Point new download scripts at the [release page](https://github.com/nawaf-ao/SubNyx-AI-Subtitle-Translator/releases/latest) or pin the intended tag and asset filename. A latest-release URL ending in an older ZIP name cannot identify the new ZIP.

## Opening credits

When enabled, the default credit reads `Translated by SubNyx` at the top center for the first three seconds. Existing subtitles stay as saved. The new reader recognizes the earlier shipped labels in their expected credit structure. A name appearing in dialogue does not establish ownership.

The saved credit setting can remain absent or retain an earlier default. SubNyx resolves the wording when it uses that setting. Custom labels and the disabled option remain available. An exact copy of a shipped default, after trimming outer whitespace, is indistinguishable from that default in saved settings. The comparison is case-sensitive. Use distinct wording to keep a custom label, or specify the text for a single job.

An editor may still show `Nyx Translator` in the ASS actor field. Leave that field, `nyx-translator-credit`, `nyx-translator-note` and `NYX-TRANSLATION` in place. These markers help readers recognize the credit and align the dialogue.

## Before a rollback

1. Save new work separately and [restore the matching backup](ADVANCED_USAGE.md#roll-back-safely). Use the previous verified wheel in a separate environment and the older command names. If using the old Windows installer, check both shortcut locations first. Older installers can overwrite same-named shortcuts. Keep the current uninstaller and its companion script together when removing Windows Full.
2. **Keep overwrite off and exclude completed translations from resubmission.** Version 0.20.4 does not know the new SRT label. A receipt is a local record tied to the saved contents. Editing the file can invalidate it, and copying a subtitle to another profile leaves the record behind. Check even when you expect a receipt. Custom or disabled SRT credits can also depend on local records. Never edit dialogue or invent receipts to make a file look recognized.
3. Open a copy and compare the first spoken line and the final line with their original timings. Standard ASS, SSA and WebVTT files retain their recognition markers. Check abbreviated ASS and SSA event formats separately because they can omit identifying fields. If the older reader counts the credit as dialogue, leave that file out of the batch.
4. Preview the folder for each target before sending dialogue. On the older version, run `nyx-translator agent inspect --input "Season 01" --recursive --to ar --existing-subtitles nyx-only` with your own folder and target. Check every queue decision and any truncation. A repeat request can incur another charge.

`nyx-only` skips recognized complete output. `any-valid` can also skip a different valid translation. `never-skip` can queue a completed file again. A skip rule cannot replace a review of ambiguous or incomplete files. Keep both sets of backups until the saved work is reconciled.
