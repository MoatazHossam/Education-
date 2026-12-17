@echo off
setlocal EnableExtensions
title CIA - Restore
cd /d "%~dp0"
set "CIA_HOME=%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] CIA is not installed in this folder.
  pause
  exit /b 1
)
if "%~1"=="" (
  echo Restores a CIA backup made by backup_cia.bat into this CIA folder.
  echo.
  echo Usage: drag a CIA-backup-... folder onto restore_cia.bat
  echo    or: restore_cia.bat "E:\CIA-backups\CIA-backup-20261217-120000"
  echo.
  echo Stop the dashboard first with stop_cia.bat.
  pause
  exit /b 1
)
rem Replaces the database and copies configuration, reports, workspaces and uploads back. Files are never deleted.
rem The current database and configuration are saved first in data\backups\pre-restore-<date>-<time>.
".venv\Scripts\python.exe" -m cia restore %*
if errorlevel 1 (
  echo.
  echo [ERROR] The restore was not done. See the message above.
  pause
  exit /b 1
)
echo.
echo Start CIA again with run_cia.bat
pause
exit /b 0
