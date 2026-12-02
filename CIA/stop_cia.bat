@echo off
setlocal EnableExtensions
title CIA - Stop
cd /d "%~dp0"
set "CIA_HOME=%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] CIA is not installed in this folder.
  pause
  exit /b 1
)
rem Stops the dashboard and asks running analyses to stop gracefully (they stay resumable).
rem Use "stop_cia.bat --keep-analyses" to stop only the dashboard.
".venv\Scripts\python.exe" -m cia stop %*
if errorlevel 1 (
  echo [ERROR] Could not stop CIA cleanly. See logs\cia.log
  pause
  exit /b 1
)
pause
exit /b 0
