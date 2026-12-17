@echo off
setlocal EnableExtensions
title CIA - Install
cd /d "%~dp0"
echo ============================================================
echo  Codebase Intelligence Auditor (CIA) - installation
echo ============================================================
echo.

rem --- Find Python 3.11 or newer -------------------------------------------
set "PY="
where py >nul 2>nul
if not errorlevel 1 (
  for %%V in (3.13 3.12 3.11) do (
    if not defined PY (
      py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
    )
  )
)
if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul && set "PY=python"
  )
)
if not defined PY (
  echo [ERROR] Python 3.11 or newer was not found.
  echo         Install it from https://www.python.org/downloads/windows/
  echo         and tick "Add python.exe to PATH" during setup, then run install.bat again.
  goto :fail
)
echo Using Python: %PY%

rem --- Virtual environment -----------------------------------------------------
if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment in .venv ...
  %PY% -m venv .venv
  if errorlevel 1 (
    echo [ERROR] Could not create the virtual environment in "%CD%\.venv".
    goto :fail
  )
)

echo Installing dependencies (this can take a few minutes) ...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements-dev.txt
if errorlevel 1 (
  echo [ERROR] Installing dependencies failed. Check the internet connection or proxy settings
  echo         ^(set HTTPS_PROXY if your network needs a proxy^) and run install.bat again.
  goto :fail
)
".venv\Scripts\python.exe" -m pip install --no-deps -e .
if errorlevel 1 (
  echo [ERROR] Installing CIA itself failed.
  goto :fail
)

rem --- Initialise folders, database and default configuration -----------------
set "CIA_HOME=%~dp0"
".venv\Scripts\python.exe" -m cia init
if errorlevel 1 (
  echo [ERROR] Initialisation failed. See logs\cia.log
  goto :fail
)
echo.
".venv\Scripts\python.exe" -m cia doctor
echo.
echo ============================================================
echo  Installation complete.
echo  Start the dashboard:      run_cia.bat
echo  Analyse a ZIP directly:   drag the ZIP onto analyze_zip.bat
echo  Run the test suite:       test_cia.bat
echo  Back up everything:       backup_cia.bat
echo  Restore a backup:         drag the backup folder onto restore_cia.bat
echo ============================================================
pause
exit /b 0

:fail
echo.
echo Installation did NOT complete. Fix the problem above and run install.bat again.
pause
exit /b 1
