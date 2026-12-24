"""Exercise the private Windows launcher helpers without touching a real desktop."""

import base64
import hashlib
import os
from pathlib import Path
import subprocess

import pytest

from scripts.build_publish_staging import ROOT_FILES


ROOT = Path(__file__).resolve().parents[1]
windows = pytest.mark.skipif(os.name != "nt", reason="Windows launcher and shell-link behavior")


def test_source_launchers_ship_together_and_windows_commands_keep_the_legacy_target():
    for name, old_name in (
        ("1 - Install SubNyx.cmd", "1 - Install Nyx AI Translator.cmd"),
        ("2 - Open SubNyx Web GUI.cmd", "2 - Open Nyx Web GUI.cmd"),
        ("3 - Open SubNyx CLI Menu.cmd", "3 - Open Nyx CLI Menu.cmd"),
    ):
        assert {name, old_name} <= set(ROOT_FILES)
        assert f'"%~dp0{old_name}"' in (ROOT / name).read_text()
        old = (ROOT / old_name).read_text()
        assert "title SubNyx" in old and r"runtime\Scripts\nyx-translator" in old
    assert {"SubNyx.py", "Nyx-AI-Translator.py"} <= set(ROOT_FILES)
    full = (ROOT / "install-windows-full.ps1").read_text()
    assert full.index("Assert-NyxAliasAvailability $Venv") < full.index("Install-NyxPython312")
    assert full.index("-Create -CheckOnly") < full.index("Install-NyxPython312")


def run_helper(folder, script):
    # Pass a complete script through stdin. A caught terminating error can
    # otherwise leave PowerShell's implicit -Command exit status at 1.
    command = r"""
$ErrorActionPreference = "Stop"
. (Join-Path $env:NYX_SOURCE 'windows-install-common.ps1')
$Install = Join-Path $env:NYX_CASE 'install'
$Venv = Join-Path $Install 'runtime'
$Scripts = Join-Path $Venv 'Scripts'
$Folder = Join-Path $env:NYX_CASE 'links'
$Current = Join-Path $Folder 'SubNyx.lnk'
$Legacy = Join-Path $Folder 'Nyx AI Translator.lnk'
$Gui = Join-Path $Scripts 'nyx-translator-gui.exe'
""" + script + "\nexit 0\n"
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-Command", "& ([scriptblock]::Create([Console]::In.ReadToEnd()))"],
        input=command.encode("ascii"),
        env={**os.environ, "NYX_SOURCE": str(ROOT), "NYX_CASE": str(folder.resolve())},
        cwd=folder, capture_output=True, timeout=30, check=False,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


@windows
@pytest.mark.parametrize("name", ["legacy WSH", "SubNyx \u0645\u062c\u0644\u062f"])
def test_shortcut_upgrade_repair_and_wheel_rollback(tmp_path, name):
    case = tmp_path / name
    scripts = case / "install/runtime/Scripts"
    scripts.mkdir(parents=True)
    (scripts / "nyx-translator-gui.exe").touch()
    (scripts / "subnyx-gui.exe").touch()
    (case / "links").mkdir()
    run_helper(case, r"""
$Shell = New-NyxShortcutShell
Update-NyxShortcut $Shell $Folder $Install
if (Test-Path -LiteralPath $Current) { throw 'unrequested desktop shortcut' }
$Creator = $Shell
if ((Split-Path $env:NYX_CASE -Leaf) -eq "legacy WSH") {
  $Creator = New-Object -ComObject WScript.Shell
}
$Link = $Creator.CreateShortcut($Legacy)
$Link.TargetPath = $Gui
$Link.WorkingDirectory = $Install
$Link.Description = "Nyx AI Translator local web interface"
$Link.Save()
foreach ($Share in @('None', 'Read')) {
$Lock = [IO.File]::Open($Legacy, 'Open', 'Read', $Share)
try {
  try {
    Update-NyxShortcut $Shell $Folder $Install -Create
    throw 'ignored locked shortcut'
  } catch [IO.IOException] {
    if (Test-Path -LiteralPath $Current) { throw 'created duplicate' }
  }
} finally {
  $Lock.Dispose()
}
}
Update-NyxShortcut $Shell $Folder $Install -CheckOnly
if ((Test-Path -LiteralPath $Current) -or !(Test-Path -LiteralPath $Legacy)) { throw 'preflight wrote files' }
Update-NyxShortcut $Shell $Folder $Install
if (!(Test-Path -LiteralPath $Current) -or (Test-Path -LiteralPath $Legacy)) { throw 'migration failed' }
Update-NyxShortcut $Shell $Folder $Install -Create
""")
    links = case / "links"
    assert [path.name for path in links.iterdir()] == ["SubNyx.lnk"]
    # A wheel downgrade keeps only the legacy console script.
    (scripts / "subnyx-gui.exe").unlink()
    run_helper(case, r"""
$Shell = New-NyxShortcutShell
$Shortcut = $Shell.CreateShortcut($Current)
if ($Shortcut.TargetPath -ine $Gui -or !(Test-Path -LiteralPath $Shortcut.TargetPath)) { throw 'broken target' }
$Held = [IO.File]::Open($Current, 'Open', 'Read', 'Read')
try {
  try {
    Update-NyxShortcut $Shell $Folder $Install -Uninstall -CheckOnly
    throw 'accepted a shortcut held open without delete sharing'
  } catch [IO.IOException] {
    if (!(Test-Path -LiteralPath $Current)) { throw 'removed held shortcut' }
  }
} finally { $Held.Dispose() }
Update-NyxShortcut $Shell $Folder $Install -Uninstall -CheckOnly
if (!(Test-Path -LiteralPath $Current)) { throw 'uninstall preflight removed shortcut' }
# The uninstaller removes the runtime before removing the shortcuts.
[IO.Directory]::Move($Install, (Join-Path $env:NYX_CASE 'retired'))
Update-NyxShortcut $Shell $Folder $Install -Uninstall
""")
    assert not list(links.iterdir())


