param(
  [switch]$RemoveUserData
)

$ErrorActionPreference = "Stop"

function Remove-NyxSavedPreferences {
  # The profile can also contain paid work, pending jobs and user files.
  # Never enumerate recursively or follow a redirected component.
  $Root = Join-Path $env:APPDATA "Nyx-AI-Translator"
  if (-not (Test-Path -LiteralPath $Root -PathType Container)) { return }
  $Folder = Get-Item -LiteralPath $Root -Force
  while ($null -ne $Folder) {
    if ($Folder.Attributes -band [IO.FileAttributes]::ReparsePoint) {
      Write-Warning "Retained settings because a profile folder is redirected."
      return
    }
    $Folder = $Folder.Parent
  }
  foreach ($Name in @("config.json", "config.json.bak")) {
    $Path = Join-Path $Root $Name
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { continue }
    $Item = Get-Item -LiteralPath $Path -Force
    if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $Item.LinkType) { continue }
    try {
      $Config = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
      if ($Config.schema_version -and $Config.general.default_provider -and $Config.providers -and $Config.ocr) {
        Remove-Item -LiteralPath $Path -Force -ErrorAction Stop
        Write-Host "Removed SubNyx settings file: $Name"
      }
    } catch {
      Write-Warning "Retained a settings file that could not be verified or removed."
    }
  }
}

$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\Nyx-AI-Translator"
$StartMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
$Desktop = [Environment]::GetFolderPath("Desktop")
$UserData = Join-Path $env:APPDATA "Nyx-AI-Translator"
$ComponentData = Join-Path $env:LOCALAPPDATA "Nyx-AI-Translator"

. (Join-Path $PSScriptRoot "windows-install-common.ps1")
$Shell = New-NyxShortcutShell
Update-NyxShortcut $Shell $StartMenu $InstallRoot -Uninstall -CheckOnly
Update-NyxShortcut $Shell $Desktop $InstallRoot -Uninstall -CheckOnly
Stop-NyxInstalledProcesses $InstallRoot
# Keep shortcuts and preferences in place if removal fails on a locked file.
if (Test-Path -LiteralPath $InstallRoot) {
  Remove-Item -LiteralPath $InstallRoot -Recurse -Force -ErrorAction Stop
}
Update-NyxShortcut $Shell $StartMenu $InstallRoot -Uninstall
Update-NyxShortcut $Shell $Desktop $InstallRoot -Uninstall
if ($RemoveUserData) {
  Remove-NyxSavedPreferences
  Write-Host "Retained recoveries, GUI/agent job history, diagnostics, and other files at: $UserData"
} else {
  Write-Host "Retained settings and GUI/agent job history at: $UserData"
}
Write-Host "Retained OCR runtime, models, and cache under: $ComponentData"
Write-Host "SubNyx Windows Full was removed."
