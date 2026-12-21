param(
  [switch]$DesktopShortcut
)

$ErrorActionPreference = "Stop"
$FullInstaller = Join-Path $PSScriptRoot "install-windows-full.ps1"

Write-Host "SubNyx Windows setup now uses the same isolated Full installer as the one-click setup."
Write-Host "Winget, Docker, and Node.js are not required."

if ($DesktopShortcut) {
  & $FullInstaller -DesktopShortcut
} else {
  & $FullInstaller
}
