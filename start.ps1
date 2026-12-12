# Clean Sync - Development Mode Launcher (PowerShell)
# Starts FastAPI backend (:8000, --reload) + Vite dev server (:5173)
Write-Host "==========================================================" -ForegroundColor White
Write-Host "  Clean Sync - Development Mode (--dev)                   " -ForegroundColor Gray
Write-Host "==========================================================" -ForegroundColor White

$scriptPath = Split-Path -Parent $MyInvocation.MyCommand.Definition
Set-Location $scriptPath

Write-Host "`n[*] Starting Backend (:8000) and Vite Dev Server (:5173)..." -ForegroundColor Green
python run.py --dev @args
