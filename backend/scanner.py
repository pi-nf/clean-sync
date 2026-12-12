import os
import errno
import uuid
import hashlib
import shutil
import time
import threading
import stat as stat_mod
try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Callable, Tuple

try:
    from .database import (
        upsert_local_file,
        batch_upsert_local_files,
        batch_update_local_md5,
        find_local_match,
        find_gdrive_match,
        save_card_scan_results,
        clear_card_files_cache,
        update_card_file_status,
        get_connection,
        get_card_files_list,
        get_matching_strictness,
        get_local_backup_paths,
        get_local_save_path,
        get_setting,
        add_log,
        delete_card_files,
        prune_stale_local_files,
        remove_stale_local_file_by_path,
        clean_path,
        normalize_abs_path,
        normalize_abs_key,
        normalize_rel_path,
        is_path_within,
        paths_overlap,
        resolve_real_path,
        is_system_drive_root,
    )
    from .volume_detector import validate_card_path_against_backups, validate_staging_path, is_drive_local_backup
    from .gdrive import verify_gdrive_file_live, GDriveLiveVerifier
    from .camera_routing import (
        is_per_camera_routing_enabled,
        resolve_camera_route_name,
        sanitize_route_segment,
    )
    from .receipts import write_verification_receipt
except ImportError:
    from database import (
        upsert_local_file,
        batch_upsert_local_files,
        batch_update_local_md5,
        find_local_match,
        find_gdrive_match,
        save_card_scan_results,
        clear_card_files_cache,
        update_card_file_status,
        get_connection,
        get_card_files_list,
        get_matching_strictness,
        get_local_backup_paths,
        get_local_save_path,
        get_setting,
        add_log,
        delete_card_files,
        prune_stale_local_files,
        remove_stale_local_file_by_path,
        clean_path,
        normalize_abs_path,
        normalize_abs_key,
        normalize_rel_path,
        is_path_within,
        paths_overlap,
        resolve_real_path,
        is_system_drive_root,
    )
    from volume_detector import validate_card_path_against_backups, validate_staging_path, is_drive_local_backup
    from gdrive import verify_gdrive_file_live, GDriveLiveVerifier
    from camera_routing import (
        is_per_camera_routing_enabled,
        resolve_camera_route_name,
        sanitize_route_segment,
    )
    from receipts import write_verification_receipt

_DEFAULT_VERIFY_GDRIVE_FILE_LIVE = verify_gdrive_file_live
DELETE_VERIFY_WORKERS = 6
DELETE_HASH_CONCURRENCY = 4
DELETE_LOCAL_HASH_WORKERS = 4
DELETE_PROGRESS_MIN_INTERVAL = 0.08

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

SUPPORTED_EXTENSIONS: set[str] = {
    ".CR3", ".CR2", ".CRW", ".ARW", ".SR2", ".NEF", ".NRW", ".RAF", ".DNG",
    ".ORF", ".RW2", ".PEF", ".SRW",
    ".MP4", ".MOV", ".MTS", ".M2TS", ".MXF", ".M4V", ".MKV", ".AVI",
    ".INSV", ".360", ".BRAW", ".CRM",
    ".WAV", ".MP3", ".M4A", ".AAC", ".FLAC",
    ".JPG", ".JPEG", ".HIF", ".HEIF", ".HEIC", ".PNG", ".TIF", ".TIFF", ".WEBP",
}

LOWRES_PREVIEW_EXTENSIONS: frozenset[str] = frozenset({".LRF", ".LRV"})
LOWRES_THM_EXTENSIONS: frozenset[str] = frozenset({".THM", ".SCR"})
ALL_LOWRES_PREVIEW_EXTENSIONS: frozenset[str] = LOWRES_PREVIEW_EXTENSIONS | LOWRES_THM_EXTENSIONS
VIDEO_PARENT_EXTENSIONS: frozenset[str] = frozenset({
    ".MP4", ".MOV", ".MTS", ".M2TS", ".MXF", ".M4V", ".MKV", ".AVI", ".INSV", ".360", ".BRAW", ".CRM"
})

CARD_SETTLE_RETRY_DELAYS: Tuple[float, ...] = (0.75, 1.5)
SUSPICIOUS_EMPTY_USED_BYTES = 10 * 1024 * 1024

IGNORED_DIR_NAMES: set[str] = {
    "$recycle.bin",
    "system volume information",
    ".spotlight-v100",
    ".trashes",
    ".fseventsd",
    "found.000",
    "lost+found",
    "recycler",
    "thumbs.db",
}


def should_skip_directory(dirname: str) -> bool:
    """Checks if a directory is a system, hidden, or recycle bin folder."""
    d_clean = dirname.strip()
    d_lower = d_clean.lower()
    if d_lower.startswith(".") or d_lower.startswith("$"):
        return True
    if d_lower in IGNORED_DIR_NAMES:
        return True
    return False


def should_skip_file(filename: str, file_size: Optional[int] = None) -> bool:
    """
    Checks if a file is a deleted recycle bin stub ($I... or $R...),
    AppleDouble (._...), temporary (.$...), hidden (....), or empty stub (< 1KB).
    """
    fname = filename.strip()
    fname_lower = fname.lower()

    if fname.startswith(".$") or fname.startswith("._") or fname.startswith("."):
        return True
    if fname_lower.startswith("$i") or fname_lower.startswith("$r"):
        return True

    if file_size is not None and file_size < 1024:
        return True

    return False


def is_camera_media_file(filename: str) -> bool:
    if should_skip_file(filename):
        return False
    _, ext = os.path.splitext(filename)
    return ext.upper() in SUPPORTED_EXTENSIONS


def _is_reparse_or_symlink(path: str, st: Optional[os.stat_result] = None) -> bool:
    if os.path.islink(path):
        return True
    if os.name == "nt":
        try:
            st_val = st if st is not None else os.lstat(path)
            reparse_attr = getattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            return bool(getattr(st_val, "st_file_attributes", 0) & reparse_attr)
        except OSError:
            return False
    return False


def _dir_identity(path: str) -> Tuple[str, Optional[Tuple[int, int]]]:
    """Returns canonical realpath key and optional (st_dev, st_ino) for symlink/junction cycle detection."""
    real_key = os.path.normcase(resolve_real_path(path))
    inode_key: Optional[Tuple[int, int]] = None
    try:
        lst = os.lstat(path)
        st = os.stat(path)
        if st.st_dev and st.st_ino and (os.name != "nt" or _is_reparse_or_symlink(path, lst)):
            inode_key = (st.st_dev, st.st_ino)
    except OSError:
        pass
    return real_key, inode_key


def _walk_safe(root_dir: str, errors_out: Optional[List[str]] = None):
    """
    Walks `root_dir` following symlinks/junctions while preventing infinite directory cycles
    via canonical realpath + (st_dev, st_ino) tracking and pruning ignored system directories.
    """
    visited_realpaths: set[str] = set()
    visited_inodes: set[Tuple[int, int]] = set()

    root_real, root_ino = _dir_identity(root_dir)
    visited_realpaths.add(root_real)
    if root_ino is not None:
        visited_inodes.add(root_ino)

    def _on_walk_error(err: OSError):
        if errors_out is not None:
            errors_out.append(str(err))

    for current_root, dirs, files in os.walk(
        root_dir,
        topdown=True,
        followlinks=True,
        onerror=_on_walk_error,
    ):
        kept_dirs: List[str] = []
        for d in dirs:
            if should_skip_directory(d):
                continue
            full_d = os.path.join(current_root, d)
            r_key, ino_key = _dir_identity(full_d)
            if r_key in visited_realpaths:
                continue
            if ino_key is not None and ino_key in visited_inodes:
                continue
            visited_realpaths.add(r_key)
            if ino_key is not None:
                visited_inodes.add(ino_key)
            kept_dirs.append(d)
        dirs[:] = kept_dirs
        yield current_root, dirs, files


class _CopyCancelledError(Exception):
    pass


