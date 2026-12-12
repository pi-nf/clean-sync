"""
Portable application path helpers for Clean Sync.
Resolves read-only bundle paths (frontend/dist, assets) and writable user data paths
for both source runs and frozen PyInstaller executables.
"""

import os
import sys
import shutil


def is_frozen() -> bool:
    """Return True when running inside a frozen PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def get_backend_dir() -> str:
    """Return the backend source directory (or frozen bundle backend directory)."""
    return os.path.dirname(os.path.abspath(__file__))


def get_bundle_dir() -> str:
    """Return the root bundle directory containing frontend/dist and assets."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return os.path.abspath(meipass)
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(get_backend_dir())


def _seed_portable_files(data_dir: str) -> None:
    """Copy first-run config/credentials next to the executable into data_dir if missing."""
    if not is_frozen():
        return
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    if os.path.normcase(os.path.abspath(exe_dir)) == os.path.normcase(os.path.abspath(data_dir)):
        return
    for fname in ("credentials.json", "token.json", "settings.json"):
        src = os.path.join(exe_dir, fname)
        dst = os.path.join(data_dir, fname)
        if os.path.isfile(src) and not os.path.exists(dst):
            try:
                shutil.copy2(src, dst)
            except OSError:
                pass


def get_data_dir() -> str:
    """
    Return the writable Clean Sync data directory:
    - If `CLEANSYNC_DATA_DIR` is set, use it.
    - When running from source, keep `backend/` for backward compatibility & tests.
    - When frozen: use `<exe_dir>/CleanSync_data` if `portable.txt` exists beside the exe,
      otherwise `%LOCALAPPDATA%\\CleanSync`.
    """
    override = os.environ.get("CLEANSYNC_DATA_DIR", "").strip()
    if override:
        os.makedirs(override, exist_ok=True)
        return os.path.abspath(override)

    if not is_frozen():
        return get_backend_dir()

    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    portable_marker = os.path.join(exe_dir, "portable.txt")
    if os.path.isfile(portable_marker):
        data_dir = os.path.join(exe_dir, "CleanSync_data")
    else:
        local_appdata = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        data_dir = os.path.join(local_appdata, "CleanSync")

    os.makedirs(data_dir, exist_ok=True)
    _seed_portable_files(data_dir)
    return data_dir


def get_frontend_dist_dir() -> str:
    """Return the compiled Vite frontend directory."""
    return os.path.join(get_bundle_dir(), "frontend", "dist")


def get_assets_dir() -> str:
    """Return the assets directory containing icons."""
    return os.path.join(get_bundle_dir(), "assets")
