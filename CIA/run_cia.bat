@echo off
setlocal EnableExtensions
title CIA - Dashboard
cd /d "%~dp0"
set "CIA_HOME=%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] CIA is not installed yet. Double-click install.bat first.
  pause
  exit /b 1
)
echo Starting the CIA dashboard (localhost only). Keep this window open while you use CIA.
echo To stop CIA: close this window, press Ctrl+C, or run stop_cia.bat
echo.
".venv\Scripts\python.exe" -m cia serve --open %*
if errorlevel 1 (
  echo.
  echo [ERROR] CIA stopped with an error. Details are in logs\cia.log
  pause
  exit /b 1
)
exit /b 0
