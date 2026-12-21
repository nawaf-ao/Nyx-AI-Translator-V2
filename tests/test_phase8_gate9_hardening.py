from __future__ import annotations

import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nyx_ai_translator import core
from nyx_ai_translator.gui.app import create_app
from nyx_ai_translator.gui.contracts import GUI_SCHEMA_VERSION, GuiJobSpec, JobState
from nyx_ai_translator.gui.jobs import GUI_DB_SCHEMA_VERSION, GuiJobService, JobRecord
from nyx_ai_translator.gui.launcher import configure_rotating_log


def config(secret: str = "") -> dict:
    value = core.default_config()
    value["providers"]["openrouter"].update(enabled=True, api_key=secret, model="test-model")
    return value


def test_upgrade_safe_database_schema_and_stale_terminal_cleanup(tmp_path: Path) -> None:
    db = tmp_path / "jobs.sqlite3"
    connection = sqlite3.connect(db)
    connection.execute("CREATE TABLE gui_schema (version INTEGER NOT NULL)")
    connection.execute("INSERT INTO gui_schema VALUES (1)")
    connection.execute("""
        CREATE TABLE gui_jobs (
            id TEXT PRIMARY KEY, spec_json TEXT NOT NULL, state TEXT NOT NULL,
            message TEXT NOT NULL, progress_current INTEGER, progress_total INTEGER,
            output_path TEXT, report_path TEXT, error TEXT NOT NULL,
            usage_json TEXT NOT NULL, artifacts_json TEXT NOT NULL, events_json TEXT NOT NULL,
            created_at REAL NOT NULL, updated_at REAL NOT NULL
        )
    """)
    connection.commit()
    connection.close()

    source = tmp_path / "source.en.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    service = GuiJobService(lambda: config(), db_path=db)
    try:
        assert service.schema_version == GUI_DB_SCHEMA_VERSION
        columns = {row[1] for row in service._db.execute("PRAGMA table_info(gui_jobs)")}
        assert "batch_results_json" in columns
        old = JobRecord("old", GuiJobSpec(input_path=str(source), target_languages=("ar",)), state=JobState.COMPLETED)
        active = JobRecord("active", GuiJobSpec(input_path=str(source), target_languages=("ar",)), state=JobState.TRANSLATING)
        service._jobs.update({"old": old, "active": active})
        service._persist(old)
        service._persist(active)
        stale = time.time() - 100 * 86400
        service._db.execute("UPDATE gui_jobs SET updated_at=?", (stale,))
        service._db.commit()
        assert service.cleanup_stale_jobs(max_age_days=90) == 1
        assert service.get("old") is None
        assert service.get("active") is not None
    finally:
        service.shutdown()


def test_rotating_gui_log_redacts_configured_secrets(tmp_path: Path) -> None:
    secret = "gate9-super-secret-value"
    path = configure_rotating_log(tmp_path, config(secret))
    logger = logging.getLogger("nyx.gui")
    logger.warning("provider failure used %s", secret)
    for handler in logger.handlers:
        handler.flush()
    text = path.read_text(encoding="utf-8")
    assert secret not in text
    assert "REDACTED" in text
    assert logger.handlers[0].maxBytes == 1_000_000
    assert logger.handlers[0].backupCount == 3


def test_sanitized_diagnostics_setup_and_accessibility_shell(tmp_path: Path) -> None:
    secret = "gate9-hidden-api-key"
    media_path = str(tmp_path / "private-media-name.mkv")
    app = create_app(session_token="gate9", config_loader=lambda: config(secret), job_db_path=tmp_path / "gui.sqlite3")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        page = client.get("/").text
        response = client.get("/api/diagnostics")
        cleanup = client.post(
            "/api/jobs/cleanup",
            json={"max_age_days": 90, "confirmed": True},
        )
    assert response.status_code == 200 and cleanup.status_code == 200
    serialized = response.text
    assert secret not in serialized and media_path not in serialized
    assert response.json()["loopback_only"] is True
    assert response.json()["database_schema_version"] == GUI_DB_SCHEMA_VERSION
    assert response.json()["gui_schema_version"] == GUI_SCHEMA_VERSION
    assert 'class="skip-link"' in page
    assert 'id="mainContent"' in page
    assert 'id="errorSummary"' in page and 'role="alert"' in page
    assert 'id="setupView"' in page and "Clean stale history" in page
    assert "Not tested by SubNyx" in page and "may fail" in page


