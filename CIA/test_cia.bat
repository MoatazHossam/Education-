@echo off
setlocal EnableExtensions
title CIA - Tests
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] CIA is not installed yet. Double-click install.bat first.
  pause
  exit /b 1
)
echo Running the CIA automated test suite (synthetic data only) ...
".venv\Scripts\python.exe" -m pytest -q %*
if errorlevel 1 (
  echo.
  echo [FAILED] Some tests failed. Scroll up for details.
  pause
  exit /b 1
)
echo.
echo [OK] All tests passed.
pause
exit /b 0
