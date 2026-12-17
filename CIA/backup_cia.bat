@echo off
setlocal EnableExtensions
title CIA - Backup
cd /d "%~dp0"
set "CIA_HOME=%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] CIA is not installed in this folder.
  pause
  exit /b 1
)
rem Full backup: database (consistent copy, safe while the dashboard is open), configuration, reports,
rem workspaces, uploads and logs, in a new folder CIA-backup-<date>-<time> with a manifest cia_backup.json.
rem   backup_cia.bat                       backup into <drive of this folder>\CIA-backups, e.g. E:\CIA-backups
rem   backup_cia.bat "F:\Backups\CIA"      backup into another folder
rem   options: --no-uploads --no-sources --no-logs --allow-running
rem Wait until no analysis is running.
".venv\Scripts\python.exe" -m cia backup %*
if errorlevel 1 (
  echo.
  echo [ERROR] The backup was not made. See the message above.
  pause
  exit /b 1
)
echo.
pause
exit /b 0
