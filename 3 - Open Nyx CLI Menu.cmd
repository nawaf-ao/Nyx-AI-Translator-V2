@echo off
setlocal
title Nyx AI Translator - CLI Menu

set "NYX_CLI=%LOCALAPPDATA%\Programs\Nyx-AI-Translator\runtime\Scripts\nyx-translator.exe"
if not exist "%NYX_CLI%" (
  echo Nyx is not installed yet.
  echo Double-click "1 - Install Nyx AI Translator.cmd" first.
  echo.
  pause
  exit /b 1
)

"%NYX_CLI%"
echo.
echo Nyx CLI menu closed.
pause
exit /b %ERRORLEVEL%
