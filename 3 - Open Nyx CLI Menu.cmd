@echo off
setlocal
title SubNyx - CLI Menu

set "NYX_CLI=%LOCALAPPDATA%\Programs\Nyx-AI-Translator\runtime\Scripts\nyx-translator.exe"
if not exist "%NYX_CLI%" (
  echo SubNyx is not installed yet.
  echo Double-click "1 - Install SubNyx.cmd" first.
  echo.
  pause
  exit /b 1
)

"%NYX_CLI%"
set "NYX_EXIT=%ERRORLEVEL%"
echo.
echo SubNyx CLI menu closed.
pause
exit /b %NYX_EXIT%