@windows
def test_fresh_shortcut_does_not_take_over_other_links(tmp_path):
    folder = tmp_path / "links"
    folder.mkdir()
    scripts = tmp_path / "install/runtime/Scripts"
    scripts.mkdir(parents=True)
    (scripts / "nyx-translator-gui.exe").touch()
    run_helper(tmp_path, r"""
$Shell = New-NyxShortcutShell
$Link = $Shell.CreateShortcut($Legacy)
$Link.TargetPath = $Gui
$Link.WorkingDirectory = $Install
$Link.Description = "Nyx AI Translator local web interface"
$Link.Arguments = "--custom"
$Link.Save()
""")
    legacy = folder / "Nyx AI Translator.lnk"
    original = legacy.read_bytes()
    run_helper(tmp_path, r"""
$Shell = New-NyxShortcutShell
Update-NyxShortcut $Shell $Folder $Install -Create
Update-NyxShortcut $Shell $Folder $Install -Uninstall
""")
    assert legacy.read_bytes() == original
    current = folder / "SubNyx.lnk"
    assert not current.exists()
    run_helper(tmp_path, r"""
$Shell = New-NyxShortcutShell
$Link = $Shell.CreateShortcut($Current)
$Link.TargetPath = Join-Path $Install 'unrelated.exe'
$Link.WorkingDirectory = $Install
$Link.Description = "SubNyx local web interface"
$Link.Save()
""")
    other = current.read_bytes()
    run_helper(tmp_path, r"""
$Shell = New-NyxShortcutShell
try {
  Update-NyxShortcut $Shell $Folder $Install -Create
  throw 'accepted foreign shortcut'
} catch {
  if ($_.Exception.Message -notlike '*unrelated SubNyx.lnk*') { throw }
}
Update-NyxShortcut $Shell $Folder $Install -Uninstall
""")
    assert current.read_bytes() == other and legacy.read_bytes() == original


@windows
def test_alias_checks_require_private_executable_and_unchanged_distribution_record(tmp_path):
    runtime = tmp_path / "install/runtime"
    scripts = runtime / "Scripts"
    scripts.mkdir(parents=True)
    info = runtime / "Lib/site-packages/nyx_ai_translator-0.22.0.dist-info"
    info.mkdir(parents=True)
    alias = scripts / "subnyx-gui.exe"
    alias.write_bytes(b"synthetic launcher")
    digest = base64.urlsafe_b64encode(hashlib.sha256(alias.read_bytes()).digest()).decode().rstrip("=")
    (info / "RECORD").write_text(f"../../Scripts/{alias.name},sha256={digest},{alias.stat().st_size}\n")
    external = tmp_path / "subnyx-mcp.cmd"
    external.write_bytes(b"@exit /b 42")
    run_helper(tmp_path, r"""
$env:Path = $Scripts
Assert-NyxAliasAvailability $Venv
$env:Path = "$Scripts;$env:NYX_CASE"
try {
  Assert-NyxAliasAvailability $Venv
  throw 'ignored PATH conflict'
} catch {
  if ($_.Exception.Message -notlike '*subnyx-mcp command is on PATH*') { throw }
}
""")
    alias.write_bytes(b"other program")
    run_helper(tmp_path, r"""
$env:Path = $Scripts
try {
  Assert-NyxAliasAvailability $Venv
  throw 'accepted unrecognized private executable'
} catch {
  if ($_.Exception.Message -notlike '*ownership of subnyx-gui.exe*') { throw }
}
""")
    assert alias.read_bytes() == b"other program" and external.read_bytes() == b"@exit /b 42"


