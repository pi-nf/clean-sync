@echo off
title Clean Sync
cd /d "%~dp0"

echo =====================================================================
echo                        Clean Sync Launcher
echo          Automated Camera Media Offload ^& Backup Verification
echo =====================================================================
echo.

:: Check if Python is installed and accessible (avoid Windows Store python.exe stub false positive)
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if %ERRORLEVEL% neq 0 (
    echo [ERROR] Python 3.10+ was not found or failed to execute!
    echo.
    echo Please make sure Python 3.10+ is installed:
    echo 1. Download it from https://www.python.org/downloads/
    echo 2. Check the box "Add python.exe to PATH" during installation.
    echo.
    pause
    exit /b 1
)

:: Run the unified launcher
python run.py %*

if %ERRORLEVEL% neq 0 (
    echo.
    echo [!] Server terminated unexpectedly.
    pause
)
