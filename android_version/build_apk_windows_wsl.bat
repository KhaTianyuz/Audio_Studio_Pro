@echo off
setlocal
chcp 65001 >nul 2>nul
title Audio Studio Pro v1.1 - Pure Windows CMD Android APK Builder
cd /d "%~dp0"

echo ============================================================================
echo   Audio Studio Pro v1.1 - Pure Windows CMD Android APK Builder
echo   No WSL2 or Linux required - Runs directly in Windows CMD
echo ============================================================================
echo.

if not exist "windows_native_apk_builder.py" goto :missing_script

set "PY_CMD="
python -V >nul 2>nul
if not errorlevel 1 set "PY_CMD=python"
if defined PY_CMD goto :run_builder

py -3 -V >nul 2>nul
if not errorlevel 1 set "PY_CMD=py -3"
if defined PY_CMD goto :run_builder

echo [ERROR] Python 3 was not detected in Windows PATH.
echo Please install Python 3.9 - 3.12 from python.org and check Add Python to PATH.
echo.
pause
exit /b 1

:missing_script
echo [ERROR] Cannot find windows_native_apk_builder.py in current folder:
echo %CD%
echo Please extract the full zip archive before running this script.
echo.
pause
exit /b 1

:run_builder
echo [INFO] Detected Windows Python command: %PY_CMD%
echo [INFO] Launching pure Windows native APK builder...
echo.
%PY_CMD% -u "windows_native_apk_builder.py"
if errorlevel 1 goto :build_error

echo.
echo [SUCCESS] APK packaging finished! Check the bin folder in this directory.
echo.
pause
exit /b 0

:build_error
echo.
echo [WARN] APK build exited with an error code. Please check the log messages above.
echo.
pause
exit /b 1