@windows
def test_process_selection_requires_the_private_executable_or_its_python_child(tmp_path):
    # Use process records only. No real processes are stopped by this test.
    run_helper(tmp_path, r"""
$Python = Join-Path $Scripts 'python.exe'
$Base = Join-Path $env:NYX_CASE 'shared\python.exe'
$Foreign = Join-Path $env:NYX_CASE 'install-other\runtime\Scripts\subnyx.exe'
$Candidates = @(
  [pscustomobject]@{Id=1; Path=$Gui; ProcessName='nyx-translator-gui'; StartTime=1}
  [pscustomobject]@{Id=2; Path=$Python; ProcessName='python'; StartTime=2}
  [pscustomobject]@{Id=3; Path=$Base; ProcessName='python'; StartTime=3}
  [pscustomobject]@{Id=4; Path=$Base; ProcessName='python'; StartTime=1}
  [pscustomobject]@{Id=5; Path=$Base; ProcessName='python'; StartTime=5}
  [pscustomobject]@{Id=6; Path=$Foreign; ProcessName='subnyx'; StartTime=6}
  [pscustomobject]@{Id=8; Path=(Join-Path $Install 'tools\ffmpeg\ffprobe.exe'); ProcessName='ffprobe'; StartTime=8}
  [pscustomobject]@{Id=9; Path=(Join-Path $env:NYX_CASE 'outside\ffprobe.exe'); ProcessName='ffprobe'; StartTime=9}
  [pscustomobject]@{Id=7; Path=(Join-Path $Scripts 'subnyx.exe'); ProcessName='subnyx'; StartTime=7}
)
$Tree = @(
  [pscustomobject]@{ProcessId=3; ParentProcessId=2; Name='python.exe'; ExecutablePath=$Base; CommandLine="$Base $Gui"}
  [pscustomobject]@{ProcessId=4; ParentProcessId=2; Name='python.exe'; ExecutablePath=$Base; CommandLine="$Base $Gui"}
  [pscustomobject]@{ProcessId=5; ParentProcessId=6; Name='python.exe'; ExecutablePath=$Base; CommandLine="$Base $Gui"}
)
$Owned = @(Select-NyxRuntimeProcesses $Install $Candidates $Tree)
if (($Owned.Id | Sort-Object) -join ',' -ne '1,2,3,7,8') { throw 'unsafe process selection' }
""")


def test_uninstall_checks_both_shortcut_folders_and_preserves_links_on_runtime_failure():
    script = (ROOT / "uninstall-windows-full.ps1").read_text()
    stop = script.index("Stop-NyxInstalledProcesses $InstallRoot")
    remove = script.index("Remove-Item -LiteralPath $InstallRoot")
    for folder in ("StartMenu", "Desktop"):
        command = f"Update-NyxShortcut $Shell ${folder} $InstallRoot -Uninstall"
        assert script.index(command + " -CheckOnly") < stop < remove < script.index(command + "\n")

@windows
def test_reader_arriving_after_shortcut_preflight_preserves_only_old_link(tmp_path):
    (tmp_path / "links").mkdir()
    (tmp_path / "install/runtime/Scripts").mkdir(parents=True)
    (tmp_path / "install/runtime/Scripts/nyx-translator-gui.exe").touch()
    run_helper(tmp_path, r"""
$Shell = New-NyxShortcutShell
$Link = $Shell.CreateShortcut($Legacy)
$Link.TargetPath = $Gui
$Link.WorkingDirectory = $Install
$Link.Description = "Nyx AI Translator local web interface"
$Link.Save()
$OriginalTest = (Get-Command Test-NyxShortcut).ScriptBlock
function Test-NyxShortcut($Shell, $Path, $InstallRoot) {
  $Verified = & $OriginalTest $Shell $Path $InstallRoot
  if ($Path -eq $Legacy -and -not $script:Reader) {
    $script:Reader = [IO.File]::Open($Path, 'Open', 'Read', 'Read')
  }
  return $Verified
}
try {
  try {
    Update-NyxShortcut $Shell $Folder $Install -Create
    throw 'migration succeeded with locked link'
  } catch [IO.IOException] {
    if (Test-Path -LiteralPath $Current) { throw 'duplicate after late lock' }
    if (!(Test-Path -LiteralPath $Legacy)) { throw 'lost existing link' }
  }
} finally {
  if ($script:Reader) { $script:Reader.Dispose() }
}
""")
    assert [p.name for p in (tmp_path / "links").iterdir()] == ["Nyx AI Translator.lnk"]
