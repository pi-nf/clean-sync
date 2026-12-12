# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-file build spec for Clean Sync."""

import os
from PyInstaller.utils.hooks import collect_all

ROOT_DIR = os.path.abspath(SPECPATH)
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
FRONTEND_DIST = os.path.join(ROOT_DIR, "frontend", "dist")
ASSETS_DIR = os.path.join(ROOT_DIR, "assets")
ICON_PATH = os.path.join(ASSETS_DIR, "clean_sync.ico")

webview_datas, webview_binaries, webview_hiddenimports = collect_all("webview")

datas = [
    (FRONTEND_DIST, os.path.join("frontend", "dist")),
    (ASSETS_DIR, "assets"),
]
datas += webview_datas

binaries = list(webview_binaries)

hiddenimports = [
    "app_paths",
    "power_manager",
    "camera_routing",
    "receipts",
    "taskbar_progress",
    "smart_sync",
    "scanner",
    "gdrive",
    "database",
    "volume_detector",
    "thumbnail_service",
    "folder_picker",
    "remote_monitor",
    "discord_notifier",
    "main",
    "pystray",
    "pystray._win32",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "websockets",
    "google.oauth2.credentials",
    "google.auth.transport.requests",
    "google_auth_oauthlib.flow",
    "googleapiclient.discovery",
    "googleapiclient.http",
    "googleapiclient.errors",
    "rawpy",
    "PIL.Image",
    "PIL.ImageOps",
    "psutil",
    "multipart",
    "python_multipart",
    "ctypes.wintypes",
]
hiddenimports += webview_hiddenimports

a = Analysis(
    [os.path.join(ROOT_DIR, "desktop_app.py")],
    pathex=[ROOT_DIR, BACKEND_DIR],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="CleanSync",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=ICON_PATH if os.path.isfile(ICON_PATH) else None,
)