def test_diagnostics_surfaces_safe_configuration_recovery_warning(tmp_path: Path) -> None:
    def recovered_config() -> dict:
        value = config("must-not-appear")
        value["_runtime"] = {"config_warning": "Nyx ignored invalid configuration JSON"}
        return value

    app = create_app(
        session_token="gate9-config-warning", config_loader=recovered_config,
        job_db_path=tmp_path / "gui.sqlite3",
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.get("/")
        result = client.get("/api/diagnostics").json()
    assert result["config_recovery_warning"] == "Nyx ignored invalid configuration JSON"
    assert "must-not-appear" not in json.dumps(result)


def test_packaging_metadata_and_windows_full_scripts_exist() -> None:
    root = Path(__file__).parents[1]
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    standard = (root / "install-windows.ps1").read_text(encoding="utf-8")
    full = (root / "install-windows-full.ps1").read_text(encoding="utf-8")
    install_common = (root / "windows-install-common.ps1").read_text(encoding="utf-8")
    uninstall = (root / "uninstall-windows-full.ps1").read_text(encoding="utf-8")
    one_click = (root / "1 - Install Nyx AI Translator.cmd").read_text(encoding="utf-8")
    web_launcher = (root / "2 - Open Nyx Web GUI.cmd").read_text(encoding="utf-8")
    cli_launcher = (root / "3 - Open Nyx CLI Menu.cmd").read_text(encoding="utf-8")
    assert f'version = "{core.VERSION}"' in pyproject
    assert 'gui = [' in pyproject and 'nyx-translator-gui = ' in pyproject
    assert "install-windows-full.ps1" in standard
    assert "Winget, Docker, and Node.js are not required" in standard
    assert "winget install" not in standard
    assert "Invoke-Expression" not in standard
    assert "[gui,ocr,agent]" in full and "New-NyxShortcutShell" in full
    assert "IShellLinkW" in install_common
    assert "nyx-ai-translator-source-" in full
    assert "function Stop-NyxInstalledProcesses" in install_common
    assert "Get-CimInstance Win32_Process" in install_common
    assert '"nyx-translator-gui.exe"' in full
    assert '"subnyx-gui.exe"' in full
    assert '$Targets -contains $Process.Path' in install_common
    assert '$Redirectors[[int]$Child.ParentProcessId]' in install_common
    assert 'Closing $(@($Processes).Count) running SubNyx process(es)' in install_common
    assert "foreach ($Attempt in 1..20)" in install_common
    assert "Stop-NyxInstalledProcesses $InstallRoot\nNew-Item -ItemType Directory" in full
    assert uninstall.index("Stop-NyxInstalledProcesses $InstallRoot") < uninstall.index("Remove-Item -LiteralPath $InstallRoot")
    assert "Repairing the existing isolated Python runtime" in full
    assert "Test-Path -LiteralPath $Python -PathType Leaf" in full
    assert "its isolated runtime is locked" in install_common
    assert 'Copy-Item `\n    -LiteralPath (Join-Path $PSScriptRoot "nyx_ai_translator")' in full
    assert '"THIRD_PARTY_NOTICES.md"' in full
    assert '"$BuildSource[gui,ocr,agent]"' in full
    assert '"docs"' in full and '"agent-skills"' in full
    assert '"agent", "capabilities"' in full
    assert "nyx-translator-mcp.exe" in full
    assert "Docker and Node.js are not required" in full
    assert "[1/4] Installing/checking requirements" in full
    assert "python.org/ftp/python/3.12.10" in install_common
    assert "python-3.12.10-arm64.exe" in install_common
    assert "377AC8FD478987940088E879441E702A71B53164D2A1E6F1D51FF77A7E470258" in install_common
    assert "currently supports x64 Windows" not in install_common
    assert "https://github.com/GyanD/codexffmpeg/releases/download/8.1.2/ffmpeg-8.1.2-essentials_build.zip" in full
    assert "https://www.gyan.dev/ffmpeg/builds/packages/" not in full
    assert "mkvtoolnix-64-bit-100.0.zip" in full
    assert "Ensure-NyxWingetPackage" not in full
    assert "Test-NyxPythonCommand" in install_common and "NativeCommandError" in install_common
    assert "Invoke-NyxDownloadFile" in install_common and "Install-NyxPortableTool" in install_common
    assert "curl.exe" in install_common and "--retry 8" in install_common
    assert "--retry-all-errors" not in install_common
    assert "--retry-connrefused" in install_common
    assert "--ssl-revoke-best-effort" in install_common
    assert "Update-NyxProcessPath" in full and "Get-NyxSupportedPython" in install_common
    assert "ensure_standard_windows_ocr" in full
    assert "Default English OCR model" in full
    assert "allow_download=True, allow_install=True" in full
    assert "Update-NyxShortcut $Shell $StartMenu $InstallRoot -Create" in full
    assert "Update-NyxShortcut $Shell $Desktop $InstallRoot -Create:$DesktopShortcut" in full
    assert "[IO.Directory]::CreateDirectory($Folder)" in install_common
    assert "Update-NyxShortcut $Shell $StartMenu $InstallRoot -Uninstall" in uninstall
    assert "Update-NyxShortcut $Shell $Desktop $InstallRoot -Uninstall" in uninstall
    assert "Test-NyxAdministrator" not in full
    assert "-Verb RunAs" not in full
    assert "User Account Control prompt" not in full
    assert "install-windows-ocr-runtime.ps1" not in full
    assert "RemoveUserData" in uninstall and "Retained settings and GUI/agent job history" in uninstall
    assert 'Join-Path $env:LOCALAPPDATA "Nyx-AI-Translator"' in uninstall
    assert "OCR runtime, models, and cache" in uninstall
    assert (root / "run-gui-windows.bat").is_file()
    assert "install-windows-full.ps1" in one_click and "-DesktopShortcut" in one_click
    assert "administrator approval" not in one_click
    assert "nyx-translator-gui.exe" in one_click and "nyx-translator-gui.exe" in web_launcher
    assert "nyx-translator.exe" in cli_launcher


@pytest.mark.skipif(sys.platform != "win32", reason="Windows installer certification")
def test_windows_python_probe_treats_missing_launcher_runtime_as_unavailable(tmp_path: Path) -> None:
    root = Path(__file__).parents[1]
    helper = root / "windows-install-common.ps1"
    # Exercise a real stderr and nonzero exit under Windows PowerShell, even
    # when the installer deliberately left out the optional Python launcher.
    launcher = tmp_path / "missing runtime.cmd"
    launcher.write_text(
        '@echo off\n'
        '>>"%~dp0selectors.txt" echo %1\n'
        'echo Requested Python version is not installed 1>&2\n'
        'exit /b 103\n',
        encoding="ascii",
    )
    command = r"""
        $ErrorActionPreference = 'Stop'
        . $env:NYX_TEST_HELPER
        # Probe any installed launcher before isolating discovery. Never opt
        # into installing a missing runtime from the test process.
        $env:PYLAUNCHER_ALLOW_INSTALL = $null
        $env:PYLAUNCHER_ALWAYS_INSTALL = $null
        $env:PYTHON_MANAGER_AUTOMATIC_INSTALL = 'false'
        $native = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue
        if ($native) {
            if (Test-NyxPythonCommand -FilePath $native.Source -Arguments @('-3.99','-c','import sys')) {
                throw 'Installed launcher accepted a missing runtime'
            }
        }
        $env:Path = $env:NYX_TEST_ROOT
        $env:LOCALAPPDATA = $env:NYX_TEST_ROOT
        $env:ProgramFiles = $env:NYX_TEST_ROOT
        ${env:ProgramFiles(x86)} = $env:NYX_TEST_ROOT
        if ($null -ne (Get-NyxSupportedPython)) { throw 'Unexpected Python on empty search path' }

        # Control discovery only. The installer must run each native probe.
        function Get-Command {
            param($Name)
            if ($Name -eq 'py.exe') { return [pscustomobject]@{ Source = $env:NYX_TEST_LAUNCHER } }
            if ($Name -eq 'python.exe' -and $script:allowDirect) {
                return [pscustomobject]@{ Source = $env:NYX_TEST_PYTHON }
            }
        }
        $script:allowDirect = $false
        if (Test-NyxPythonCommand -FilePath $env:NYX_TEST_LAUNCHER -Arguments @('-3.99','-c','import sys')) {
            throw 'Missing runtime was accepted'
        }
        if ($null -ne (Get-NyxSupportedPython)) { throw 'Unusable launcher was selected' }
        $script:allowDirect = $true
        $selected = Get-NyxSupportedPython
        if ($selected.Path -ne $env:NYX_TEST_PYTHON -or $null -ne $selected.Selector) {
            throw 'Direct Python was not selected'
        }
        if ($ErrorActionPreference -ne 'Stop') { throw 'Installer error policy changed' }
        Write-Output 'missing-runtime-handled'
    """
    result = subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-Command", command],
        env=dict(os.environ, NYX_TEST_HELPER=str(helper), NYX_TEST_ROOT=str(tmp_path),
                 NYX_TEST_LAUNCHER=str(launcher), NYX_TEST_PYTHON=sys.executable),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "missing-runtime-handled" in result.stdout
    assert (tmp_path / "selectors.txt").read_text(encoding="ascii").splitlines() == [
        "-3.99", "-3.12", "-3.11", "-3.13", "-3.12", "-3.11", "-3.13",
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows installer certification")
def test_windows_arm64_python_bootstrap_selects_verified_native_installer(tmp_path: Path) -> None:
    root = Path(__file__).parents[1]
    helper = root / "windows-install-common.ps1"
    command = (
        "$ErrorActionPreference='Stop'; "
        f". '{helper}'; "
        "$env:PROCESSOR_ARCHITECTURE='ARM64'; "
        "$env:PROCESSOR_ARCHITEW6432=''; "
        "function Invoke-NyxDownloadFile { "
        "param($Uri,$Destination,$ExpectedSha256,$DisplayName); "
        "[pscustomobject]@{Uri=$Uri;Destination=$Destination;Hash=$ExpectedSha256;Name=$DisplayName} "
        f"| ConvertTo-Json -Compress | Set-Content -LiteralPath '{tmp_path / 'arm64.json'}' -Encoding UTF8 "
        "}; "
        "function Start-Process { "
        "$process=[pscustomobject]@{ExitCode=0}; "
        "$process | Add-Member -MemberType ScriptMethod -Name WaitForExit "
        "-Value { param($Milliseconds) $true }; $process }; "
        "function Update-NyxProcessPath {}; "
        f"Install-NyxPython312 -DownloadDirectory '{tmp_path}'; "
        "Write-Output 'arm64-bootstrap-selected'"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    selected = json.loads((tmp_path / "arm64.json").read_text(encoding="utf-8-sig"))
    assert selected["Uri"].endswith("/python-3.12.10-arm64.exe")
    assert selected["Hash"] == "377AC8FD478987940088E879441E702A71B53164D2A1E6F1D51FF77A7E470258"
    assert "official ARM64 installer" in selected["Name"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows installer certification")
def test_windows_winget_requirement_install_is_silent_and_noninteractive(tmp_path: Path) -> None:
    root = Path(__file__).parents[1]
    helper = root / "windows-install-common.ps1"
    marker = tmp_path / "winget-arguments.txt"
    fake_winget = tmp_path / "winget.cmd"
    fake_winget.write_text(
        "@echo off\r\n"
        'if /I "%1"=="install" (\r\n'
        f'  echo %*>"{marker}"\r\n'
        "  exit /b 0\r\n"
        ")\r\n"
        "exit /b 1\r\n",
        encoding="ascii",
    )
    command = (
        "$ErrorActionPreference='Stop'; "
        f". '{helper}'; "
        f"Ensure-NyxWingetPackage -WingetPath '{fake_winget}' "
        "-PackageId 'Example.AlreadyInstalled' -DisplayName 'Example package'; "
        "Write-Output 'already-installed-handled'"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "already-installed-handled" in result.stdout
    arguments = marker.read_text(encoding="ascii").lower()
    assert arguments.startswith("install ")
    assert "--source winget" in arguments
    assert "--silent" in arguments
    assert "--disable-interactivity" in arguments
    assert "--architecture x64" in arguments


@pytest.mark.skipif(sys.platform != "win32", reason="Windows installer certification")
def test_windows_winget_no_upgrade_hresult_is_success() -> None:
    root = Path(__file__).parents[1]
    helper = root / "windows-install-common.ps1"
    command = (
        "$ErrorActionPreference='Stop'; "
        f". '{helper}'; "
        "if(-not (Test-NyxWingetNoActionExitCode -ExitCode -1978335189)){exit 2}; "
        "if(Test-NyxWingetNoActionExitCode -ExitCode 1){exit 3}; "
        "Write-Output 'winget-no-upgrade-handled'"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "winget-no-upgrade-handled" in result.stdout
