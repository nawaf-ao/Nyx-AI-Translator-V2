@echo off
setlocal
title Nyx AI Translator - Web GUI

set "NYX_GUI=%LOCALAPPDATA%\Programs\Nyx-AI-Translator\runtime\Scripts\nyx-translator-gui.exe"
if not exist "%NYX_GUI%" (
  echo Nyx is not installed yet.
  echo Double-click "1 - Install Nyx AI Translator.cmd" first.
  echo.
  pause
  exit /b 1
)

echo Opening the private Nyx localhost interface in your browser...
echo Keep this window open while using Nyx.
echo Press Ctrl+C or close this window to stop the local server.
echo.
"%NYX_GUI%"
exit /b %ERRORLEVEL%
