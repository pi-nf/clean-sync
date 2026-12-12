# Clean Sync (`file_sorting`) — Agent Guide

Read this file first to avoid expensive directory crawls and redundant reads.

## Do Not Scan / Do Not Read
Never recurse into or list these directories:
- `frontend/node_modules/`
- `frontend/dist/`
- `build/`
- `dist/`
- `backend/.thumbs_cache/` (thousands of `.jpg` thumbnails)
- `backend/.pytest_cache/`
- `backend/mock_data/`
- `backend/sync_checker.db`, `backend/token.json`, `backend/credentials.json`

## Architecture & Key Files
- **Desktop Packaging (Root)**:
  - `desktop_app.py` — `pywebview` Studio Black desktop host + `pystray` system tray + `TaskbarProgress` overlay + embedded `uvicorn` + `--smoke-test`.
  - `clean_sync.spec` — PyInstaller one-file spec (`dist/CleanSync.exe`).
  - `generate_icon.py`, `build.ps1`, `install.ps1`, `Launch Clean Sync.bat`.
- **Backend (FastAPI + SQLite + Drive API)** in `backend/`:
  - `app_paths.py` — Frozen vs source path resolution (`%LOCALAPPDATA%\CleanSync` or `CleanSync_data` with `portable.txt`).
  - `power_manager.py` & `taskbar_progress.py` — Windows sleep wake-lock refcount & `ITaskbarList3` COM taskbar progress wrapper.
  - `camera_routing.py` & `receipts.py` — Safe per-camera subfolder resolution & CSV checksum verification manifests (`receipts/`).
  - `main.py` — Auth middleware (`X-App-Token`, Host/Origin, `/ws?token=`), multi-source `JobManager`, endpoints, lifespan auto-scan.
  - `smart_sync.py` — `pin_local_path`, `evict_cloud_verified_local_cache`, single-file verified deletion, pipelined `run_smart_sync`.
  - `scanner.py` — `SUPPORTED_EXTENSIONS`, card/local scanning, atomic `.part` copy, verified card deletion, DJI `.LRF`/`.LRV`/`.THM`/`.SCR` preview scan & cleanup.
  - `gdrive.py` — OAuth (`drive.metadata.readonly` + `drive.file`), `CAMERA_EXTENSIONS`, live verifier, 3-worker uploader preferring verified local copies.
  - `database.py` — SQLite caches (`local_files_cache`, `gdrive_files_cache`, `card_files_cache`), `settings.json` sync.
  - `volume_detector.py` — Removable drive + `DCIM` / `PRIVATE/M4ROOT` detection, pause/release & safe eject helpers.
  - `thumbnail_service.py` — Cached thumbnails, DJI `MISC/THM` companion previews, RAW/video/audio placeholders.
- **Frontend (React + TypeScript + Tailwind Studio Black)** in `frontend/src/`:
  - `constants.ts`, `types.ts`, `utils/fileFilters.ts` — Shared extension sets, API/WS types, filters.
  - `hooks/useCardData.ts` — Multi-job `ProgressStore` keyed by `job_id`, WS handling, recovery, Smart Upload / Cache / Preview / Eject handlers.
  - `components/ProgressBar.tsx` — Stacked Studio Black per-job waveform speed cards (`copy`, `smart_sync`, `upload_drive`).
  - `components/ActionBar.tsx`, `StorageDonutHero.tsx`, `FileGrid.tsx`, `FileTable.tsx`, `FilterTabs.tsx`, `DeleteConfirmModal.tsx`, `LowSpaceConfirmModal.tsx`, `SettingsModal.tsx`.

## Core Invariants
1. **Concurrency**: `JobManager` allows up to 4 concurrent `copy`/`smart_sync` jobs across distinct sources alongside `upload_drive`; `scan`, `local_scan`, `cloud_index`, `delete`, `mock_generate` remain mutually exclusive, and two operations cannot target the same source path simultaneously.
2. **Card & Cache Safety**: Never delete files on camera cards/sources or evict local cache files without live MD5 + byte-size + TOCTOU verification and respecting pinned in-use paths.
3. **Auth**: All `/api/*` requests require `X-App-Token`; `/ws` requires `?token=`.

## Verification Commands
- Backend tests: `cd backend; python -m pytest -q`
- Frontend lint & build: `cd frontend; npm run lint; npm run build`
- Desktop `.exe` build: `.\build.ps1`
- Frozen self-check: `dist\CleanSync.exe --smoke-test` (with temp `CLEANSYNC_DATA_DIR`)
