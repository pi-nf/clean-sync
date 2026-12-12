@echo off
title Clean Sync
cd /d "%~dp0"

if exist "%~dp0dist\CleanSync.exe" (
    start "" "%~dp0dist\CleanSync.exe"
    exit /b 0
)

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if %ERRORLEVEL% neq 0 (
    echo [ERROR] Python 3.10+ was not found and dist\CleanSync.exe is not built yet.
    pause
    exit /b 1
)

python desktop_app.py %*