def compute_file_md5(
    filepath: str,
    chunk_size: int = 4 * 1024 * 1024,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    """Compute MD5 hash using zero-copy buffered streaming for large RAW/video files."""
    hasher = hashlib.md5()
    with open(filepath, "rb", buffering=0) as f:
        try:
            st_size = os.fstat(f.fileno()).st_size
        except OSError:
            st_size = chunk_size
        buf_size = min(chunk_size, max(64 * 1024, st_size)) if st_size > 0 else min(chunk_size, 64 * 1024)
        buf = bytearray(buf_size)
        mv = memoryview(buf)
        try:
            while True:
                n = f.readinto(buf)
                if not n:
                    break
                if cancel_event and cancel_event.is_set():
                    raise _CopyCancelledError("Local copy cancelled by user.")
                hasher.update(mv[:n])
        finally:
            mv.release()
    return hasher.hexdigest()


def get_file_capture_date(filepath: str) -> str:
    """Extract capture date from EXIF if JPG/RAW/HEIF or fall back to mtime."""
    try:
        _, ext = os.path.splitext(filepath)
        if ext.upper() in {".JPG", ".JPEG", ".HIF", ".HEIF", ".HEIC"}:
            try:
                from PIL import Image, ExifTags
                with Image.open(filepath) as img:
                    exif_data = None
                    if hasattr(img, "_getexif"):
                        try:
                            exif_data = img._getexif()
                        except Exception:
                            exif_data = None
                    if not exif_data and hasattr(img, "getexif"):
                        try:
                            exif_data = img.getexif()
                        except Exception:
                            exif_data = None
                    if exif_data:
                        for tag, val in exif_data.items():
                            tag_name = ExifTags.TAGS.get(tag, str(tag))
                            if tag_name in ("DateTimeOriginal", "DateTime"):
                                return str(val).replace(":", "-", 2)
            except Exception:
                pass
    except Exception:
        pass

    try:
        mtime = os.path.getmtime(filepath)
        return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _next_collision_safe_path(dst_abs: str) -> str:
    """Generates a non-existing sibling path by appending _1, _2, ... before the extension."""
    parent = os.path.dirname(dst_abs)
    stem, ext = os.path.splitext(os.path.basename(dst_abs))
    counter = 1
    while True:
        candidate = os.path.join(parent, f"{stem}_{counter}{ext}")
        if not os.path.exists(candidate):
            return candidate
        counter += 1


def scan_all_local_backup_directories(
    local_dirs: Optional[List[str]] = None,
    compute_hashes: bool = False,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> int:
    """
    Recursively scans all configured local backup directories and indexes them into `local_files_cache`.
    - Keyed by normalized `abs_path` so two roots sharing a folder basename never collide.
    - Batches SQLite upserts inside transactions.
    - Cycle-safe symlink traversal.
    """
    if local_dirs is None:
        local_dirs = get_local_backup_paths()

    valid_dirs = [clean_path(d) for d in local_dirs if clean_path(d) and os.path.isdir(clean_path(d))]
    if not valid_dirs:
        add_log("WARNING", "No valid local backup directories configured.")
        return 0

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT abs_path_key, file_size, mtime, md5 FROM local_files_cache")
        cached_map = {row["abs_path_key"]: dict(row) for row in cursor.fetchall() if row["abs_path_key"]}
    finally:
        conn.close()

    scan_started_iso = datetime.now(timezone.utc).isoformat()
    discovered_files: List[Tuple[str, str, str, str, int, float]] = []
    seen_abs_keys: set[str] = set()

    for ldir in valid_dirs:
        real_ldir = resolve_real_path(ldir)
        for root, _, files in _walk_safe(ldir):
            for fname in files:
                if not is_camera_media_file(fname):
                    continue

                abs_path = normalize_abs_path(os.path.join(root, fname))
                if (
                    not is_path_within(abs_path, ldir)
                    or _is_reparse_or_symlink(abs_path)
                    or not is_path_within(resolve_real_path(abs_path), real_ldir)
                ):
                    continue
                abs_key = normalize_abs_key(abs_path)
                if abs_key in seen_abs_keys:
                    continue

                try:
                    st = os.stat(abs_path)
                    if st.st_size < 1024:
                        continue

                    rel_path = normalize_rel_path(os.path.relpath(abs_path, ldir))
                    seen_abs_keys.add(abs_key)
                    discovered_files.append((abs_path, rel_path, fname, ldir, st.st_size, st.st_mtime))
                except (PermissionError, OSError) as e:
                    add_log("WARNING", f"Skipping inaccessible file {abs_path}: {e}")
                    continue

    total = len(discovered_files)
    indexed_count = 0

    if progress_callback:
        progress_callback({
            "type": "local_scan_progress",
            "current": 0,
            "total": total,
            "percent": 0,
            "current_file": f"Found {total} media files across {len(valid_dirs)} local directories",
            "message": f"Starting index of {total} files...",
        })

    upsert_batch: List[Tuple[str, str, str, Optional[str], int, float, Optional[str]]] = []
    md5_batch: List[Tuple[str, str]] = []
    BATCH_SIZE = 250

    for idx, (abs_p, rel_p, fname, root_d, size, mtime) in enumerate(discovered_files):
        try:
            abs_key = normalize_abs_key(abs_p)
            cached = cached_map.get(abs_key)
            md5_val = None

            if cached and cached["file_size"] == size and abs((cached["mtime"] or 0.0) - mtime) < 1.0:
                md5_val = cached.get("md5")
                if compute_hashes and not md5_val:
                    md5_val = compute_file_md5(abs_p)
                    md5_batch.append((abs_p, md5_val))
            else:
                if compute_hashes:
                    md5_val = compute_file_md5(abs_p)
                upsert_batch.append((abs_p, rel_p, fname, root_d, size, mtime, md5_val))

            if len(upsert_batch) >= BATCH_SIZE:
                batch_upsert_local_files(upsert_batch)
                upsert_batch.clear()
            if len(md5_batch) >= BATCH_SIZE:
                batch_update_local_md5(md5_batch)
                md5_batch.clear()

            indexed_count += 1
            if progress_callback and (idx % 20 == 0 or idx == total - 1):
                progress_callback({
                    "type": "local_scan_progress",
                    "current": idx + 1,
                    "total": total,
                    "percent": round(((idx + 1) / total) * 100, 1) if total > 0 else 100,
                    "current_file": fname,
                    "dir_name": os.path.basename(root_d.rstrip("\\/")) or root_d,
                    "message": f"Indexing: {fname} ({idx + 1}/{total})",
                })
        except (PermissionError, OSError) as e:
            add_log("WARNING", f"Could not access local file {abs_p}: {e}")

    if upsert_batch:
        batch_upsert_local_files(upsert_batch)
    if md5_batch:
        batch_update_local_md5(md5_batch)

    discovered_abs_set = {item[0] for item in discovered_files}
    pruned_count = prune_stale_local_files(discovered_abs_set, valid_dirs, scan_started_iso=scan_started_iso)
    if pruned_count > 0:
        add_log("INFO", f"Pruned {pruned_count} stale/deleted entries from local cache.")

    add_log("INFO", f"Local backup scan complete: {indexed_count} files indexed ({pruned_count} stale removed) from {len(valid_dirs)} directories.")
    return indexed_count


def _discover_card_files(
    card_path: str,
) -> Tuple[List[Dict[str, Any]], List[str], Dict[str, int]]:
    """
    Walks `card_path` and returns `(discovered_media, walk_errors, non_media_ext_counts)`.
    """
    discovered: List[Dict[str, Any]] = []
    walk_errors: List[str] = []
    non_media_exts: Dict[str, int] = {}

    real_card_path = os.path.realpath(card_path)
    for root, _, files in _walk_safe(card_path, errors_out=walk_errors):
        for fname in files:
            if not is_camera_media_file(fname):
                if not should_skip_file(fname):
                    ext_key = os.path.splitext(fname)[1].upper() or "(no ext)"
                    non_media_exts[ext_key] = non_media_exts.get(ext_key, 0) + 1
                continue

            abs_p = os.path.join(root, fname)
            if not is_path_within(abs_p, card_path) or not is_path_within(os.path.realpath(abs_p), real_card_path):
                continue

            rel_p = normalize_rel_path(os.path.relpath(abs_p, card_path))
            try:
                st = os.stat(abs_p)
                if st.st_size < 1024:
                    continue

                discovered.append({
                    "abs_path": abs_p,
                    "rel_path": rel_p,
                    "filename": fname,
                    "file_size": st.st_size,
                    "mtime": st.st_mtime,
                    "extension": os.path.splitext(fname)[1].upper(),
                })
            except (PermissionError, OSError) as err:
                walk_errors.append(f"{abs_p}: {err}")
                continue

    return discovered, walk_errors, non_media_exts


def scan_card_and_match(
    card_path: str,
    local_backup_paths: Optional[List[str]] = None,
    matching_mode: Optional[str] = None,
    stage2_integrity: bool = False,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    allow_backup_overlap: bool = False,
) -> List[Dict[str, Any]]:
    """
    Scans media files on the CFexpress card (or Quick Dump staging folder) and cross-references
    against local and Google Drive SQLite caches.
    Enforces containment checks so no backup root or parent/child of a backup root can ever be
    scanned as a card unless `allow_backup_overlap=True` for a validated staging subfolder.
    """
    local_paths = [clean_path(p) for p in (local_backup_paths or get_local_backup_paths()) if clean_path(p)]
    if allow_backup_overlap:
        card_path = validate_staging_path(card_path)
    else:
        card_path = validate_card_path_against_backups(card_path, local_paths)
    if not card_path or not os.path.isdir(card_path):
        raise ValueError(f"Card path does not exist or is not mounted: {card_path}")

    if matching_mode is None:
        matching_mode = get_matching_strictness()

    if not allow_backup_overlap:
        # Pre-index local if cache is currently empty, or if MD5 mode requires local hashes that are missing
        conn = get_connection()
        try:
            c = conn.cursor()
            c.execute("SELECT COUNT(*) as cnt FROM local_files_cache")
            local_cnt = c.fetchone()["cnt"]
            unhashed_cnt = 0
            if matching_mode == "md5" and local_cnt > 0:
                c.execute("SELECT COUNT(*) as cnt FROM local_files_cache WHERE md5 IS NULL OR md5 = ''")
                unhashed_cnt = c.fetchone()["cnt"]
        finally:
            conn.close()

        if (local_cnt == 0 or (matching_mode == "md5" and unhashed_cnt > 0)) and local_paths:
            if progress_callback:
                progress_callback({
                    "type": "scan_status",
                    "message": "Indexing Local Backup directories..." if local_cnt == 0 else "Computing missing MD5 hashes for Local Backups...",
                })
            scan_all_local_backup_directories(
                local_paths,
                compute_hashes=(matching_mode == "md5"),
                progress_callback=progress_callback,
            )

    discovered, walk_errors, non_media_exts = _discover_card_files(card_path)

    if not discovered and not allow_backup_overlap:
        used_bytes = 0
        if psutil is not None:
            try:
                used_bytes = int(psutil.disk_usage(card_path).used)
            except OSError:
                used_bytes = 0

        if walk_errors or used_bytes > SUSPICIOUS_EMPTY_USED_BYTES:
            for delay in CARD_SETTLE_RETRY_DELAYS:
                time.sleep(delay)
                discovered, walk_errors, non_media_exts = _discover_card_files(card_path)
                if discovered:
                    break

        if not discovered and (walk_errors or used_bytes > SUSPICIOUS_EMPTY_USED_BYTES or non_media_exts):
            details: List[str] = []
            if walk_errors:
                details.append(f"walk errors: {walk_errors[0]}")
            if used_bytes > SUSPICIOUS_EMPTY_USED_BYTES:
                details.append(f"used space: {used_bytes / (1024 ** 3):.2f} GB")
            if non_media_exts:
                top_exts = sorted(non_media_exts.items(), key=lambda kv: kv[1], reverse=True)[:5]
                ext_summary = ", ".join(f"{ext} ({cnt})" for ext, cnt in top_exts)
                details.append(f"non-media extensions seen: {ext_summary}")
            add_log(
                "WARNING",
                f"No supported media files found on {card_path}"
                + (f" ({'; '.join(details)})" if details else "."),
            )

    total_files = len(discovered)
    results: List[Dict[str, Any]] = []

    for idx, item in enumerate(discovered):
        fname = item["filename"]
        size = item["file_size"]
        abs_p = item["abs_path"]
        rel_p = item["rel_path"]

        capture_date = get_file_capture_date(abs_p)

        card_md5 = None
        if matching_mode == "md5" or stage2_integrity:
            if progress_callback:
                progress_callback({
                    "type": "hashing_progress",
                    "current": idx + 1,
                    "total": total_files,
                    "current_file": fname,
                    "message": f"Calculating MD5 for {fname}...",
                })
            card_md5 = compute_file_md5(abs_p)

        local_match = find_local_match(
            fname,
            size,
            card_md5,
            matching_mode=matching_mode,
            exclude_root=card_path,
            allowed_roots=local_paths,
        )
        local_status = "MATCHED" if local_match else "MISSING"
        local_matched_path = local_match["abs_path"] if local_match else None
        local_md5 = local_match.get("md5") if local_match else None

        gdrive_match = find_gdrive_match(fname, size, card_md5, matching_mode=matching_mode)
        gdrive_status = "MATCHED" if gdrive_match else "MISSING"
        gdrive_id = gdrive_match.get("id") if gdrive_match else None
        gdrive_link = gdrive_match.get("web_view_link") if gdrive_match else None
        gdrive_md5 = gdrive_match.get("md5_checksum") if gdrive_match else None

        if local_status == "MATCHED" and gdrive_status == "MATCHED":
            overall_status = "FULLY_BACKED_UP"
        elif local_status == "MATCHED" and gdrive_status == "MISSING":
            overall_status = "LOCAL_ONLY"
        elif local_status == "MISSING" and gdrive_status == "MATCHED":
            overall_status = "CLOUD_ONLY"
        else:
            overall_status = "NEW"

        record = {
            "card_path": card_path,
            "rel_path": rel_p,
            "filename": fname,
            "file_size": size,
            "extension": item["extension"],
            "mtime": item["mtime"],
            "capture_date": capture_date,
            "md5": card_md5,
            "match_mode": matching_mode,
            "local_status": local_status,
            "local_path": local_matched_path,
            "local_md5": local_md5,
            "gdrive_status": gdrive_status,
            "gdrive_id": gdrive_id,
            "gdrive_link": gdrive_link,
            "gdrive_md5": gdrive_md5,
            "overall_status": overall_status,
        }
        results.append(record)

        if progress_callback:
            progress_callback({
                "type": "card_scan_progress",
                "current": idx + 1,
                "total": total_files,
                "percent": round(((idx + 1) / total_files) * 100, 1) if total_files > 0 else 100,
                "current_file": fname,
                "overall_status": overall_status,
            })

    save_card_scan_results(results, card_path=card_path)
    add_log("INFO", f"Card scan completed: {len(results)} media files evaluated on {card_path} with mode '{matching_mode}'.")
    return results


def re_evaluate_card_files(
    matching_mode: Optional[str] = None,
    card_path: Optional[str] = None,
    is_staging: bool = False,
) -> List[Dict[str, Any]]:
    """
    Re-evaluates already discovered card files against updated local and cloud SQLite indexes.
    """
    if not card_path:
        card_path = get_setting("cfx_path", "")
    card_path = clean_path(card_path)

    if (
        not card_path
        or not os.path.isdir(card_path)
        or is_system_drive_root(card_path)
        or (not is_staging and is_drive_local_backup(card_path))
    ):
        if card_path:
            clear_card_files_cache(card_path)
        return []

    card_files = get_card_files_list(card_path=card_path)
    if not card_files:
        return []

    if matching_mode is None:
        matching_mode = get_matching_strictness()

    configured_local_paths = get_local_backup_paths()
    card_root = card_path.rstrip("\\/") + os.sep
    updated: List[Dict[str, Any]] = []
    for item in card_files:
        fname = item["filename"]
        size = item["file_size"]
        md5_val = item.get("md5")
        rel_p = normalize_rel_path(item.get("rel_path", ""))
        if not rel_p:
            continue

        expected_abs = os.path.normpath(os.path.join(card_root, rel_p.replace("/", os.sep)))
        if not is_path_within(expected_abs, card_path) or not os.path.isfile(expected_abs):
            continue

        local_match = find_local_match(
            fname,
            size,
            md5_val,
            matching_mode=matching_mode,
            exclude_root=card_path,
            allowed_roots=configured_local_paths,
        )
        local_status = "MATCHED" if local_match else "MISSING"
        local_path = local_match["abs_path"] if local_match else None
        local_md5 = local_match.get("md5") if local_match else None

        gdrive_match = find_gdrive_match(fname, size, md5_val, matching_mode=matching_mode)
        gdrive_status = "MATCHED" if gdrive_match else "MISSING"
        gdrive_id = gdrive_match.get("id") if gdrive_match else None
        gdrive_link = gdrive_match.get("web_view_link") if gdrive_match else None
        gdrive_md5 = gdrive_match.get("md5_checksum") if gdrive_match else None

        if local_status == "MATCHED" and gdrive_status == "MATCHED":
            overall_status = "FULLY_BACKED_UP"
        elif local_status == "MATCHED" and gdrive_status == "MISSING":
            overall_status = "LOCAL_ONLY"
        elif local_status == "MISSING" and gdrive_status == "MATCHED":
            overall_status = "CLOUD_ONLY"
        else:
            overall_status = "NEW"

        item["card_path"] = card_path
        item["rel_path"] = rel_p
        item["match_mode"] = matching_mode
        item["local_status"] = local_status
        item["local_path"] = local_path
        item["local_md5"] = local_md5
        item["gdrive_status"] = gdrive_status
        item["gdrive_id"] = gdrive_id
        item["gdrive_link"] = gdrive_link
        item["gdrive_md5"] = gdrive_md5
        item["overall_status"] = overall_status
        updated.append(item)

    save_card_scan_results(updated, card_path=card_path)
    add_log("INFO", f"Re-evaluated {len(updated)} card files with mode '{matching_mode}'.")
    return updated


def _is_disk_full_error(exc: BaseException) -> bool:
    """True when an OSError represents an OS-level out-of-disk-space error."""
    if not isinstance(exc, OSError):
        return False
    return exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in (112, 39)


def _fmt_bytes_short(num_bytes: int) -> str:
    value = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"


def _safe_free_bytes(path: str) -> Optional[int]:
    try:
        return int(shutil.disk_usage(path).free)
    except OSError:
        return None


def copy_files_to_local(
    card_path: str,
    target_local_dir: Optional[str] = None,
    files_to_copy: Optional[List[str]] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    graceful_stop_event: Optional[threading.Event] = None,
    allow_backup_overlap: bool = False,
    camera_subfolder: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Atomically copies unbacked-up files from the CFexpress card or local folder to the designated local backup directory.
    - NEVER overwrites an existing file at dst_abs:
      * If dst_abs exists with identical size + MD5, skips overwriting and updates cache.
      * If dst_abs exists with different size or MD5, writes to a collision-safe destination (_1, _2, ...) and logs warning.
    - Streams writes to a sibling *.part temp file, computes MD5 while streaming, calls shutil.copystat(),
      verifies written byte count == source size and MD5 matches, then atomically promotes via os.replace().
      Always deletes *.part on failure.
    - Strictly matches requested rows by id or normalized rel_path on the active card_path (no bare-filename
      fallback and no silent fallback to all missing files).
    """
    if files_to_copy is not None and len(files_to_copy) == 0:
        return {
            "copied_count": 0,
            "total_files": 0,
            "copied_bytes": 0,
            "total_bytes": 0,
            "disk_full": False,
            "skipped_no_space_count": 0,
            "errors": [],
            "cancelled": False,
        }

    card_path = validate_staging_path(card_path) if allow_backup_overlap else validate_card_path_against_backups(card_path)
    if not card_path or not os.path.isdir(card_path):
        raise ValueError("Card path does not exist or is invalid.")

    if not target_local_dir:
        target_local_dir = get_local_save_path()
        if not target_local_dir:
            paths = get_local_backup_paths()
            if not paths:
                raise ValueError("No local backup directory configured in Settings.")
            target_local_dir = paths[0]

    target_local_dir = clean_path(target_local_dir)
    if not target_local_dir:
        raise ValueError("Target local backup directory is invalid.")
    if paths_overlap(target_local_dir, card_path):
        raise ValueError("Card path and target local backup directory must not overlap.")

    os.makedirs(target_local_dir, exist_ok=True)

    norm_card = normalize_abs_key(card_path).lower()
    conn = get_connection()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM card_files_cache WHERE LOWER(card_path) = ?", (norm_card,))
        all_card_rows = [dict(r) for r in c.fetchall()]
    finally:
        conn.close()

    if files_to_copy is not None:
        req_rels = {normalize_rel_path(p).lower() for p in files_to_copy if normalize_rel_path(p)}
        req_ids = {str(p).strip() for p in files_to_copy if str(p).strip().isdigit()}
        rows = [
            r for r in all_card_rows
            if (
                normalize_rel_path(r.get("rel_path", "")).lower() in req_rels
                or (str(r.get("id", "")) in req_ids)
            )
            and r.get("local_status") != "MATCHED"
        ]
        if not rows:
            return {
                "copied_count": 0,
                "total_files": 0,
                "copied_bytes": 0,
                "total_bytes": 0,
                "disk_full": False,
                "skipped_no_space_count": 0,
                "errors": ["No matching unbacked-up files found on the active card for the requested selection."],
                "cancelled": False,
            }
    else:
        rows = [r for r in all_card_rows if r.get("local_status") == "MISSING"]

    total_files = len(rows)
    if total_files == 0:
        return {
            "copied_count": 0,
            "total_files": 0,
            "copied_bytes": 0,
            "total_bytes": 0,
            "disk_full": False,
            "skipped_no_space_count": 0,
            "errors": [],
            "cancelled": False,
        }

    total_bytes = sum(int(r.get("file_size") or 0) for r in rows)
    copied_bytes = 0
    copied_count = 0
    collisions_count = 0
    skipped_identical_count = 0
    skipped_no_space_count = 0
    disk_full = False
    errors: List[str] = []

    SPEED_WINDOW_SECONDS = 8.0
    SPEED_STALL_TIMEOUT_SECONDS = 12.0

    start_time = time.time()
    copy_lock = threading.Lock()
    speed_records: deque[Tuple[float, int]] = deque([(0.0, 0)])
    last_broadcast_time = 0.0
    current_speed_mb_s = 0.0
    current_speed_bps = 0.0
    pause_started_at: Optional[float] = start_time
    total_paused_seconds = 0.0
    last_active_write_time = 0.0
    current_file_index = 0
    current_status_label = "Preparing local copy..."
    active_file_total_bytes = 0
    active_file_copied_bytes = 0

    def _active_now_locked(wall_now: float) -> float:
        ref = pause_started_at if pause_started_at is not None else wall_now
        return max(0.0, ref - start_time - total_paused_seconds)

    def _pause_speed_clock_locked(wall_now: float) -> None:
        nonlocal pause_started_at
        if pause_started_at is None:
            pause_started_at = wall_now

    def _resume_speed_clock_locked(wall_now: float) -> None:
        nonlocal pause_started_at, total_paused_seconds, last_active_write_time
        if pause_started_at is not None:
            total_paused_seconds += max(0.0, wall_now - pause_started_at)
            pause_started_at = None
        last_active_write_time = _active_now_locked(wall_now)

    def _recompute_speed_locked(active_now: float) -> None:
        nonlocal current_speed_bps, current_speed_mb_s
        while len(speed_records) > 2 and (active_now - speed_records[1][0]) > SPEED_WINDOW_SECONDS:
            speed_records.popleft()

        if (
            len(speed_records) >= 2
            and (active_now - last_active_write_time) <= SPEED_STALL_TIMEOUT_SECONDS
        ):
            anchor_t, anchor_b = speed_records[0]
            dt = max(0.05, active_now - anchor_t)
            db = max(0, speed_records[-1][1] - anchor_b)
            if db > 0:
                current_speed_bps = db / dt
                current_speed_mb_s = round(current_speed_bps / (1024 * 1024), 1)
        elif (active_now - last_active_write_time) > SPEED_STALL_TIMEOUT_SECONDS:
            current_speed_bps = 0.0
            current_speed_mb_s = 0.0

    def emit_copy_progress(force: bool = False):
        nonlocal last_broadcast_time
        if not progress_callback:
            return
        now = time.time()
        payload: Optional[Dict[str, Any]] = None
        with copy_lock:
            if not force and (now - last_broadcast_time < 0.2):
                return
            last_broadcast_time = now

            if pause_started_at is None:
                _recompute_speed_locked(_active_now_locked(now))
            speed_bps = current_speed_bps

            is_graceful_stopping = bool(
                graceful_stop_event
                and graceful_stop_event.is_set()
                and not (cancel_event and cancel_event.is_set())
            )
            if is_graceful_stopping:
                rem_bytes = max(0, active_file_total_bytes - active_file_copied_bytes)
                effective_total_bytes = copied_bytes + rem_bytes
                in_flight_active = 1 if active_file_total_bytes > 0 and active_file_copied_bytes < active_file_total_bytes else 0
                effective_file_index = copied_count
                effective_total_files = copied_count + in_flight_active
            else:
                rem_bytes = max(0, total_bytes - copied_bytes)
                effective_total_bytes = total_bytes
                effective_file_index = current_file_index
                effective_total_files = total_files

            eta_sec = round(rem_bytes / speed_bps) if speed_bps > 1024 else 0
            pct = round((copied_bytes / effective_total_bytes) * 100, 1) if effective_total_bytes > 0 else 100

            payload = {
                "type": "copy_progress",
                "current_file": current_status_label,
                "file_index": effective_file_index,
                "total_files": effective_total_files,
                "copied_bytes": copied_bytes,
                "total_bytes": effective_total_bytes,
                "speed_mb_s": current_speed_mb_s,
                "eta_seconds": eta_sec,
                "destination": target_local_dir,
                "percent": pct,
            }
        if payload is not None:
            progress_callback(payload)

    stop_ticker = threading.Event()

    def _copy_ticker_loop():
        while not stop_ticker.wait(0.4):
            try:
                with copy_lock:
                    if pause_started_at is not None:
                        continue
                emit_copy_progress(force=True)
            except Exception:
                pass

    ticker_thread = threading.Thread(target=_copy_ticker_loop, daemon=True)
    ticker_thread.start()

    card_root = card_path.rstrip("\\/") + os.sep
    target_root = target_local_dir.rstrip("\\/") + os.sep
    real_card_path = resolve_real_path(card_path)
    real_target_dir = resolve_real_path(target_local_dir)
    if camera_subfolder is not None:
        route_sub = sanitize_route_segment(camera_subfolder)
    elif is_per_camera_routing_enabled():
        route_sub = resolve_camera_route_name(card_path)
    else:
        route_sub = ""
    effective_target_root = os.path.join(target_root, route_sub) if route_sub else target_root
    receipt_label = route_sub or resolve_camera_route_name(card_path)
    receipt_records: List[Dict[str, Any]] = []

    try:
        for idx, item in enumerate(rows):
            if (cancel_event and cancel_event.is_set()) or (graceful_stop_event and graceful_stop_event.is_set()):
                break
            rel_path = normalize_rel_path(item.get("rel_path", ""))
            fname = item.get("filename") or os.path.basename(rel_path)
            if not rel_path:
                errors.append(f"Invalid empty relative path for {fname}")
                continue

            clean_rel_os = rel_path.replace("/", os.sep)
            src_abs = os.path.normpath(os.path.join(card_root, clean_rel_os))
            dst_abs = os.path.normpath(os.path.join(effective_target_root, clean_rel_os))

            if (
                not is_path_within(src_abs, card_path)
                or _is_reparse_or_symlink(src_abs)
                or not is_path_within(resolve_real_path(src_abs), real_card_path)
            ):
                err_msg = f"Blocked unsafe source relative path outside card root: {rel_path}"
                errors.append(err_msg)
                add_log("ERROR", err_msg)
                continue

            dst_parent = os.path.dirname(dst_abs)
            if (
                not is_path_within(dst_abs, target_local_dir)
                or _is_reparse_or_symlink(dst_abs)
                or not is_path_within(resolve_real_path(dst_abs), real_target_dir)
                or not is_path_within(resolve_real_path(dst_parent), real_target_dir)
            ):
                err_msg = f"Blocked unsafe destination relative path outside backup root: {rel_path}"
                errors.append(err_msg)
                add_log("ERROR", err_msg)
                continue

            if not os.path.isfile(src_abs):
                errors.append(f"Source file not found on card: {src_abs}")
                continue

            part_path: Optional[str] = None
            reserved_dst: Optional[str] = None
            bytes_added_for_file = 0
            try:
                src_stat = os.stat(src_abs)
                src_size = src_stat.st_size
                known_src_md5 = item.get("md5")

                os.makedirs(dst_parent, exist_ok=True)
                final_dst = dst_abs

                # Never overwrite an existing destination file (nor treat a symlink/hardlink to src as independent)
                if os.path.exists(dst_abs):
                    is_identical = False
                    same_physical = False
                    try:
                        same_physical = os.path.samefile(src_abs, dst_abs)
                    except OSError:
                        same_physical = False
                    if os.path.isfile(dst_abs) and not _is_reparse_or_symlink(dst_abs) and not same_physical:
                        dst_existing_stat = os.stat(dst_abs)
                        if dst_existing_stat.st_size == src_size:
                            src_md5_check = known_src_md5 or compute_file_md5(src_abs, cancel_event=cancel_event)
                            dst_md5_check = compute_file_md5(dst_abs, cancel_event=cancel_event)
                            if dst_md5_check.lower() == src_md5_check.lower():
                                is_identical = True
                                known_src_md5 = src_md5_check

                    if is_identical:
                        dst_stat = os.stat(dst_abs)
                        rel_for_local = normalize_rel_path(os.path.relpath(dst_abs, target_local_dir))
                        upsert_local_file(
                            rel_for_local,
                            dst_abs,
                            os.path.basename(dst_abs),
                            dst_stat.st_size,
                            dst_stat.st_mtime,
                            known_src_md5,
                            root_dir=target_local_dir,
                        )
                        updated_row = update_card_file_status(
                            rel_path=rel_path,
                            card_path=card_path,
                            row_id=item.get("id"),
                            md5=known_src_md5,
                            local_status="MATCHED",
                            local_path=dst_abs,
                            local_md5=known_src_md5,
                        )
                        with copy_lock:
                            copied_bytes += src_size
                            current_file_index = idx + 1
                            current_status_label = fname
                            if speed_records:
                                adjusted = deque((t, b + src_size) for t, b in speed_records)
                                speed_records.clear()
                                speed_records.extend(adjusted)
                            else:
                                speed_records.append((_active_now_locked(time.time()), copied_bytes))
                        copied_count += 1
                        skipped_identical_count += 1
                        receipt_records.append({
                            "filename": os.path.basename(dst_abs),
                            "rel_path": rel_path,
                            "file_size": dst_stat.st_size,
                            "local_path": dst_abs,
                            "local_md5": known_src_md5 or "",
                            "gdrive_id": item.get("gdrive_id") or "",
                            "gdrive_md5": item.get("gdrive_md5") or "",
                            "status": "verified_existing",
                            "notes": "skipped_overwrite_identical_md5",
                        })
                        add_log("INFO", f"Skipped overwrite for identical existing backup: {dst_abs}")
                        if updated_row and progress_callback:
                            progress_callback({"type": "file_status_updated", "file": updated_row})
                        emit_copy_progress(force=True)
                        continue
                    else:
                        final_dst = _next_collision_safe_path(dst_abs)
                        collisions_count += 1
                        add_log(
                            "WARNING",
                            f"Collision detected at '{dst_abs}' (size/MD5 differs from card). Writing to '{final_dst}' instead.",
                        )

                free_bytes = _safe_free_bytes(target_local_dir)
                if free_bytes is not None and src_size > free_bytes:
                    disk_full = True
                    skipped_no_space_count += 1
                    add_log(
                        "WARNING",
                        f"Skipped copying {fname}: needs {_fmt_bytes_short(src_size)}, only {_fmt_bytes_short(free_bytes)} free on {target_local_dir}.",
                    )
                    remaining_rows = rows[idx + 1:]
                    if remaining_rows and all(int(r.get("file_size") or 0) > free_bytes for r in remaining_rows):
                        skipped_no_space_count += len(remaining_rows)
                        break
                    continue

                part_path = f"{final_dst}.{os.getpid()}.{uuid.uuid4().hex[:8]}.part"
                chunk_size = 4 * 1024 * 1024
                stream_hasher = hashlib.md5()
                written_bytes = 0

                with copy_lock:
                    current_file_index = idx + 1
                    current_status_label = fname
                    active_file_total_bytes = src_size
                    active_file_copied_bytes = 0

                with open(src_abs, "rb") as fsrc, open(part_path, "wb") as fdst:
                    with copy_lock:
                        _resume_speed_clock_locked(time.time())
                    try:
                        while True:
                            if cancel_event and cancel_event.is_set():
                                raise _CopyCancelledError("Local copy cancelled by user.")
                            buf = fsrc.read(chunk_size)
                            if not buf:
                                break
                            fdst.write(buf)
                            stream_hasher.update(buf)
                            n = len(buf)
                            written_bytes += n
                            bytes_added_for_file += n
                            now = time.time()
                            with copy_lock:
                                copied_bytes += n
                                active_file_copied_bytes += n
                                active_now = _active_now_locked(now)
                                last_active_write_time = active_now
                                speed_records.append((active_now, copied_bytes))
                                while len(speed_records) > 2 and (active_now - speed_records[1][0]) > SPEED_WINDOW_SECONDS:
                                    speed_records.popleft()
                            emit_copy_progress(force=False)
                    finally:
                        end_wall = time.time()
                        with copy_lock:
                            end_active = _active_now_locked(end_wall)
                            if bytes_added_for_file > 0 and (not speed_records or speed_records[-1][1] != copied_bytes):
                                speed_records.append((end_active, copied_bytes))
                            _recompute_speed_locked(end_active)
                            _pause_speed_clock_locked(end_wall)

                    if cancel_event and cancel_event.is_set():
                        raise _CopyCancelledError("Local copy cancelled by user.")
                    with copy_lock:
                        current_status_label = f"Verifying {fname}..."
                    emit_copy_progress(force=True)
                    fdst.flush()
                    os.fsync(fdst.fileno())

                shutil.copystat(src_abs, part_path)

                # Verify written byte count == source size and MD5 matches
                part_stat = os.stat(part_path)
                if written_bytes != src_size or part_stat.st_size != src_size:
                    raise IOError(
                        f"Size verification failed for {fname}: source={src_size}, written={written_bytes}, part={part_stat.st_size}"
                    )

                streamed_md5 = stream_hasher.hexdigest()
                if known_src_md5 and streamed_md5.lower() != known_src_md5.lower():
                    raise IOError(f"Source MD5 changed/mismatched while copying {fname}: expected {known_src_md5}, got {streamed_md5}")

                written_md5 = compute_file_md5(part_path, cancel_event=cancel_event)
                if written_md5.lower() != streamed_md5.lower():
                    raise IOError(f"Written .part MD5 mismatch for {fname}: streamed {streamed_md5}, on-disk {written_md5}")

                # Atomically reserve non-existing final_dst via O_CREAT|O_EXCL before os.replace promotion
                while True:
                    if os.path.lexists(final_dst):
                        final_dst = _next_collision_safe_path(final_dst)
                        collisions_count += 1
                        add_log("WARNING", f"Concurrent destination collision avoided; promoting copy to '{final_dst}'.")
                    try:
                        fd_res = os.open(final_dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                        os.close(fd_res)
                        reserved_dst = final_dst
                        break
                    except FileExistsError:
                        final_dst = _next_collision_safe_path(final_dst)
                        collisions_count += 1
                        add_log("WARNING", f"Concurrent destination collision avoided; promoting copy to '{final_dst}'.")

                os.replace(part_path, final_dst)
                reserved_dst = None

                dst_stat = os.stat(final_dst)
                rel_for_local = normalize_rel_path(os.path.relpath(final_dst, target_local_dir))
                upsert_local_file(
                    rel_for_local,
                    final_dst,
                    os.path.basename(final_dst),
                    dst_stat.st_size,
                    dst_stat.st_mtime,
                    streamed_md5,
                    root_dir=target_local_dir,
                )

                updated_row = update_card_file_status(
                    rel_path=rel_path,
                    card_path=card_path,
                    row_id=item.get("id"),
                    md5=streamed_md5,
                    local_status="MATCHED",
                    local_path=final_dst,
                    local_md5=streamed_md5,
                )
                copied_count += 1
                receipt_records.append({
                    "filename": os.path.basename(final_dst),
                    "rel_path": rel_path,
                    "file_size": dst_stat.st_size,
                    "local_path": final_dst,
                    "local_md5": streamed_md5,
                    "gdrive_id": item.get("gdrive_id") or "",
                    "gdrive_md5": item.get("gdrive_md5") or "",
                    "status": "copied",
                    "notes": f"routed:{route_sub}" if route_sub else "",
                })
                if updated_row and progress_callback:
                    progress_callback({"type": "file_status_updated", "file": updated_row})

                with copy_lock:
                    current_status_label = fname
                emit_copy_progress(force=True)
            except _CopyCancelledError:
                with copy_lock:
                    _pause_speed_clock_locked(time.time())
                    copied_bytes = max(0, copied_bytes - bytes_added_for_file)
                    speed_records.clear()
                    speed_records.append((_active_now_locked(time.time()), copied_bytes))
                break
            except Exception as e:
                with copy_lock:
                    _pause_speed_clock_locked(time.time())
                    copied_bytes = max(0, copied_bytes - bytes_added_for_file)
                    speed_records.clear()
                    speed_records.append((_active_now_locked(time.time()), copied_bytes))
                if part_path and os.path.exists(part_path):
                    try:
                        os.remove(part_path)
                    except OSError:
                        pass
                    part_path = None
                if _is_disk_full_error(e):
                    disk_full = True
                    skipped_no_space_count += 1
                    add_log("WARNING", f"Destination drive full while copying {rel_path} to {target_local_dir}: {e}")
                    rem_free = _safe_free_bytes(target_local_dir)
                    remaining_rows = rows[idx + 1:]
                    if rem_free is None or rem_free <= 0 or (
                        remaining_rows and all(int(r.get("file_size") or 0) > rem_free for r in remaining_rows)
                    ):
                        skipped_no_space_count += len(remaining_rows)
                        break
                else:
                    errors.append(f"Failed copying {fname}: {str(e)}")
                    add_log("ERROR", f"Failed copying {rel_path} to local: {e}")
            finally:
                with copy_lock:
                    _pause_speed_clock_locked(time.time())
                    active_file_total_bytes = 0
                    active_file_copied_bytes = 0
                if reserved_dst and os.path.lexists(reserved_dst):
                    try:
                        os.remove(reserved_dst)
                    except OSError:
                        pass
                if part_path and os.path.exists(part_path):
                    try:
                        os.remove(part_path)
                    except OSError:
                        pass
    finally:
        stop_ticker.set()
        ticker_thread.join(timeout=1.0)

    if skipped_no_space_count > 0:
        remaining_free = _safe_free_bytes(target_local_dir)
        free_note = f" ({_fmt_bytes_short(remaining_free)} free)" if remaining_free is not None else ""
        space_msg = (
            f"Destination '{target_local_dir}' ran out of space{free_note}: "
            f"{skipped_no_space_count} file(s) could not be copied."
        )
        errors.append(space_msg)
        add_log("WARNING", space_msg)

    was_cancelled = bool(
        (cancel_event and cancel_event.is_set())
        or (graceful_stop_event and graceful_stop_event.is_set())
    )
    if was_cancelled:
        add_log("INFO", f"Local copy stopped by user: {copied_count}/{total_files} files copied to {target_local_dir}.")
    else:
        add_log(
            "INFO",
            f"Local copy completed: {copied_count}/{total_files} files processed to {target_local_dir} "
            f"(skipped_identical={skipped_identical_count}, collisions={collisions_count}, skipped_no_space={skipped_no_space_count}).",
        )
    receipt_meta = None
    if receipt_records:
        try:
            receipt_meta = write_verification_receipt(
                action="local_copy",
                source_path=card_path,
                source_label=receipt_label,
                records=receipt_records,
                extra_local_dir=target_local_dir,
            )
        except Exception as rec_exc:
            add_log("WARNING", f"Could not write local copy verification receipt: {rec_exc}")

    return {
        "copied_count": copied_count,
        "skipped_identical_count": skipped_identical_count,
        "collisions_count": collisions_count,
        "skipped_no_space_count": skipped_no_space_count,
        "disk_full": disk_full,
        "total_files": total_files,
        "copied_bytes": copied_bytes,
        "total_bytes": total_bytes,
        "errors": errors,
        "cancelled": was_cancelled,
        "receipt": receipt_meta,
    }


def delete_backed_up_files_from_card(
    card_path: str,
    rel_paths: List[str],
    allow_cloud_only: bool = False,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    allow_backup_overlap: bool = False,
) -> Dict[str, Any]:
    """
    Safely deletes selected files from the CFexpress card with live cryptographic verification:
    - Matches strictly by row id or normalized (card_path, rel_path) — NEVER bare filename.
    - Enforces os.path.commonpath() containment inside card_path and refuses backup paths.
    - Live-verifies against the physical card file (exact size + MD5) regardless of UI matching mode,
      including refusing unverified filename_only matches unless live size + MD5 matches.
    - Requires a live-verified local backup by default. Only allows deleting CLOUD_ONLY files when
      `allow_cloud_only=True` AND Google Drive API live-verifies exact size + md5Checksum.
    """
    if allow_backup_overlap:
        card_path = validate_staging_path(card_path)
    else:
        card_path = validate_card_path_against_backups(card_path)
    if not card_path or not os.path.isdir(card_path):
        err = f"CFexpress card is not mounted or path is invalid: {card_path}"
        add_log("ERROR", err)
        raise ValueError(err)

    if not rel_paths:
        return {"deleted_count": 0, "freed_bytes": 0, "errors": []}

    conn = get_connection()
    try:
        c = conn.cursor()
        norm_card = normalize_abs_key(card_path).lower()
        c.execute("SELECT * FROM card_files_cache WHERE LOWER(card_path) = ?", (norm_card,))
        all_card_rows = [dict(r) for r in c.fetchall()]
    finally:
        conn.close()

    lookup_by_rel: Dict[str, Dict[str, Any]] = {}
    lookup_by_id: Dict[str, Dict[str, Any]] = {}

    for r in all_card_rows:
        rp_norm = normalize_rel_path(r.get("rel_path", "")).lower()
        rid = str(r.get("id", ""))
        if rp_norm:
            lookup_by_rel[rp_norm] = r
        if rid:
            lookup_by_id[rid] = r

    matched_records: List[Dict[str, Any]] = []
    seen_keys: set[Any] = set()
    errors: List[str] = []

    for p in rel_paths:
        p_str = str(p).strip()
        p_rel = normalize_rel_path(p_str).lower()
        target = lookup_by_id.get(p_str) if p_str.isdigit() else None
        if target is None and p_rel:
            target = lookup_by_rel.get(p_rel)

        if target:
            unique_k = target.get("id") or normalize_rel_path(target.get("rel_path", "")).lower()
            if unique_k not in seen_keys:
                seen_keys.add(unique_k)
                matched_records.append(target)
        else:
            errors.append(f"File '{p_str}' was not found in card cache for {card_path} (exact path/id required).")

    if not matched_records:
        err_msg = f"None of the requested files matched the card cache for {card_path}."
        errors.append(err_msg)
        add_log("ERROR", err_msg)
        return {"deleted_count": 0, "freed_bytes": 0, "errors": errors}

    deleted_row_ids: List[int] = []
    deleted_rel_paths: List[str] = []
    receipt_records: List[Dict[str, Any]] = []
    freed_bytes = 0
    candidate_prune_dirs: set[str] = set()
    card_root = card_path.rstrip("\\/") + os.sep
    real_card_path = resolve_real_path(card_path)
    clean_previews_enabled = (get_setting("clean_lowres_previews", "true") or "true").lower() != "false"
    previews_deleted_count = 0
    previews_freed_bytes = 0

    raw_local_roots = list(get_local_backup_paths())
    save_dir = get_local_save_path()
    if save_dir:
        raw_local_roots.append(save_dir)
    configured_local_roots: List[Tuple[str, str]] = []
    seen_local_keys: set[str] = set()
    for lr in raw_local_roots:
        cleaned_lr = clean_path(lr)
        if not cleaned_lr:
            continue
        k = normalize_abs_key(cleaned_lr)
        if k not in seen_local_keys:
            seen_local_keys.add(k)
            configured_local_roots.append((cleaned_lr, resolve_real_path(cleaned_lr)))

    total_matched = len(matched_records)
    processed_count = 0
    last_progress_emit = 0.0
    unmount_recorded = False
    cloud_fatal_recorded = False

    state_lock = threading.Lock()
    db_lock = threading.Lock()
    hash_semaphore = threading.Semaphore(DELETE_HASH_CONCURRENCY)
    abort_event = threading.Event()

    def _record_error(msg: str) -> None:
        with state_lock:
            errors.append(msg)

    def _record_cloud_fatal(msg: str) -> None:
        nonlocal cloud_fatal_recorded
        with state_lock:
            if not cloud_fatal_recorded:
                cloud_fatal_recorded = True
                errors.append(msg)

    def _hash_card_file(path: str) -> str:
        with hash_semaphore:
            return compute_file_md5(path)

    def _is_within_configured_backups(candidate_path: str) -> bool:
        if not candidate_path or not configured_local_roots:
            return False
        real_cand = resolve_real_path(candidate_path)
        for root_p, real_root in configured_local_roots:
            if is_path_within(candidate_path, root_p) and is_path_within(real_cand, real_root):
                return True
        return False

    def _process_item(item: Dict[str, Any]) -> None:
        nonlocal freed_bytes, processed_count, last_progress_emit, unmount_recorded

        if abort_event.is_set():
            return
        if not os.path.isdir(card_path):
            abort_event.set()
            with state_lock:
                if not unmount_recorded:
                    unmount_recorded = True
                    errors.append("Card was unmounted during deletion; aborting remaining deletes.")
            return

        row_id = item.get("id")
        rel_path = normalize_rel_path(item.get("rel_path", ""))
        fname = item.get("filename") or os.path.basename(rel_path)
        local_status = item.get("local_status")
        local_path = item.get("local_path")
        gdrive_status = item.get("gdrive_status")
        gdrive_id = item.get("gdrive_id")

        item_processed = True
        try:
            if not rel_path:
                _record_error(f"Blocked: empty relative path for record {row_id}.")
                return

            card_file_path = os.path.normpath(os.path.join(card_root, rel_path.replace("/", os.sep)))
            if (
                not is_path_within(card_file_path, card_path)
                or _is_reparse_or_symlink(card_file_path)
                or not is_path_within(resolve_real_path(card_file_path), real_card_path)
            ):
                _record_error(f"Blocked unsafe path outside card root: {rel_path}")
                return

            try:
                card_stat = os.lstat(card_file_path)
            except OSError:
                _record_error(f"Skipped {fname}: file does not exist on card at {card_file_path}.")
                return

            if _is_reparse_or_symlink(card_file_path, card_stat) or not stat_mod.S_ISREG(card_stat.st_mode):
                _record_error(f"Blocked unsafe non-regular card entry: {rel_path}")
                return

            card_size = card_stat.st_size
            card_mtime_ns = card_stat.st_mtime_ns
            card_dev = getattr(card_stat, "st_dev", 0) or 0
            card_ino = getattr(card_stat, "st_ino", 0) or 0
            if card_size <= 0:
                _record_error(f"Blocked {fname}: refusing to delete 0-byte file without positive size.")
                return

            def _is_same_or_inside_card(candidate_path: str) -> bool:
                if not candidate_path:
                    return False
                if is_path_within(candidate_path, card_path) or is_path_within(resolve_real_path(candidate_path), real_card_path):
                    return True
                try:
                    return os.path.samefile(card_file_path, candidate_path)
                except OSError:
                    return False

            card_md5: Optional[str] = None
            verified_local = False
            local_outside_configured = False
            has_local_file = bool(local_status == "MATCHED" and local_path and os.path.isfile(local_path))

            # 1. Verify local backup live on disk (exists, outside card_path, within configured backups, exact size before MD5)
            if has_local_file and local_path and _is_same_or_inside_card(local_path):
                if not allow_backup_overlap:
                    _record_error(f"Blocked {fname}: local_path points inside the card itself ({local_path}).")
                    return
                # Legacy local-folder rows may have self-matched local_path; look for an independent backup outside card_path
                alt_match = find_local_match(
                    fname,
                    card_size,
                    matching_mode="filename_and_size",
                    exclude_root=card_path,
                    allowed_roots=[r[0] for r in configured_local_roots],
                )
                alt_path = alt_match.get("abs_path") if alt_match else None
                if (
                    alt_path
                    and os.path.isfile(alt_path)
                    and not _is_same_or_inside_card(alt_path)
                    and _is_within_configured_backups(alt_path)
                ):
                    local_path = alt_path
                    has_local_file = True
                else:
                    local_path = None
                    has_local_file = False
                    with db_lock:
                        new_overall = "CLOUD_ONLY" if (gdrive_status == "MATCHED" and gdrive_id) else "NEW"
                        update_card_file_status(
                            rel_path=rel_path,
                            card_path=card_path,
                            row_id=row_id,
                            local_status="MISSING",
                            local_path=None,
                            local_md5=None,
                            overall_status=new_overall,
                        )

            if has_local_file and local_path and not _is_within_configured_backups(local_path):
                local_outside_configured = True
                verified_local = False
            elif has_local_file and local_path:
                try:
                    loc_size = os.stat(local_path).st_size
                except OSError:
                    loc_size = -1

                if loc_size == card_size:
                    loc_future = (
                        local_hash_executor.submit(compute_file_md5, local_path)
                        if local_hash_executor is not None
                        else None
                    )
                    try:
                        card_md5 = _hash_card_file(card_file_path)
                    except OSError as e:
                        if loc_future is not None:
                            loc_future.cancel()
                        _record_error(f"Blocked {fname}: could not read card file for live verification ({e}).")
                        return

                    loc_md5: Optional[str] = None
                    try:
                        loc_md5 = loc_future.result() if loc_future is not None else compute_file_md5(local_path)
                    except OSError:
                        loc_md5 = None

                    if loc_md5 is not None and loc_md5.lower() == card_md5.lower():
                        verified_local = True
            elif local_status == "MATCHED":
                # Self-heal missing local backup file: local_path=None writes SQL NULL via _UNSET sentinel
                with db_lock:
                    if local_path:
                        remove_stale_local_file_by_path(local_path)
                    new_overall = "CLOUD_ONLY" if (gdrive_status == "MATCHED" and gdrive_id) else "NEW"
                    update_card_file_status(
                        rel_path=rel_path,
                        card_path=card_path,
                        row_id=row_id,
                        local_status="MISSING",
                        local_path=None,
                        local_md5=None,
                        overall_status=new_overall,
                    )

            # 2. Enforce backup verification policy before deleting
            if not verified_local:
                if not allow_cloud_only:
                    if local_outside_configured:
                        _record_error(
                            f"Blocked {fname}: local backup '{local_path}' is outside configured local backup directories."
                        )
                    elif has_local_file:
                        _record_error(
                            f"Blocked {fname}: local backup '{local_path}' failed live size + MD5 verification against card file."
                        )
                    elif gdrive_status == "MATCHED" and gdrive_id:
                        _record_error(
                            f"Blocked {fname}: file is CLOUD_ONLY (no verified local backup) and allow_cloud_only is disabled."
                        )
                    else:
                        _record_error(f"Blocked {fname}: no verified local backup found.")
                    return

                # Explicit cloud-only opt-in: require live Drive API size + md5Checksum verification
                if not (gdrive_status == "MATCHED" and gdrive_id):
                    _record_error(f"Blocked {fname}: neither verified local backup nor matched Google Drive backup exists.")
                    return

                if drive_verifier is not None:
                    fatal_err = drive_verifier.get_fatal_error()
                    if fatal_err:
                        _record_cloud_fatal(fatal_err)
                        if not has_local_candidates:
                            abort_event.set()
                        item_processed = False
                        return
                    # Fail fast on Drive metadata/size before hashing multi-GB files on disk
                    remote_md5, cloud_err = drive_verifier.check_metadata_before_hash(
                        file_id=gdrive_id,
                        expected_size=card_size,
                    )
                    if cloud_err or not remote_md5:
                        fatal_err = drive_verifier.get_fatal_error()
                        if fatal_err:
                            _record_cloud_fatal(fatal_err)
                            if not has_local_candidates:
                                abort_event.set()
                            item_processed = False
                            return
                        _record_error(f"Blocked {fname}: cloud backup verification failed ({cloud_err}).")
                        return
                    if card_md5 is None:
                        try:
                            card_md5 = _hash_card_file(card_file_path)
                        except OSError as e:
                            _record_error(f"Blocked {fname}: could not read card file for live verification ({e}).")
                            return
                    if remote_md5 != card_md5.strip().lower():
                        _record_error(
                            f"Blocked {fname}: cloud backup verification failed "
                            f"(Google Drive MD5 mismatch ({remote_md5} != {card_md5}))."
                        )
                        return
                else:
                    if card_md5 is None:
                        try:
                            card_md5 = _hash_card_file(card_file_path)
                        except OSError as e:
                            _record_error(f"Blocked {fname}: could not read card file for live verification ({e}).")
                            return
                    cloud_ok, cloud_err = verify_gdrive_file_live(
                        file_id=gdrive_id,
                        expected_size=card_size,
                        expected_md5=card_md5,
                    )
                    if not cloud_ok:
                        _record_error(f"Blocked {fname}: cloud backup verification failed ({cloud_err}).")
                        return

            if abort_event.is_set():
                item_processed = False
                return

            # Pre-unlink TOCTOU guard: re-verify card file identity, ancestor realpath containment, and local backup
            def _verify_pre_unlink_state() -> Optional[str]:
                if (
                    not is_path_within(card_file_path, card_path)
                    or not is_path_within(resolve_real_path(card_file_path), real_card_path)
                ):
                    return f"Blocked {fname}: card path escaped card root during verification."
                try:
                    pre_del_stat = os.lstat(card_file_path)
                except OSError as e:
                    return f"Blocked {fname}: card file disappeared before deletion ({e})."
                if (
                    _is_reparse_or_symlink(card_file_path, pre_del_stat)
                    or not stat_mod.S_ISREG(pre_del_stat.st_mode)
                    or pre_del_stat.st_size != card_size
                    or pre_del_stat.st_mtime_ns != card_mtime_ns
                ):
                    return f"Blocked {fname}: card file changed during verification; refusing to delete."
                if card_dev and card_ino:
                    pre_dev = getattr(pre_del_stat, "st_dev", 0) or 0
                    pre_ino = getattr(pre_del_stat, "st_ino", 0) or 0
                    if (pre_dev, pre_ino) != (card_dev, card_ino):
                        return f"Blocked {fname}: card file inode changed during verification; refusing to delete."
                if verified_local:
                    if (
                        not local_path
                        or not os.path.isfile(local_path)
                        or _is_same_or_inside_card(local_path)
                        or not _is_within_configured_backups(local_path)
                    ):
                        return f"Blocked {fname}: local backup disappeared or became invalid before deletion."
                return None

            # 3. Safe to delete physical card file (retry up to 3 attempts, re-verifying TOCTOU guard each attempt)
            deleted = False
            toctou_err: Optional[str] = None
            last_err: Optional[Exception] = None
            for _ in range(3):
                toctou_err = _verify_pre_unlink_state()
                if toctou_err:
                    break
                try:
                    try:
                        os.remove(card_file_path)
                    except PermissionError:
                        toctou_err = _verify_pre_unlink_state()
                        if toctou_err:
                            break
                        os.chmod(card_file_path, stat_mod.S_IWRITE)
                        os.remove(card_file_path)
                    deleted = True
                    break
                except Exception as e:
                    last_err = e
                    time.sleep(0.25)

            if toctou_err:
                _record_error(toctou_err)
                return

            if deleted:
                with db_lock:
                    delete_card_files(
                        card_path,
                        rel_paths=[rel_path],
                        row_ids=[int(row_id)] if row_id is not None else None,
                    )
                with state_lock:
                    if row_id is not None:
                        deleted_row_ids.append(int(row_id))
                    deleted_rel_paths.append(rel_path)
                    freed_bytes += card_size
                    candidate_prune_dirs.add(os.path.dirname(card_file_path))
                    receipt_records.append({
                        "filename": fname,
                        "rel_path": rel_path,
                        "file_size": card_size,
                        "local_path": local_path or "",
                        "local_md5": card_md5 or item.get("local_md5") or "",
                        "gdrive_id": gdrive_id or "",
                        "gdrive_md5": item.get("gdrive_md5") or "",
                        "status": "deleted_from_source",
                        "notes": "verified_before_delete",
                    })
            else:
                _record_error(f"Failed to delete {fname} from card: {last_err}")
        except Exception as exc:
            _record_error(f"Unexpected error processing {fname}: {exc}")
        finally:
            if item_processed:
                progress_payload: Optional[Dict[str, Any]] = None
                with state_lock:
                    processed_count += 1
                    if progress_callback:
                        now = time.monotonic()
                        if (
                            processed_count == 1
                            or processed_count >= total_matched
                            or (now - last_progress_emit) >= DELETE_PROGRESS_MIN_INTERVAL
                        ):
                            last_progress_emit = now
                            progress_payload = {
                                "type": "delete_progress",
                                "current_file": fname,
                                "file_index": processed_count,
                                "total_files": total_matched,
                                "percent": round((processed_count / total_matched) * 100, 1),
                                "freed_bytes": freed_bytes,
                                "deleted_count": len(deleted_rel_paths),
                            }
                if progress_payload is not None and progress_callback:
                    progress_callback(progress_payload)

    with ExitStack() as stack:
        use_fast_drive_verifier = allow_cloud_only and (verify_gdrive_file_live is _DEFAULT_VERIFY_GDRIVE_FILE_LIVE)
        drive_verifier = stack.enter_context(GDriveLiveVerifier()) if use_fast_drive_verifier else None
        has_local_candidates = any(item.get("local_path") for item in matched_records)
        local_hash_executor = (
            stack.enter_context(
                ThreadPoolExecutor(max_workers=max(1, min(DELETE_LOCAL_HASH_WORKERS, total_matched)))
            )
            if has_local_candidates
            else None
        )
        worker_count = max(1, min(DELETE_VERIFY_WORKERS, total_matched))
        worker_executor = stack.enter_context(ThreadPoolExecutor(max_workers=worker_count))
        futures = [worker_executor.submit(_process_item, item) for item in matched_records]
        for fut in futures:
            fut.result()

    # Prune empty camera subfolders inside DCIM deepest-first without removing DCIM root
    dcim_dir = os.path.join(card_path, "DCIM")
    if candidate_prune_dirs and os.path.isdir(dcim_dir):
        dcim_key = normalize_abs_key(dcim_dir)
        real_dcim = os.path.realpath(dcim_dir)
        for parent_dir in sorted(candidate_prune_dirs, key=lambda p: len(p), reverse=True):
            try:
                if (
                    is_path_within(parent_dir, dcim_dir)
                    and not _is_reparse_or_symlink(parent_dir)
                    and is_path_within(os.path.realpath(parent_dir), real_dcim)
                    and normalize_abs_key(parent_dir) != dcim_key
                ):
                    if os.path.isdir(parent_dir) and not os.listdir(parent_dir):
                        os.rmdir(parent_dir)
                        add_log("INFO", f"Pruned empty camera folder: {parent_dir}")
            except Exception:
                pass

    if deleted_row_ids or deleted_rel_paths:
        mb_freed = round(freed_bytes / (1024 * 1024), 1)
        add_log("INFO", f"Deleted {len(deleted_rel_paths)} verified backed-up files from CFx card (Freed {mb_freed} MB).")
        if clean_previews_enabled:
            try:
                companion_paths = find_companion_lowres_previews(card_path, deleted_rel_paths)
                if companion_paths:
                    prev_res = delete_lowres_previews(
                        card_path,
                        companion_paths,
                        allow_backup_overlap=allow_backup_overlap,
                    )
                    previews_deleted_count = int(prev_res.get("deleted_count", 0))
                    previews_freed_bytes = int(prev_res.get("freed_bytes", 0))
            except Exception as exc:
                add_log("WARNING", f"Low-res companion preview cleanup warning: {exc}")

    for err in errors:
        add_log("ERROR", err)

    receipt_meta = None
    if receipt_records:
        try:
            receipt_meta = write_verification_receipt(
                action="verified_delete",
                source_path=card_path,
                source_label=resolve_camera_route_name(card_path),
                records=receipt_records,
            )
        except Exception as rec_exc:
            add_log("WARNING", f"Could not write deletion verification receipt: {rec_exc}")

    return {
        "deleted_count": len(deleted_rel_paths),
        "freed_bytes": freed_bytes,
        "previews_deleted_count": previews_deleted_count,
        "previews_freed_bytes": previews_freed_bytes,
        "errors": errors,
        "receipt": receipt_meta,
    }


def _is_safe_regular_card_file(candidate_path: str, card_path: str, real_card_path: str) -> bool:
    if (
        not candidate_path
        or not is_path_within(candidate_path, card_path)
        or _is_reparse_or_symlink(candidate_path)
        or not is_path_within(resolve_real_path(candidate_path), real_card_path)
    ):
        return False
    try:
        st = os.lstat(candidate_path)
        return not _is_reparse_or_symlink(candidate_path, st) and stat_mod.S_ISREG(st.st_mode)
    except OSError:
        return False


def find_companion_lowres_previews(card_path: str, media_rel_paths: List[str]) -> List[str]:
    """
    Locates exact-stem DJI/camera low-res companion previews (.LRF, .LRV, .THM, .SCR)
    for the given media `rel_paths` inside `card_path` without ever touching primary media (.MP4/.WAV/RAW/JPG).
    """
    cp = clean_path(card_path)
    if not cp or not os.path.isdir(cp) or not media_rel_paths:
        return []

    real_card = resolve_real_path(cp)
    card_root = cp.rstrip("\\/") + os.sep
    found: List[str] = []
    seen_keys: set[str] = set()

    def _add_if_preview(abs_candidate: str) -> None:
        ext = os.path.splitext(abs_candidate)[1].upper()
        if ext not in ALL_LOWRES_PREVIEW_EXTENSIONS:
            return
        if not _is_safe_regular_card_file(abs_candidate, cp, real_card):
            return
        key = normalize_abs_key(abs_candidate).lower()
        if key not in seen_keys:
            seen_keys.add(key)
            found.append(os.path.normpath(abs_candidate))

    # Build case-insensitive directory index lazily per visited directory
    dir_listing_cache: Dict[str, Dict[str, str]] = {}

    def _lookup_in_dir(dir_path: str, target_names_lower: set[str]) -> None:
        if not os.path.isdir(dir_path):
            return
        if not is_path_within(dir_path, cp) or not is_path_within(resolve_real_path(dir_path), real_card):
            return
        d_key = normalize_abs_key(dir_path).lower()
        if d_key not in dir_listing_cache:
            mapping: Dict[str, str] = {}
            try:
                with os.scandir(dir_path) as it:
                    for entry in it:
                        if entry.is_file(follow_symlinks=False):
                            mapping[entry.name.lower()] = entry.path
            except OSError:
                pass
            dir_listing_cache[d_key] = mapping
        entries = dir_listing_cache[d_key]
        for target_lower in target_names_lower:
            hit = entries.get(target_lower)
            if hit:
                _add_if_preview(hit)

    for rel in media_rel_paths:
        rel_norm = normalize_rel_path(rel)
        if not rel_norm:
            continue
        media_abs = os.path.normpath(os.path.join(card_root, rel_norm.replace("/", os.sep)))
        if not is_path_within(media_abs, cp):
            continue
        parent_dir = os.path.dirname(media_abs)
        folder_name = os.path.basename(parent_dir)
        stem = os.path.splitext(os.path.basename(media_abs))[0]
        if not stem:
            continue
        stem_lower = stem.lower()

        # 1. Sibling .LRF / .LRV / .THM / .SCR in the same directory
        sibling_targets = {f"{stem_lower}{ext.lower()}" for ext in ALL_LOWRES_PREVIEW_EXTENSIONS}
        _lookup_in_dir(parent_dir, sibling_targets)

        # 2. DJI MISC/THM/<folder>/<stem>.THM | .SCR (and direct MISC/THM/<stem>.THM | .SCR)
        thm_targets = {f"{stem_lower}{ext.lower()}" for ext in LOWRES_THM_EXTENSIONS}
        if folder_name:
            _lookup_in_dir(os.path.join(cp, "MISC", "THM", folder_name), thm_targets)
        _lookup_in_dir(os.path.join(cp, "MISC", "THM"), thm_targets)

    return found


def scan_lowres_previews(card_path: str, allow_backup_overlap: bool = False) -> Dict[str, Any]:
    """
    Scans `card_path` for low-res preview companions (.LRF, .LRV, MISC/THM/*.THM|*.SCR)
    and classifies them into orphaned (parent video already deleted/offloaded), backed_up_pair, or active_pair.
    """
    empty_res = {
        "total_count": 0,
        "total_bytes": 0,
        "orphaned_count": 0,
        "orphaned_bytes": 0,
        "backed_up_pair_count": 0,
        "backed_up_pair_bytes": 0,
        "cleanable_count": 0,
        "cleanable_bytes": 0,
        "orphaned_paths": [],
        "backed_up_pair_paths": [],
    }
    if not card_path:
        return empty_res
    try:
        cp = validate_staging_path(card_path) if allow_backup_overlap else validate_card_path_against_backups(card_path)
    except ValueError:
        return empty_res
    if not cp or not os.path.isdir(cp):
        return empty_res

    real_card = resolve_real_path(cp)
    # Build set of live video stems per folder (and globally across DCIM) + backed-up status from cache
    video_stems_by_folder: Dict[str, set[str]] = {}
    all_video_stems: set[str] = set()
    for root, _, files in _walk_safe(cp):
        folder_key = os.path.basename(root).lower()
        for fname in files:
            if should_skip_file(fname):
                continue
            stem, ext = os.path.splitext(fname)
            if ext.upper() in VIDEO_PARENT_EXTENSIONS:
                full_p = os.path.join(root, fname)
                if _is_safe_regular_card_file(full_p, cp, real_card):
                    s_low = stem.lower()
                    all_video_stems.add(s_low)
                    video_stems_by_folder.setdefault(folder_key, set()).add(s_low)

    backed_up_stems: set[str] = set()
    for row in get_card_files_list(card_path=cp):
        if row.get("overall_status") == "FULLY_BACKED_UP":
            stem, ext = os.path.splitext(row.get("filename") or "")
            if ext.upper() in VIDEO_PARENT_EXTENSIONS and stem:
                backed_up_stems.add(stem.lower())

    total_count = 0
    total_bytes = 0
    orphaned_paths: List[str] = []
    orphaned_bytes = 0
    backed_up_pair_paths: List[str] = []
    backed_up_pair_bytes = 0

    misc_thm_root = os.path.join(cp, "MISC", "THM")
    for root, _, files in _walk_safe(cp):
        in_misc_thm = is_path_within(root, misc_thm_root)
        folder_key = os.path.basename(root).lower()
        for fname in files:
            if fname.startswith(".") or fname.startswith("$"):
                continue
            stem, ext = os.path.splitext(fname)
            ext_u = ext.upper()
            if ext_u in LOWRES_PREVIEW_EXTENSIONS:
                pass
            elif ext_u in LOWRES_THM_EXTENSIONS and in_misc_thm:
                pass
            else:
                continue

            abs_p = os.path.normpath(os.path.join(root, fname))
            if not _is_safe_regular_card_file(abs_p, cp, real_card):
                continue
            try:
                sz = os.path.getsize(abs_p)
            except OSError:
                continue

            total_count += 1
            total_bytes += sz
            stem_l = stem.lower()

            has_parent = (
                stem_l in video_stems_by_folder.get(folder_key, ())
                if in_misc_thm and folder_key != "thm"
                else stem_l in video_stems_by_folder.get(folder_key, ()) or stem_l in all_video_stems
            )
            if not has_parent:
                orphaned_paths.append(abs_p)
                orphaned_bytes += sz
            elif stem_l in backed_up_stems:
                backed_up_pair_paths.append(abs_p)
                backed_up_pair_bytes += sz

    cleanable_count = len(orphaned_paths) + len(backed_up_pair_paths)
    cleanable_bytes = orphaned_bytes + backed_up_pair_bytes
    return {
        "total_count": total_count,
        "total_bytes": total_bytes,
        "orphaned_count": len(orphaned_paths),
        "orphaned_bytes": orphaned_bytes,
        "backed_up_pair_count": len(backed_up_pair_paths),
        "backed_up_pair_bytes": backed_up_pair_bytes,
        "cleanable_count": cleanable_count,
        "cleanable_bytes": cleanable_bytes,
        "orphaned_paths": orphaned_paths,
        "backed_up_pair_paths": backed_up_pair_paths,
    }


def delete_lowres_previews(
    card_path: str,
    preview_abs_paths: List[str],
    allow_backup_overlap: bool = False,
) -> Dict[str, Any]:
    """
    Safely deletes low-res preview companion files (.LRF, .LRV, .THM, .SCR) inside `card_path`.
    Never deletes primary camera media (.MP4, .MOV, .WAV, RAW, photos).
    """
    cp = validate_staging_path(card_path) if allow_backup_overlap else validate_card_path_against_backups(card_path)
    if not cp or not os.path.isdir(cp):
        raise ValueError(f"Card path does not exist or is invalid: {card_path}")

    real_card = resolve_real_path(cp)
    misc_thm_root = os.path.join(cp, "MISC", "THM")
    misc_thm_key = normalize_abs_key(misc_thm_root)
    real_misc_thm = resolve_real_path(misc_thm_root)

    deleted_count = 0
    freed_bytes = 0
    errors: List[str] = []
    candidate_dirs: set[str] = set()

    for raw_p in preview_abs_paths:
        abs_p = os.path.normpath(os.path.abspath(str(raw_p)))
        ext = os.path.splitext(abs_p)[1].upper()
        if ext not in ALL_LOWRES_PREVIEW_EXTENSIONS:
            errors.append(f"Refused non-preview extension: {abs_p}")
            continue
        if not _is_safe_regular_card_file(abs_p, cp, real_card):
            continue
        try:
            sz = os.path.getsize(abs_p)
            try:
                os.remove(abs_p)
            except PermissionError:
                os.chmod(abs_p, stat_mod.S_IWRITE)
                os.remove(abs_p)
            deleted_count += 1
            freed_bytes += sz
            candidate_dirs.add(os.path.dirname(abs_p))
        except OSError as exc:
            errors.append(f"Failed deleting preview {os.path.basename(abs_p)}: {exc}")

    # Prune empty subfolders under MISC/THM/<folder> without removing MISC or MISC/THM
    if candidate_dirs and os.path.isdir(misc_thm_root):
        for pdir in sorted(candidate_dirs, key=len, reverse=True):
            try:
                if (
                    is_path_within(pdir, misc_thm_root)
                    and not _is_reparse_or_symlink(pdir)
                    and is_path_within(resolve_real_path(pdir), real_misc_thm)
                    and normalize_abs_key(pdir) != misc_thm_key
                ):
                    if os.path.isdir(pdir) and not os.listdir(pdir):
                        os.rmdir(pdir)
            except OSError:
                pass

    if deleted_count > 0:
        mb = round(freed_bytes / (1024 * 1024), 1)
        add_log("INFO", f"Cleaned {deleted_count} low-res preview file(s) from {cp} (Freed {mb} MB).")

    return {
        "deleted_count": deleted_count,
        "freed_bytes": freed_bytes,
        "errors": errors,
    }
