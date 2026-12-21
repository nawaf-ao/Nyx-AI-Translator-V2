param(
  [switch]$DesktopShortcut
)

$ErrorActionPreference = "Stop"

$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\Nyx-AI-Translator"
$Venv = Join-Path $InstallRoot "runtime"
$Python = Join-Path $Venv "Scripts\python.exe"
$Gui = Join-Path $Venv "Scripts\nyx-translator-gui.exe"
$ToolsRoot = Join-Path $InstallRoot "tools"
$FfmpegRoot = Join-Path $ToolsRoot "ffmpeg"
$MkvToolNixRoot = Join-Path $ToolsRoot "mkvtoolnix"
$StartMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
$Desktop = [Environment]::GetFolderPath("Desktop")

. (Join-Path $PSScriptRoot "windows-install-common.ps1")
Initialize-NyxInstallerDiagnostics
$PackageVersion = Get-NyxPackageVersion -SourceDirectory $PSScriptRoot

trap {
  $SupportId = (
    "NYX-" + [DateTime]::UtcNow.ToString("yyyyMMdd") + "-" +
    [Guid]::NewGuid().ToString("N").Substring(0, 8).ToUpperInvariant()
  )
  Write-NyxInstallerEvent `
    -Event "installer.failed" `
    -Stage "installation" `
    -Status "failed" `
    -SupportId $SupportId `
    -Fields @{ state = "failed" }
  Write-Host ""
  Write-Host "Installation failed. Support ID: $SupportId" -ForegroundColor Red
  Write-Host $_.Exception.Message -ForegroundColor Red
  exit 1
}

function Invoke-Checked {
  param([string]$FilePath, [string[]]$Arguments)
  $PreviousErrorActionPreference = $ErrorActionPreference
  try {
    $ErrorActionPreference = "Continue"
    & $FilePath @Arguments
    $ExitCode = $LASTEXITCODE
  } finally {
    $ErrorActionPreference = $PreviousErrorActionPreference
  }
  if ($ExitCode -ne 0) { throw "$FilePath failed with exit code $ExitCode" }
}

function Stop-NyxInstalledProcesses {
  if (-not (Test-Path -LiteralPath $InstallRoot)) { return }
  $InstallPrefix = [IO.Path]::GetFullPath($InstallRoot) + "\"
  $NyxProcessNames = @(
    "nyx-translator.exe", "nyx-translator-gui.exe", "nyx-translator-mcp.exe",
    "subnyx.exe", "subnyx-gui.exe", "subnyx-mcp.exe"
  )
  # A launcher in another environment can have the same name. Require the
  # private install path even when CIM does not expose the executable path.
  $Processes = @(
    Get-Process -ErrorAction SilentlyContinue |
      Where-Object {
        $NyxProcessNames -contains ($_.ProcessName + ".exe") -and
        $_.Path -and $_.Path.StartsWith($InstallPrefix, [StringComparison]::OrdinalIgnoreCase)
      } |
      ForEach-Object {
        [pscustomobject]@{ ProcessId = $_.Id; Name = $_.ProcessName }
      }
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
      Where-Object {
        $_.ProcessId -ne $PID -and (
          ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($InstallPrefix, [StringComparison]::OrdinalIgnoreCase)) -or
          ($_.CommandLine -and $_.CommandLine.TrimStart('"').StartsWith($InstallPrefix, [StringComparison]::OrdinalIgnoreCase))
        )
      }
  ) | Sort-Object ProcessId -Unique
  if (-not $Processes) { return }

  Write-Host "Closing $(@($Processes).Count) running SubNyx process(es) before reinstall/repair..."
  foreach ($Process in $Processes) {
    Stop-Process -Id $Process.ProcessId -Force -ErrorAction SilentlyContinue
  }
  $Remaining = @($Processes)
  foreach ($Attempt in 1..20) {
    Start-Sleep -Milliseconds 250
    $Remaining = @(
      $Processes |
        Where-Object { Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }
    )
    if (-not $Remaining) { break }
  }
  if ($Remaining) {
    throw (
      "SubNyx is still running and its isolated runtime is locked. " +
      "Close SubNyx, then run the installer again."
    )
  }
}

Write-Host "SubNyx Windows Full setup"
Write-Host "Installs an isolated Python environment with GUI, Standard OCR, and agent integration dependencies."
Write-Host "Docker and Node.js are not required."
Write-NyxInstallerEvent `
  -Event "installer.started" `
  -Stage "startup" `
  -Status "started" `
  -Fields @{ operation = "install-or-repair"; version = $PackageVersion }
Write-Host ""
Write-Host "[1/4] Installing/checking requirements"

Update-NyxProcessPath
Assert-NyxAliasAvailability $Venv
$Shell = New-Object -ComObject WScript.Shell
Update-NyxShortcut $Shell $StartMenu $InstallRoot -Create -CheckOnly
Update-NyxShortcut $Shell $Desktop $InstallRoot -Create:$DesktopShortcut -CheckOnly
$PythonRuntime = Get-NyxSupportedPython
if (-not $PythonRuntime) {
  $DownloadDirectory = Join-Path $env:TEMP "nyx-ai-translator-downloads"
  New-Item -ItemType Directory -Path $DownloadDirectory -Force | Out-Null
  Install-NyxPython312 -DownloadDirectory $DownloadDirectory
  # A quiet first install can finish before the current PowerShell process
  # observes launcher/PATH registration. Probe the verified direct location
  # and refreshed discovery paths for a short bounded window.
  foreach ($Attempt in 1..15) {
    Update-NyxProcessPath
    $PythonRuntime = Get-NyxSupportedPython
    if ($PythonRuntime) { break }
    Start-Sleep -Milliseconds 500
  }
}
if (-not $PythonRuntime) {
  throw "Python 3.12 was installed but could not be located. Restart Windows, then run the one-click installer again."
}
$BasePythonPath = $PythonRuntime.Path
$PythonSelector = $PythonRuntime.Selector

$DownloadDirectory = Join-Path $env:TEMP "nyx-ai-translator-downloads"
New-Item -ItemType Directory -Path $DownloadDirectory -Force | Out-Null
if (-not (Test-Path -LiteralPath (Join-Path $FfmpegRoot "ffmpeg.exe"))) {
  Install-NyxPortableTool `
    -Uri "https://github.com/GyanD/codexffmpeg/releases/download/8.1.2/ffmpeg-8.1.2-essentials_build.zip" `
    -ExpectedSha256 "DB580001CAA24AC104C8CB856CD113A87B0A443F7BDF47D8C12B1D740584A2EC" `
    -DisplayName "FFmpeg 8.1.2 essentials" `
    -ExecutableName "ffmpeg.exe" `
    -DestinationDirectory $FfmpegRoot `
    -DownloadDirectory $DownloadDirectory
}
if (-not (Test-Path -LiteralPath (Join-Path $MkvToolNixRoot "mkvextract.exe"))) {
  Install-NyxPortableTool `
    -Uri "https://mkvtoolnix.download/windows/releases/100.0/mkvtoolnix-64-bit-100.0.zip" `
    -ExpectedSha256 "5B9F0CF3C52A2F0D9E03E3B36413D42AD6EF455D8F4EEFFB70A43E3B7DF29C00" `
    -DisplayName "MKVToolNix 100.0 portable" `
    -ExecutableName "mkvextract.exe" `
    -DestinationDirectory $MkvToolNixRoot `
    -DownloadDirectory $DownloadDirectory
}
$env:Path = "$FfmpegRoot;$MkvToolNixRoot;$env:Path"
Write-NyxInstallerEvent `
  -Event "installer.requirements.completed" `
  -Stage "requirements" `
  -Status "completed" `
  -Fields @{ component_ready = $true }

Write-Host ""
Write-Host "[2/4] Installing SubNyx in its isolated runtime"
Stop-NyxInstalledProcesses
New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null
if (Test-Path -LiteralPath $Python -PathType Leaf) {
  Write-Host "Repairing the existing isolated Python runtime..."
} elseif ($PythonSelector) {
  Invoke-Checked $BasePythonPath @($PythonSelector, "-m", "venv", $Venv)
} else {
  Invoke-Checked $BasePythonPath @("-m", "venv", $Venv)
}
Invoke-Checked $Python @(
  "-m",
  "pip",
  "install",
  "--upgrade",
  "--constraint",
  (Join-Path $PSScriptRoot "constraints\release.txt"),
  "pip",
  "setuptools"
)
$BuildSource = Join-Path $env:TEMP ("nyx-ai-translator-source-" + [Guid]::NewGuid().ToString("N"))
try {
  New-Item -ItemType Directory -Path $BuildSource -Force | Out-Null
  foreach ($FileName in @(
    "pyproject.toml",
    "README.md",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md"
  )) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $FileName) -Destination $BuildSource -Force
  }
  Copy-Item -LiteralPath (Join-Path $PSScriptRoot "constraints") -Destination $BuildSource -Recurse -Force
  Copy-Item `
    -LiteralPath (Join-Path $PSScriptRoot "nyx_ai_translator") `
    -Destination $BuildSource `
    -Recurse `
    -Force
  Copy-Item -LiteralPath (Join-Path $PSScriptRoot "docs") -Destination $BuildSource -Recurse -Force
  Copy-Item -LiteralPath (Join-Path $PSScriptRoot "agent-skills") -Destination $BuildSource -Recurse -Force
  Invoke-Checked $Python @(
    "-m",
    "pip",
    "install",
    "--constraint",
    (Join-Path $BuildSource "constraints\release.txt"),
    "$BuildSource[gui,ocr,agent]"
  )
} finally {
  Remove-Item -LiteralPath $BuildSource -Recurse -Force -ErrorAction SilentlyContinue
}
Write-NyxInstallerEvent `
  -Event "installer.application.completed" `
  -Stage "application-install" `
  -Status "completed" `
  -Fields @{ component_ready = $true; version = $PackageVersion }

Write-Host ""
Write-Host "[3/4] Installing/verifying Standard OCR runtime, English model, and SubNyx"
$OcrComponentsDir = Join-Path $env:LOCALAPPDATA "Nyx-AI-Translator\components\ocr"
$OcrBootstrap = (
  "from nyx_ai_translator.ocr.components import ensure_standard_windows_ocr; " +
  "from pathlib import Path; import sys; " +
  "runtime, model = ensure_standard_windows_ocr(" +
  "Path(sys.argv[1]), allow_download=True, allow_install=True); " +
  "print(f'Tesseract OCR: {runtime.version} ({runtime.executable})'); " +
  "print(f'Default English OCR model: {model.spec.name} ({model.path})')"
)
Invoke-Checked $Python @("-c", $OcrBootstrap, $OcrComponentsDir)
Invoke-Checked $Python @("-m", "nyx_ai_translator", "--check")
Invoke-Checked $Python @("-m", "nyx_ai_translator", "agent", "capabilities")
Remove-Item -LiteralPath $DownloadDirectory -Recurse -Force -ErrorAction SilentlyContinue
Write-NyxInstallerEvent `
  -Event "installer.verification.completed" `
  -Stage "verification" `
  -Status "completed" `
  -Fields @{ component_ready = $true }

Write-Host ""
Write-Host "[4/4] Creating shortcuts"
if (-not (Test-Path -LiteralPath $Gui -PathType Leaf)) { throw "SubNyx GUI launcher is missing." }
foreach ($FileName in @("windows-install-common.ps1", "uninstall-windows-full.ps1")) {
  Copy-Item -LiteralPath (Join-Path $PSScriptRoot $FileName) -Destination $InstallRoot -Force
}
Update-NyxShortcut $Shell $StartMenu $InstallRoot -Create
Update-NyxShortcut $Shell $Desktop $InstallRoot -Create:$DesktopShortcut
Write-NyxInstallerEvent `
  -Event "installer.completed" `
  -Stage "installation" `
  -Status "completed" `
  -Fields @{ state = "installed"; version = $PackageVersion }

Write-Host "Installed. Launch SubNyx from the Start menu."
Write-Host "Or double-click: 2 - Open SubNyx Web GUI.cmd"
Write-Host "Agent CLI: $Venv\Scripts\subnyx.exe agent capabilities"
Write-Host "MCP stdio server: $Venv\Scripts\subnyx-mcp.exe"
Write-Host "Uninstall script: $InstallRoot\uninstall-windows-full.ps1"
