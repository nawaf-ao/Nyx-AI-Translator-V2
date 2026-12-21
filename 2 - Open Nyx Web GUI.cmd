@echo off
setlocal
title SubNyx - Web GUI

set "NYX_GUI=%LOCALAPPDATA%\Programs\Nyx-AI-Translator\runtime\Scripts\nyx-translator-gui.exe"
if not exist "%NYX_GUI%" (
  echo SubNyx is not installed yet.
  echo Double-click "1 - Install SubNyx.cmd" first.
  echo.
  pause
  exit /b 1
)

echo Opening the private SubNyx localhost interface in your browser...
echo Keep this window open while using SubNyx.
echo Press Ctrl+C or close this window to stop the local server.
echo.
"%NYX_GUI%"
exit /b %ERRORLEVEL%
