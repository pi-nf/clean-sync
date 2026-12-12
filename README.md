# Clean Sync

Minimalist Studio Black & Graphite camera media offload, verification, and dual-destination backup desktop application for Windows (`Local Disk` + `Google Drive`).

---

## Core Capabilities

- **One-Click Smart Upload**: Downloads new camera files to your local backup directory with atomic `.part` writes + `fsync` + MD5 verification while pipelining completed files to Google Drive in parallel.
  - **Source Freeing Modes**:
    - `Free After Cloud` (default, safest): removes source files only after live MD5 verification in both Local Backup and Google Drive.
    - `Free Per File` (fast card dump): frees each source file right after atomic local copy + MD5 verification, then uploads to Drive from your local copy so interrupted transfers leave more free space on the camera/card.
    - `Keep Source`: offload without deleting from the external source.
- **Rolling Local Cloud Cache Mode**: Automatically reclaims local drive space when free storage drops below your configured GB threshold by verifying oldest local copies live against Google Drive (`trashed=false`, exact byte size, matching `md5Checksum`, unpinned), then safely pruning local copies already verified in the cloud.
- **Simultaneous Multi-Source Downloads**: Download concurrently from 2+ camera cards or quick-dump folders at once (`Smart Upload All (N)` or per-source actions), with independent per-job waveform progress cards (`copy`, `smart_sync`, `upload_drive`).
- **DJI Osmo / Camera Card Care**:
  - **Low-Res Preview Cleanup**: Automatically deletes paired DJI `.LRF`, `.LRV`, and `MISC/THM/<folder>/*.THM|.SCR` previews when backed-up recordings are removed, plus an on-demand **Clean Previews** action for orphaned previews — without ever touching originals (`.MP4`, `.WAV`, RAW, photos).
  - **Release / Eject Button**: Stops background drive polling and avoids holding card file handles during cloud uploads so Windows/cameras can format or unmount cleanly.
- **Per-Camera Routing Rules**: Optional setting (`Settings → Per-Camera Subfolder Routing`) to isolate each source into its own folder (e.g. `OsmoNano`, `Canon_Camera`) both locally and inside Google Drive.
- **Checksum Verification Receipts (CSV)**: Writes an immutable CSV audit manifest (`timestamp`, `action`, `source`, `filename`, `rel_path`, `file_size`, `local_path`, `local_md5`, `gdrive_id`, `gdrive_md5`, `status`) after every offload, Smart Upload, or deletion — downloadable inside **Logs → Receipts**.
- **System Tray & Windows Taskbar Progress**: Closing the desktop window keeps active transfers alive in the Windows system tray and displays aggregate transfer progress on the Windows taskbar icon (`ITaskbarList3`).
- **Zero-Data-Loss Deletion & Integrity Verification**:
  - Uses non-destructive Google Drive OAuth scopes (`drive.metadata.readonly` + `drive.file`).
  - Enforces live cryptographic MD5 + byte-size + TOCTOU re-checks before deleting any source file or evicting any local cache entry.

---

## Standalone Desktop App (`.exe`) Build & Install

Requirements on Windows build host: Python 3.10+, Node.js 18+, PyInstaller (`pyinstaller`), `pywebview`, `Pillow`.

```powershell
# 1. Build frontend + icons + dist\CleanSync.exe
.\build.ps1

# 2. Optional: Install to %LOCALAPPDATA%\CleanSync + Start Menu & Desktop shortcuts
.\install.ps1
```

Double-click **`dist\CleanSync.exe`** or **`Launch Clean Sync.bat`**.
- User settings, SQLite cache, thumbnail cache, and Google Drive OAuth tokens are stored in `%LOCALAPPDATA%\CleanSync` (or beside the `.exe` in `CleanSync_data\` if you create an empty `portable.txt` next to `CleanSync.exe`).
- Click **Settings → Import credentials.json** to import your Google Cloud Desktop OAuth client secret directly into Clean Sync.

---

## Development Setup

```powershell
# Terminal / unified launcher (FastAPI :8000 + Vite :5173)
python run.py --dev

# Or run tests & checks directly
cd backend
python -m pytest -q

cd ..\frontend
npm run lint
npm run build
```

---

## Architecture Overview

- **`desktop_app.py`** — Native desktop window (`pywebview` with Windows dark titlebar) + embedded `uvicorn` server on a free localhost port + `--smoke-test` self-check.
- **`backend/`**:
  - `main.py` — FastAPI API, WebSocket event bus, `X-App-Token` security middleware, multi-source `JobManager`.
  - `smart_sync.py` — Pipelined `run_smart_sync`, local file pin registry, `evict_cloud_verified_local_cache`, and per-file verified deletion.
  - `scanner.py` — Media indexing, atomic `.part` local copy, verified deletion, and DJI low-res preview discovery/cleanup.
  - `gdrive.py` — Non-destructive Google Drive OAuth, cloud indexing, live verification, and multi-worker resumable upload preferring local disk copies.
  - `volume_detector.py` — Removable volume + `DCIM` / `PRIVATE/M4ROOT` watcher with per-drive pause/release support.
  - `app_paths.py` & `power_manager.py` — Portable PyInstaller path resolution and Windows sleep wake-lock helpers.
- **`frontend/`** — React 19 + TypeScript + Tailwind v4 virtualized studio interface (`#000000` / `#0b0b0c` / `#121214` Studio Black & Graphite theme).
