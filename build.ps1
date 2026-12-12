<#
.SYNOPSIS
    Build CleanSync.exe (frontend Vite bundle + icon generation + PyInstaller one-file executable).
#>
$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
Set-Location $RootDir

Write-Host "==================================================" -ForegroundColor White
Write-Host "  Building Clean Sync (.exe)                      " -ForegroundColor Gray
Write-Host "==================================================" -ForegroundColor White

Write-Host "`n[1/4] Generating Studio Black icons..." -ForegroundColor Cyan
python generate_icon.py
if ($LASTEXITCODE -ne 0) { throw "Icon generation failed." }

Write-Host "`n[2/4] Building React frontend (Vite)..." -ForegroundColor Cyan
Push-Location (Join-Path $RootDir "frontend")
try {
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed." }
} finally {
    Pop-Location
}

Write-Host "`n[3/4] Running PyInstaller (clean_sync.spec)..." -ForegroundColor Cyan
pyinstaller --clean --noconfirm clean_sync.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

$ExePath = Join-Path $RootDir "dist\CleanSync.exe"
if (-not (Test-Path $ExePath)) {
    throw "Expected output binary not found at $ExePath"
}

$SizeMB = [math]::Round((Get-Item $ExePath).Length / 1MB, 2)
Write-Host "`n[4/4] Build complete!" -ForegroundColor Green
Write-Host "  Output : $ExePath ($SizeMB MB)" -ForegroundColor White
