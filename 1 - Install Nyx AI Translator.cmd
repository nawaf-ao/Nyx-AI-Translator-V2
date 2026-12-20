@echo off
setlocal
cd /d "%~dp0"
title Nyx AI Translator - Install

echo ============================================================
echo Nyx AI Translator one-click installer
echo ============================================================
echo.
echo Step 1 installs/checks the Windows requirements.
echo Step 2 installs Nyx in an isolated folder.
echo Step 3 verifies the installation.
echo Step 4 creates Start-menu and desktop shortcuts.
echo.

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows-full.ps1" -DesktopShortcut
if errorlevel 1 (
  echo.
  echo Installation failed. Read the error above, then run this file again.
  pause
  exit /b 1
)

set "NYX_GUI=%LOCALAPPDATA%\Programs\Nyx-AI-Translator\runtime\Scripts\nyx-translator-gui.exe"
if not exist "%NYX_GUI%" (
  echo.
  echo Installation finished, but the Nyx GUI launcher was not found:
  echo %NYX_GUI%
  pause
  exit /b 1
)

echo.
echo Installation complete. Opening Nyx in your browser...
echo Keep this window open while using Nyx.
echo Press Ctrl+C or close this window to stop the local Nyx server.
echo.
"%NYX_GUI%"
exit /b %ERRORLEVEL%
