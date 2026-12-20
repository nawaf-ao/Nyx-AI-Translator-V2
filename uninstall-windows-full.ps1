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
        Write-Host "Removed Nyx settings file: $Name"
      }
    } catch {
      Write-Warning "Retained a settings file that could not be verified or removed."
    }
  }
}

$InstallRoot = Join-Path $env:LOCALAPPDATA "Programs\Nyx-AI-Translator"
$StartMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Nyx AI Translator.lnk"
$DesktopLink = Join-Path ([Environment]::GetFolderPath("Desktop")) "Nyx AI Translator.lnk"
$UserData = Join-Path $env:APPDATA "Nyx-AI-Translator"
$ComponentData = Join-Path $env:LOCALAPPDATA "Nyx-AI-Translator"

Remove-Item -LiteralPath $StartMenu -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $DesktopLink -Force -ErrorAction SilentlyContinue
if ($RemoveUserData) {
  Remove-NyxSavedPreferences
  Write-Host "Retained recoveries, GUI/agent job history, diagnostics, and other files at: $UserData"
} else {
  Write-Host "Retained settings and GUI/agent job history at: $UserData"
}
Write-Host "Retained OCR runtime, models, and cache under: $ComponentData"
Remove-Item -LiteralPath $InstallRoot -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "Nyx AI Translator Windows Full was removed."
