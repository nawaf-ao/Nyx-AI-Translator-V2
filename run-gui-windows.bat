@echo off
setlocal
cd /d "%~dp0"

where nyx-translator-gui >nul 2>nul
if %ERRORLEVEL%==0 (
  nyx-translator-gui %*
  exit /b %ERRORLEVEL%
)

where py >nul 2>nul
if %ERRORLEVEL%==0 (
  py -3 -m nyx_ai_translator.gui.launcher %*
  exit /b %ERRORLEVEL%
)

where python >nul 2>nul
if %ERRORLEVEL%==0 (
  python -m nyx_ai_translator.gui.launcher %*
  exit /b %ERRORLEVEL%
)

echo SubNyx GUI requires Python 3.11+ and the GUI extra.
echo Run: powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
exit /b 1
