@echo off
setlocal EnableExtensions
title CIA - Analyse ZIP
cd /d "%~dp0"
set "CIA_HOME=%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] CIA is not installed yet. Double-click install.bat first.
  pause
  exit /b 1
)
if "%~1"=="" (
  echo Drag a ZIP archive onto this file, or run:  analyze_zip.bat "D:\Archives\portfolio.zip"
  pause
  exit /b 1
)
if not exist "%~1" (
  echo [ERROR] File not found: %~1
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m cia analyze "%~1"
if errorlevel 1 (
  echo.
  echo [ERROR] The analysis did not complete. Resume it later with:  .venv\Scripts\cia resume ^<RUN-ID^>
)
pause
