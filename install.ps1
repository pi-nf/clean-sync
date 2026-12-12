<#
.SYNOPSIS
    Install or uninstall Clean Sync desktop shortcuts and %LOCALAPPDATA%\CleanSync binary.
#>
param(
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$InstallDir = Join-Path $env:LOCALAPPDATA "CleanSync"
$TargetExe = Join-Path $InstallDir "CleanSync.exe"
$StartMenuShortcut = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Clean Sync.lnk"
$DesktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "Clean Sync.lnk"

if ($Uninstall) {
    Write-Host "Uninstalling Clean Sync shortcuts and executable..." -ForegroundColor Yellow
    foreach ($lnk in @($StartMenuShortcut, $DesktopShortcut)) {
        if (Test-Path $lnk) {
            Remove-Item -Force $lnk
            Write-Host "  Removed shortcut: $lnk"
        }
    }
    if (Test-Path $TargetExe) {
        Remove-Item -Force $TargetExe
        Write-Host "  Removed executable: $TargetExe"
    }
    Write-Host "Clean Sync uninstalled. User settings/cache DB inside $InstallDir were kept intact." -ForegroundColor Green
    exit 0
}

$SourceExe = Join-Path $RootDir "dist\CleanSync.exe"
if (-not (Test-Path $SourceExe)) {
    throw "dist\CleanSync.exe not found. Run .\build.ps1 first."
}

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Copy-Item -Force $SourceExe $TargetExe

# Seed optional credentials.json from backend/ if present and not already in AppData
$BackendCreds = Join-Path $RootDir "backend\credentials.json"
$TargetCreds = Join-Path $InstallDir "credentials.json"
if ((Test-Path $BackendCreds) -and (-not (Test-Path $TargetCreds))) {
    Copy-Item -Force $BackendCreds $TargetCreds
    Write-Host "Copied Google Drive credentials.json to $InstallDir" -ForegroundColor Cyan
}

$WshShell = New-Object -ComObject WScript.Shell
foreach ($ShortcutPath in @($StartMenuShortcut, $DesktopShortcut)) {
    $Shortcut = $WshShell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = $TargetExe
    $Shortcut.WorkingDirectory = $InstallDir
    $Shortcut.IconLocation = "$TargetExe,0"
    $Shortcut.Description = "Clean Sync - Minimalist Studio Camera Offload & Cloud Backup"
    $Shortcut.Save()
    Write-Host "Created shortcut: $ShortcutPath" -ForegroundColor Green
}

Write-Host "`nClean Sync installed cleanly to $TargetExe" -ForegroundColor White
