"""
Native Windows Folder Picker utility for CFexpress Sync Checker.
Launches a topmost, non-blocking native directory picker dialog without freezing the server.
"""

import os
import sys
import base64
import logging
import subprocess

try:
    from .database import clean_path
except ImportError:
    from database import clean_path

logger = logging.getLogger(__name__)

_PS_SCRIPT = """
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.AutoUpgradeEnabled = $true
$dialog.Description = 'Select Backup Directory'
$dialog.ShowNewFolderButton = $true
$initDir = $env:PICKER_INIT_DIR
if (-not [string]::IsNullOrWhiteSpace($initDir) -and (Test-Path -LiteralPath $initDir)) {
    $dialog.SelectedPath = $initDir
}
$form = New-Object System.Windows.Forms.Form
$form.TopMost = $true
$form.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
$form.Width = 1; $form.Height = 1
$form.ShowInTaskbar = $false
$form.Opacity = 0
$form.Show()
$form.BringToFront()
$form.Activate()
$res = $dialog.ShowDialog($form)
$form.Dispose()
if ($res -eq [System.Windows.Forms.DialogResult]::OK) {
    Write-Output $dialog.SelectedPath
}
"""

_TK_FALLBACK_SCRIPT = """
import os, sys
try:
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    env_init = os.environ.get('PICKER_INIT_DIR', '')
    init_dir = env_init if env_init and os.path.isdir(env_init) else None
    res = filedialog.askdirectory(initialdir=init_dir, title='Select Directory')
    root.destroy()
    if res:
        print(res)
except Exception:
    pass
"""


def pick_folder_native(initial_dir: str = "") -> str:
    """
    Opens a native Windows FolderBrowserDialog as a topmost window.
    Passes initial_dir via $env:PICKER_INIT_DIR (no string interpolation).
    Returns the normalized path, or empty string if cancelled.
    """
    clean_init = clean_path(initial_dir) if initial_dir else ""
    if not (clean_init and os.path.isdir(clean_init)):
        clean_init = ""

    child_env = os.environ.copy()
    child_env["PICKER_INIT_DIR"] = clean_init

    # 1. Primary Method: PowerShell -STA with TopMost Form Owner
    if sys.platform == "win32":
        try:
            enc = base64.b64encode(_PS_SCRIPT.encode("utf-16le")).decode("ascii")
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-STA", "-EncodedCommand", enc],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=child_env,
                timeout=90,
            )
            if proc.returncode == 0:
                lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
                if lines:
                    chosen = clean_path(lines[-1])
                    if chosen and os.path.isdir(chosen):
                        return chosen
                # User cancelled the native PowerShell dialog cleanly
                return ""
        except subprocess.TimeoutExpired:
            logger.warning("PowerShell folder picker timed out.")
            return ""
        except Exception as e:
            logger.error(f"PowerShell folder picker error: {e}")

    # 2. Fallback Method: Python Tkinter in a standalone child process
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _TK_FALLBACK_SCRIPT],
            capture_output=True,
            text=True,
            env=child_env,
            timeout=90,
        )
        if proc.returncode == 0:
            lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
            if lines:
                chosen = clean_path(lines[-1])
                if chosen and os.path.isdir(chosen):
                    return chosen
    except Exception as e:
        logger.error(f"Fallback Tkinter picker error: {e}")

    return ""
