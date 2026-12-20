# Windows Quick Start

## Before retrying or removing files

Check the reported subtitle and each report path first. Nyx numbers occupied
names. Keep the completed recovery file if publishing failed. Follow the
[save-only recovery steps](README.md#when-a-job-goes-wrong)
before retrying a paid translation. Keep the original
checkpoint and matching playback drafts for resume. In Settings → Data,
review the count of preserved items before confirming. Keep the local profile
when moving media. Removing verified settings with -RemoveUserData leaves
recoveries, history and OCR storage in place.

If Python is not found, your Windows machine does not have Python on PATH or Microsoft Store aliases are intercepting it.

## One-click setup — recommended

For an upgrade or repair, first [save your work, stop Nyx and back up your profile](README.md#upgrade-an-existing-python-installation). Extract the new full source ZIP into a fresh folder and run the installer there. Keep the old installer and backup for rollback.

Open the Nyx folder and double-click:

```text
1 - Install Nyx AI Translator.cmd
```

That single file:

1. Installs/checks Python and downloads verified portable FFmpeg/MKVToolNix builds.
2. Installs Nyx with the web GUI and Standard OCR support in an isolated folder.
3. Extracts the verified OCR runtime and installs the default English OCR model without administrator access.
4. Runs the Nyx requirement check and creates Start-menu and desktop shortcuts.
5. Opens Nyx in the browser when installation finishes.

The Python launcher may already exist even when Python itself is not installed.
Nyx checks its supported versions silently and installs Python 3.12 when none is
available; messages such as `No runtime installed that matches 3.12` are handled
as a normal missing-requirement result.
Clean x64 and ARM64 systems use the matching official Python 3.12 installer;
both downloads are pinned and SHA-256 verified before execution.

Windows 11 ARM64 uses native ARM64 Python and built-in x64 emulation for the
pinned FFmpeg, MKVToolNix, Tesseract, and 7-Zip components. Nyx retries bounded
short-lived `WinError 5`, 32, and 33 failures that can remain briefly after an
emulated helper process exits.

The OCR payload is copied into a new staging directory beside the final runtime
before an atomic rename. This makes installed files inherit the current user's
Nyx component permissions instead of carrying temporary extractor ACLs into
`%LOCALAPPDATA%`.

The repaired installer uses a `-nyx2` managed-runtime layout. Repair runs bypass
an unreadable legacy OCR runtime without taking ownership of it, weakening its
permissions, or deleting it.

The Full installer provisions the pinned, checksum-verified `eng.traineddata`
model because English is the GUI's default visible image language. Other OCR
languages remain opt-in: enable **Allow Nyx-managed OCR components/language
model download if missing** for the job before Nyx downloads their pinned
models.

The one-click installer does not depend on Winget, Docker, or Node.js. On a
fresh Windows system, the first run can download roughly 420 MB, including
Python, the Lingua language detector, FFmpeg, MKVToolNix, and the managed
Tesseract OCR runtime and default English model. It does not require administrator privileges. Component
downloads are checksum-verified before use.

For custom OCR storage, choose a dedicated local folder. Nyx verifies the installer
and extractor again and keeps protected copies open while unpacking. If a runtime
folder is already occupied, Nyx preserves it. Inspect the existing installation
or choose another folder before retrying.

Nyx cannot download missing runtime packages into a folder it cannot register,
such as Downloads, a redirected folder or a location overlapping protected data.
Use the default location or a new dedicated local folder in that case.

Use **Settings → Data** to clean registered cache and download files under
`.nyx-ocr-v1`. Close active OCR jobs first. Older custom files, unknown partial
downloads, installed runtimes and models stay protected. Download and runtime
installation permissions are separate. **Help → Tools** asks for its own confirmation.

FFmpeg and MKVToolNix stay inside:

```text
%LOCALAPPDATA%\Programs\Nyx-AI-Translator\tools
```

They do not modify the global Windows PATH and are removed with Nyx. Running the
installer again reuses the installed requirements and safely repairs the Nyx
runtime without downloading the media tools again.

After installation, use:

```text
2 - Open Nyx Web GUI.cmd
3 - Open Nyx CLI Menu.cmd
```

You can also launch **Nyx AI Translator** from the Start menu or desktop.

## PowerShell setup alternative

Open PowerShell in this folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
```

Then close and reopen PowerShell.

This compatibility command now delegates to the same isolated Windows Full
installer as the one-click file. It does not use Winget, Docker, or Node.js,
so both documented Windows installation methods follow one tested path.

For the same isolated **Windows Full** installation from PowerShell, run:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-windows-full.ps1
```

Add `-DesktopShortcut` if you also want a desktop shortcut.

## Run the tool

For a one-click or Windows Full installation, check the private runtime in PowerShell.
For this candidate, expect version 0.20.3.

```powershell
$nyx = "$env:LOCALAPPDATA\Programs\Nyx-AI-Translator\runtime\Scripts\nyx-translator.exe"
& $nyx --version
& $nyx --check
```

Open the GUI or CLI with the shortcuts above. After an upgrade, use the address printed by the new server. Save or copy any drafts before refreshing a tab. Reload normally first, then use Ctrl+F5 if the old interface persists.

For a manual install, compatibility alternatives remain available:

```powershell
py -3 -m nyx_ai_translator --check
.\run-windows.bat --check
.\run-gui-windows.bat
```

The batch launcher tries `py -3` first, then `python`.

## Manual install

The commands below are only for a manual system-wide setup. The recommended
one-click installer above does not use Winget.

```powershell
winget install Python.Python.3.11
winget install Gyan.FFmpeg
winget install MoritzBunkus.MKVToolNix
```

Then reopen PowerShell and run:

```powershell
py -3 -m pip install ".[gui,agent]"
nyx-translator --check
nyx-translator
nyx-translator-gui
```

## Microsoft Store Python problem

If you see:

```text
Python was not found; run without arguments to install from the Microsoft Store...
```

Fix:

1. Windows Settings
2. Apps
3. Advanced app settings
4. App execution aliases
5. Turn OFF:
   - `python.exe`
   - `python3.exe`
6. For a manual setup, install Python from python.org or Winget. For the
   recommended one-click setup, simply run the installer again.
7. Reopen PowerShell.

## Embedded subtitle requirement

Embedded video mode requires:

```powershell
ffprobe -version
ffmpeg -version
```

The one-click installation keeps these tools private to Nyx, so they might not
appear in a normal PowerShell PATH. Use this instead:

```powershell
& "$env:LOCALAPPDATA\Programs\Nyx-AI-Translator\runtime\Scripts\nyx-translator.exe" --check
```

If embedded subtitle mode is unavailable there, run the one-click installer
again to repair the bundled tools.

## Uninstall Windows Full

Run the copied uninstaller from `%LOCALAPPDATA%\Programs\Nyx-AI-Translator`:

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\Nyx-AI-Translator\uninstall-windows-full.ps1"
```

By default it keeps provider settings and job history. Use `-RemoveUserData`
to remove verified Nyx settings and their backup. Recoveries, job history,
diagnostics, OCR components and unverified files stay on disk.
