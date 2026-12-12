"""
Smart Upload & Rolling Cloud-Verified Local Cache Engine for Clean Sync.

Guarantees zero data loss:
1. Local files are copied atomically (.part -> fsync -> read-back MD5 -> O_CREAT|O_EXCL -> os.replace).
2. Local copies are pinned while queued/uploading to Google Drive so cache eviction never deletes in-use files.
3. Cache eviction ONLY deletes a local file after live Google Drive API verification (GDriveLiveVerifier)
   confirms trashed=false, ownedByMe!=false, exact byte size, and live md5Checksum == fresh local file MD5.
4. External source deletion defaults to `cloud_verified` (only after verified in Google Drive) and supports
   optional `after_local_copy` per-file deletion (immediately after verified atomic local copy + TOCTOU guard,
   with local copy pinned until cloud upload succeeds).
"""

import os
import stat as stat_mod
import threading
import time
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    from .database import (
        add_log,
        clean_path,
        delete_card_files,
        get_card_files_list,
        get_connection,
        get_local_backup_paths,
        get_local_save_path,
        get_matching_strictness,
        is_path_within,
        is_system_drive_root,
        normalize_abs_key,
        normalize_abs_path,
        normalize_rel_path,
        paths_overlap,
        remove_stale_local_file_by_path,
        resolve_real_path,
        update_card_file_status,
    )
    from .gdrive import (
        GDriveLiveVerifier,
        get_auth_status,
        upload_files_to_gdrive,
    )
    from .scanner import (
        _is_disk_full_error,
        _is_reparse_or_symlink,
        _safe_free_bytes,
        compute_file_md5,
        copy_files_to_local,
        delete_lowres_previews,
        find_companion_lowres_previews,
        scan_card_and_match,
        scan_lowres_previews,
    )
    from .volume_detector import (
        validate_card_path_against_backups,
        validate_staging_path,
    )
    from .camera_routing import (
        is_per_camera_routing_enabled,
        resolve_camera_route_name,
    )
    from .receipts import write_verification_receipt
except ImportError:
    from database import (
        add_log,
        clean_path,
        delete_card_files,
        get_card_files_list,
        get_connection,
        get_local_backup_paths,
        get_local_save_path,
        get_matching_strictness,
        is_path_within,
        is_system_drive_root,
        normalize_abs_key,
        normalize_abs_path,
        normalize_rel_path,
        paths_overlap,
        remove_stale_local_file_by_path,
        resolve_real_path,
        update_card_file_status,
    )
    from gdrive import (
        GDriveLiveVerifier,
        get_auth_status,
        upload_files_to_gdrive,
    )
    from scanner import (
        _is_disk_full_error,
        _is_reparse_or_symlink,
        _safe_free_bytes,
        compute_file_md5,
        copy_files_to_local,
        delete_lowres_previews,
        find_companion_lowres_previews,
        scan_card_and_match,
        scan_lowres_previews,
    )
    from volume_detector import (
        validate_card_path_against_backups,
        validate_staging_path,
    )
    from camera_routing import (
        is_per_camera_routing_enabled,
        resolve_camera_route_name,
    )
    from receipts import write_verification_receipt


# ----------------- Shared In-Use Local Path Registry ----------------- #
_in_use_lock = threading.Lock()
_in_use_counts: Dict[str, int] = {}
_cache_evict_lock = threading.Lock()


def pin_local_path(path: str) -> None:
    """Increment pin count for a local path so cache eviction will not delete it."""
    key = normalize_abs_key(path).lower()
    if not key:
        return
    with _in_use_lock:
        _in_use_counts[key] = _in_use_counts.get(key, 0) + 1


def unpin_local_path(path: str) -> None:
    """Decrement pin count for a local path."""
    key = normalize_abs_key(path).lower()
    if not key:
        return
    with _in_use_lock:
        cur = _in_use_counts.get(key, 0)
        if cur <= 1:
            _in_use_counts.pop(key, None)
        else:
            _in_use_counts[key] = cur - 1


def is_local_path_pinned(path: str) -> bool:
    key = normalize_abs_key(path).lower()
    if not key:
        return False
    with _in_use_lock:
        return _in_use_counts.get(key, 0) > 0


# ----------------- Live Cloud-Verified Cache Eviction ----------------- #
def _mark_card_rows_local_removed(local_path: str) -> None:
    """Updates any card_files_cache rows pointing to `local_path` without touching cloud status."""
    norm_loc = normalize_abs_key(local_path).lower()
    if not norm_loc:
        return
    conn = get_connection()
    try:
        with conn:
            conn.execute(
                """
                UPDATE card_files_cache
                SET local_status = 'MISSING',
                    local_path = NULL,
                    local_md5 = NULL,
                    overall_status = CASE
                        WHEN gdrive_status = 'MATCHED' THEN 'CLOUD_ONLY'
                        ELSE 'NEW'
                    END
                WHERE LOWER(REPLACE(local_path, '\\', '/')) = ?
                   OR LOWER(local_path) = ?
                """,
                (normalize_rel_path(local_path).lower(), norm_loc),
            )
    finally:
        conn.close()


def evict_cloud_verified_local_cache(
    target_local_dir: str,
    bytes_needed: int,
    protected_paths: Optional[set[str]] = None,
    cancel_event: Optional[threading.Event] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    verifier_factory: Callable[[], Any] = GDriveLiveVerifier,
) -> Dict[str, Any]:
    """
    Evicts oldest local files inside `target_local_dir` ONLY after live Google Drive API
    verification confirms:
      1. Drive item exists, is not trashed, and is owned by the authenticated user.
      2. Drive byte size == local file byte size (> 0).
      3. Drive md5Checksum == freshly computed MD5 of the local file on disk.
      4. Local path is not pinned/protected and satisfies TOCTOU size + mtime_ns invariants.
    """
    clean_dir = clean_path(target_local_dir)
    if not clean_dir or not os.path.isdir(clean_dir) or is_system_drive_root(clean_dir):
        return {
            "evicted_count": 0,
            "freed_bytes": 0,
            "verified_checked": 0,
            "skipped_unverified": 0,
            "errors": ["Invalid local cache directory for eviction."],
        }

    configured_roots = [clean_path(p) for p in get_local_backup_paths() if clean_path(p)]
    save_p = clean_path(get_local_save_path() or "")
    if save_p:
        configured_roots.append(save_p)
    if configured_roots and not any(paths_overlap(clean_dir, r) for r in configured_roots):
        return {
            "evicted_count": 0,
            "freed_bytes": 0,
            "verified_checked": 0,
            "skipped_unverified": 0,
            "errors": [f"Refusing to evict outside configured local backup roots: {clean_dir}"],
        }

    if bytes_needed <= 0:
        return {
            "evicted_count": 0,
            "freed_bytes": 0,
            "verified_checked": 0,
            "skipped_unverified": 0,
            "errors": [],
        }

    protected_keys = {normalize_abs_key(p).lower() for p in (protected_paths or set()) if p}
    real_dir = resolve_real_path(clean_dir)

    with _cache_evict_lock:
        conn = get_connection()
        try:
            c = conn.cursor()
            c.execute(
                """
                SELECT l.id, l.abs_path, l.filename, l.filename_lower, l.file_size, l.mtime, l.md5
                FROM local_files_cache l
                WHERE EXISTS (
                    SELECT 1 FROM gdrive_files_cache g
                    WHERE (g.name_lower = l.filename_lower AND g.size = l.file_size)
                       OR (l.md5 IS NOT NULL AND l.md5 != '' AND LOWER(g.md5_checksum) = LOWER(l.md5))
                )
                ORDER BY COALESCE(l.mtime, 0) ASC, l.id ASC
                """
            )
            local_candidates = [dict(r) for r in c.fetchall()]

            # Build quick lookup from cached gdrive_files_cache for candidate IDs
            c.execute("SELECT id, name_lower, size, md5_checksum FROM gdrive_files_cache")
            gdrive_by_name_size: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
            gdrive_by_md5: Dict[str, List[Dict[str, Any]]] = {}
            for gr in c.fetchall():
                gd = dict(gr)
                nl = (gd.get("name_lower") or "").strip().lower()
                sz = int(gd.get("size") or 0)
                md = (gd.get("md5_checksum") or "").strip().lower()
                if nl and sz > 0:
                    gdrive_by_name_size.setdefault((nl, sz), []).append(gd)
                if md:
                    gdrive_by_md5.setdefault(md, []).append(gd)
        finally:
            conn.close()

        evicted_count = 0
        freed_bytes = 0
        verified_checked = 0
        skipped_unverified = 0
        errors: List[str] = []

        if not local_candidates:
            return {
                "evicted_count": 0,
                "freed_bytes": 0,
                "verified_checked": 0,
                "skipped_unverified": 0,
                "errors": [],
            }

        with verifier_factory() as verifier:
            for item in local_candidates:
                if freed_bytes >= bytes_needed:
                    break
                if cancel_event and cancel_event.is_set():
                    break
                fatal = verifier.get_fatal_error()
                if fatal:
                    errors.append(fatal)
                    break

                abs_p = item.get("abs_path") or ""
                if not abs_p:
                    continue
                abs_key = normalize_abs_key(abs_p).lower()
                if abs_key in protected_keys or is_local_path_pinned(abs_p):
                    continue
                if (
                    not is_path_within(abs_p, clean_dir)
                    or _is_reparse_or_symlink(abs_p)
                    or not is_path_within(resolve_real_path(abs_p), real_dir)
                ):
                    continue

                try:
                    st = os.lstat(abs_p)
                except OSError:
                    continue
                if _is_reparse_or_symlink(abs_p, st) or not stat_mod.S_ISREG(st.st_mode) or st.st_size <= 0:
                    continue

                local_size = st.st_size
                local_mtime_ns = st.st_mtime_ns
                fname_lower = (item.get("filename_lower") or os.path.basename(abs_p)).strip().lower()
                cached_md5 = (item.get("md5") or "").strip().lower()

                candidate_drives: List[Dict[str, Any]] = []
                seen_ids: set[str] = set()
                if cached_md5:
                    for g in gdrive_by_md5.get(cached_md5, []):
                        if g["id"] not in seen_ids:
                            seen_ids.add(g["id"])
                            candidate_drives.append(g)
                for g in gdrive_by_name_size.get((fname_lower, local_size), []):
                    if g["id"] not in seen_ids:
                        seen_ids.add(g["id"])
                        candidate_drives.append(g)

                if not candidate_drives:
                    skipped_unverified += 1
                    continue

                fresh_md5: Optional[str] = None
                verified_drive_id: Optional[str] = None

                for gd in candidate_drives:
                    verified_checked += 1
                    remote_md5, err = verifier.check_metadata_before_hash(
                        file_id=gd["id"],
                        expected_size=local_size,
                    )
                    if err or not remote_md5:
                        if verifier.get_fatal_error():
                            break
                        continue

                    if fresh_md5 is None:
                        try:
                            fresh_md5 = compute_file_md5(abs_p, cancel_event=cancel_event).lower()
                        except Exception as exc:
                            errors.append(f"Failed hashing local cache file {os.path.basename(abs_p)}: {exc}")
                            fresh_md5 = None
                            break

                    if fresh_md5 and fresh_md5 == remote_md5.lower():
                        verified_drive_id = gd["id"]
                        break

                if verifier.get_fatal_error():
                    errors.append(verifier.get_fatal_error())
                    break

                if not verified_drive_id:
                    skipped_unverified += 1
                    continue

                # TOCTOU re-check before removing local cache file
                if abs_key in protected_keys or is_local_path_pinned(abs_p):
                    continue
                try:
                    pre_st = os.lstat(abs_p)
                except OSError:
                    continue
                if (
                    _is_reparse_or_symlink(abs_p, pre_st)
                    or not stat_mod.S_ISREG(pre_st.st_mode)
                    or pre_st.st_size != local_size
                    or pre_st.st_mtime_ns != local_mtime_ns
                ):
                    continue

                try:
                    try:
                        os.remove(abs_p)
                    except PermissionError:
                        os.chmod(abs_p, stat_mod.S_IWRITE)
                        os.remove(abs_p)
                    remove_stale_local_file_by_path(abs_p)
                    _mark_card_rows_local_removed(abs_p)
                    evicted_count += 1
                    freed_bytes += local_size
                    add_log(
                        "INFO",
                        f"Local cache evicted cloud-verified file {os.path.basename(abs_p)} "
                        f"(Drive ID {verified_drive_id}, freed {local_size / (1024 * 1024):.1f} MB).",
                    )
                    if progress_callback:
                        progress_callback({
                            "type": "cache_eviction_progress",
                            "current_file": os.path.basename(abs_p),
                            "evicted_count": evicted_count,
                            "freed_bytes": freed_bytes,
                            "target_bytes": bytes_needed,
                        })
                except OSError as exc:
                    errors.append(f"Failed deleting local cache file {os.path.basename(abs_p)}: {exc}")

        return {
            "evicted_count": evicted_count,
            "freed_bytes": freed_bytes,
            "verified_checked": verified_checked,
            "skipped_unverified": skipped_unverified,
            "errors": errors,
        }


# ----------------- Verified Per-File Source Removal ----------------- #
def _verify_and_delete_single_source_file(
    card_path: str,
    rel_path: str,
    row_id: Optional[int],
    expected_size: int,
    expected_md5: str,
    local_path: Optional[str] = None,
    require_cloud: bool = False,
    drive_id: Optional[str] = None,
    verifier: Optional[GDriveLiveVerifier] = None,
    clean_previews: bool = True,
    allow_backup_overlap: bool = False,
    remove_cache_row: bool = True,
) -> Tuple[bool, int, int, int, Optional[str]]:
    """
    Deletes a single file from the external source ONLY after live cryptographic verification.
    Returns `(deleted_ok, media_freed_bytes, previews_deleted, previews_freed_bytes, error_msg)`.
    """
    cp = validate_staging_path(card_path) if allow_backup_overlap else validate_card_path_against_backups(card_path)
    if not cp or not os.path.isdir(cp):
        return False, 0, 0, 0, "Source path is not mounted."

    real_card = resolve_real_path(cp)
    rel_norm = normalize_rel_path(rel_path)
    card_file = os.path.normpath(os.path.join(cp.rstrip("\\/") + os.sep, rel_norm.replace("/", os.sep)))
    if (
        not is_path_within(card_file, cp)
        or _is_reparse_or_symlink(card_file)
        or not is_path_within(resolve_real_path(card_file), real_card)
    ):
        return False, 0, 0, 0, f"Blocked unsafe path outside source root: {rel_norm}"

    try:
        st = os.lstat(card_file)
    except OSError as exc:
        return False, 0, 0, 0, f"Source file missing: {exc}"

    if _is_reparse_or_symlink(card_file, st) or not stat_mod.S_ISREG(st.st_mode) or st.st_size <= 0:
        return False, 0, 0, 0, f"Refusing non-regular or zero-byte source file: {rel_norm}"
    if st.st_size != expected_size:
        return False, 0, 0, 0, f"Size changed on source before deletion: {rel_norm}"

    # Verify backup copy before removing source
    if local_path:
        if not os.path.isfile(local_path) or is_path_within(local_path, cp):
            return False, 0, 0, 0, f"Local backup missing or inside source for {rel_norm}"
        try:
            if os.path.getsize(local_path) != expected_size:
                return False, 0, 0, 0, f"Local backup size mismatch for {rel_norm}"
            loc_md5 = compute_file_md5(local_path).lower()
            if loc_md5 != expected_md5.strip().lower():
                return False, 0, 0, 0, f"Local backup MD5 mismatch for {rel_norm}"
        except OSError as exc:
            return False, 0, 0, 0, f"Could not verify local backup for {rel_norm}: {exc}"

    if require_cloud:
        if not drive_id or verifier is None:
            return False, 0, 0, 0, f"Missing Drive verification for {rel_norm}"
        ok, err = verifier.verify_file(drive_id, expected_size, expected_md5)
        if not ok:
            return False, 0, 0, 0, f"Drive live verification failed for {rel_norm}: {err}"

    # Confirm source file MD5 & TOCTOU metadata match before unlink
    try:
        src_md5 = compute_file_md5(card_file).lower()
    except OSError as exc:
        return False, 0, 0, 0, f"Could not hash source file {rel_norm}: {exc}"
    if src_md5 != expected_md5.strip().lower():
        return False, 0, 0, 0, f"Source MD5 mismatch before deletion for {rel_norm}"

    try:
        pre_st = os.lstat(card_file)
    except OSError as exc:
        return False, 0, 0, 0, f"Source disappeared before deletion: {exc}"
    if (
        pre_st.st_size != st.st_size
        or pre_st.st_mtime_ns != st.st_mtime_ns
        or (getattr(st, "st_ino", 0) and getattr(pre_st, "st_ino", 0) != getattr(st, "st_ino", 0))
    ):
        return False, 0, 0, 0, f"Source modified during verification; refusing to delete {rel_norm}"

    try:
        try:
            os.remove(card_file)
        except PermissionError:
            os.chmod(card_file, stat_mod.S_IWRITE)
            os.remove(card_file)
    except OSError as exc:
        return False, 0, 0, 0, f"Failed deleting source file {rel_norm}: {exc}"

    if remove_cache_row:
        delete_card_files(
            cp,
            rel_paths=[rel_norm],
            row_ids=[int(row_id)] if row_id is not None else None,
        )

    # Prune empty camera subdir under DCIM
    dcim_dir = os.path.join(cp, "DCIM")
    parent_dir = os.path.dirname(card_file)
    if (
        os.path.isdir(dcim_dir)
        and is_path_within(parent_dir, dcim_dir)
        and normalize_abs_key(parent_dir) != normalize_abs_key(dcim_dir)
    ):
        try:
            if os.path.isdir(parent_dir) and not os.listdir(parent_dir):
                os.rmdir(parent_dir)
        except OSError:
            pass

    prev_del = 0
    prev_freed = 0
    if clean_previews:
        companions = find_companion_lowres_previews(cp, [rel_norm])
        if companions:
            prev_res = delete_lowres_previews(cp, companions, allow_backup_overlap=allow_backup_overlap)
            prev_del = int(prev_res.get("deleted_count", 0))
            prev_freed = int(prev_res.get("freed_bytes", 0))

    return True, st.st_size, prev_del, prev_freed, None


# ----------------- Smart Upload Pipeline ----------------- #
def run_smart_sync(
    card_path: str,
    target_local_dir: Optional[str] = None,
    files: Optional[List[str]] = None,
    delete_source_mode: str = "cloud_verified",
    local_cache_mode: bool = False,
    local_cache_min_free_gb: float = 15.0,
    clean_lowres_previews: bool = True,
    allow_backup_overlap: bool = False,
    job_id: Optional[str] = None,
    source_label: Optional[str] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    graceful_stop_event: Optional[threading.Event] = None,
    upload_fn: Callable[..., Dict[str, Any]] = upload_files_to_gdrive,
    verifier_factory: Callable[[], Any] = GDriveLiveVerifier,
) -> Dict[str, Any]:
    """
    One-click Smart Upload pipeline for a single source:
    1. Scans source if not yet cached.
    2. Copies missing files locally (evicting live cloud-verified cache files when `local_cache_mode=True`
       and disk space is below threshold).
    3. Concurrently/immediately pipelines copied files to Google Drive (reading from verified local copies
       so the external card is never locked during slow cloud uploads).
    4. Optionally deletes source files + DJI low-res previews per file either `after_local_copy` (immediately
       after verified local copy) or `cloud_verified` (only after verified in Google Drive).
    """
    auth = get_auth_status()
    if not auth.get("authenticated"):
        raise RuntimeError("Google Drive is not authenticated. Please authorize in Settings.")

    cp = validate_staging_path(card_path) if allow_backup_overlap else validate_card_path_against_backups(card_path)
    if not cp or not os.path.isdir(cp):
        raise ValueError(f"Source path does not exist or is not mounted: {card_path}")

    if not target_local_dir:
        target_local_dir = get_local_save_path()
        if not target_local_dir:
            paths = get_local_backup_paths()
            if not paths:
                raise ValueError("No local backup directory configured in Settings.")
            target_local_dir = paths[0]
    target_local_dir = clean_path(target_local_dir)
    if not target_local_dir or paths_overlap(target_local_dir, cp):
        raise ValueError("Target local backup directory is invalid or overlaps the source path.")
    os.makedirs(target_local_dir, exist_ok=True)

    if delete_source_mode not in ("cloud_verified", "after_local_copy", "never"):
        delete_source_mode = "cloud_verified"

    def _emit(payload: Dict[str, Any]) -> None:
        if not progress_callback:
            return
        msg = dict(payload)
        if job_id:
            msg.setdefault("job_id", job_id)
        msg.setdefault("source_path", cp)
        if source_label:
            msg.setdefault("source_label", source_label)
        progress_callback(msg)

    def _should_stop() -> bool:
        return bool((cancel_event and cancel_event.is_set()) or (graceful_stop_event and graceful_stop_event.is_set()))

    # 1. Ensure card scan results exist
    card_rows = get_card_files_list(card_path=cp)
    if not card_rows:
        _emit({
            "type": "smart_sync_progress",
            "phase": "scanning",
            "current_file": "Scanning source media...",
            "file_index": 0,
            "total_files": 0,
            "percent": 2,
            "speed_mb_s": 0.0,
            "eta_seconds": 0,
        })
        scan_card_and_match(
            card_path=cp,
            local_backup_paths=get_local_backup_paths(),
            matching_mode=get_matching_strictness(),
            allow_backup_overlap=allow_backup_overlap,
        )
        card_rows = get_card_files_list(card_path=cp)

    if files is not None:
        req_rels = {normalize_rel_path(p).lower() for p in files if normalize_rel_path(p)}
        req_ids = {str(p).strip() for p in files if str(p).strip().isdigit()}
        selected_rows = [
            r for r in card_rows
            if normalize_rel_path(r.get("rel_path", "")).lower() in req_rels or str(r.get("id", "")) in req_ids
        ]
    else:
        selected_rows = list(card_rows)

    work_rows = [
        r for r in selected_rows
        if r.get("local_status") != "MATCHED" or r.get("gdrive_status") != "MATCHED"
    ]
    total_files = len(work_rows)
    total_bytes = sum(int(r.get("file_size") or 0) for r in work_rows)

    if total_files == 0:
        previews_deleted = 0
        previews_freed = 0
        if clean_lowres_previews:
            pscan = scan_lowres_previews(cp, allow_backup_overlap=allow_backup_overlap)
            targets = list(pscan.get("orphaned_paths", []))
            if delete_source_mode != "never":
                targets.extend(pscan.get("backed_up_pair_paths", []))
            if targets:
                pres = delete_lowres_previews(cp, targets, allow_backup_overlap=allow_backup_overlap)
                previews_deleted = int(pres.get("deleted_count", 0))
                previews_freed = int(pres.get("freed_bytes", 0))
        return {
            "copied_count": 0,
            "uploaded_count": 0,
            "source_deleted_count": 0,
            "source_freed_bytes": 0,
            "previews_deleted_count": previews_deleted,
            "previews_freed_bytes": previews_freed,
            "cache_evicted_count": 0,
            "cache_evicted_bytes": 0,
            "total_files": 0,
            "total_bytes": 0,
            "errors": [],
            "cancelled": False,
        }

    # Shared state across local-copy producer and cloud-upload consumer
    state_lock = threading.Lock()
    copied_count = 0
    copied_bytes = 0
    uploaded_count = 0
    uploaded_bytes = 0
    source_deleted_count = 0
    source_freed_bytes = 0
    previews_deleted_count = 0
    previews_freed_bytes = 0
    cache_evicted_count = 0
    cache_evicted_bytes = 0
    errors: List[str] = []
    pinned_paths: set[str] = set()
    route_sub = resolve_camera_route_name(cp, source_label) if is_per_camera_routing_enabled() else ""
    receipt_label = source_label or resolve_camera_route_name(cp)
    receipt_rows_by_rel: Dict[str, Dict[str, Any]] = {}

    upload_cond = threading.Condition()
    pending_upload_rel_queue: deque[str] = deque()
    copy_finished = False

    start_time = time.time()
    speed_records: deque[Tuple[float, int]] = deque([(start_time, 0)])
    last_emit = 0.0
    active_phase = "transferring"
    active_file_name = "Preparing Smart Upload..."
    in_flight_upload_bytes = 0

    def _emit_progress(force: bool = False) -> None:
        nonlocal last_emit
        now = time.time()
        with state_lock:
            if not force and (now - last_emit) < 0.25:
                return
            last_emit = now
            done_bytes = copied_bytes + uploaded_bytes + in_flight_upload_bytes
            denom_bytes = max(1, total_bytes * 2)
            while speed_records and (now - speed_records[0][0]) > 4.0:
                speed_records.popleft()
            speed_records.append((now, done_bytes))
            if len(speed_records) >= 2:
                dt = max(0.1, now - speed_records[0][0])
                db = max(0, speed_records[-1][1] - speed_records[0][1])
                speed_mb_s = round((db / (1024 * 1024)) / dt, 1)
            else:
                speed_mb_s = 0.0
            rem = max(0, denom_bytes - done_bytes)
            eta = round(rem / (speed_mb_s * 1024 * 1024)) if speed_mb_s > 0.05 else 0
            pct = round((done_bytes / denom_bytes) * 100, 1)
            if not _should_stop() and pct >= 99.5 and (uploaded_count < total_files or copied_count < total_files):
                pct = 99.4
            payload = {
                "type": "smart_sync_progress",
                "phase": active_phase,
                "current_file": active_file_name,
                "file_index": uploaded_count,
                "copied_count": copied_count,
                "uploaded_count": uploaded_count,
                "total_files": total_files,
                "copied_bytes": copied_bytes,
                "uploaded_bytes": uploaded_bytes + in_flight_upload_bytes,
                "total_bytes": total_bytes,
                "source_freed_bytes": source_freed_bytes,
                "source_deleted_count": source_deleted_count,
                "previews_freed_bytes": previews_freed_bytes,
                "cache_evicted_bytes": cache_evicted_bytes,
                "speed_mb_s": speed_mb_s,
                "eta_seconds": eta,
                "percent": min(100.0, max(0.0, pct)),
                "destination": f"{target_local_dir} + Google Drive",
            }
        _emit(payload)

    def _enqueue_for_upload(rel_path: str) -> None:
        with upload_cond:
            pending_upload_rel_queue.append(rel_path)
            upload_cond.notify_all()

    def _upload_consumer_loop() -> None:
        nonlocal uploaded_count, uploaded_bytes, in_flight_upload_bytes
        nonlocal source_deleted_count, source_freed_bytes, previews_deleted_count, previews_freed_bytes
        nonlocal active_file_name

        # Map rel_path -> row metadata for post-upload verified card deletion
        row_by_rel = {normalize_rel_path(r.get("rel_path", "")).lower(): r for r in work_rows}

        while True:
            batch_rels: List[str] = []
            with upload_cond:
                while not pending_upload_rel_queue and not copy_finished and not (cancel_event and cancel_event.is_set()):
                    upload_cond.wait(timeout=0.5)
                while pending_upload_rel_queue:
                    batch_rels.append(pending_upload_rel_queue.popleft())
                done_now = copy_finished and not pending_upload_rel_queue

            if cancel_event and cancel_event.is_set():
                break
            if not batch_rels:
                if done_now:
                    break
                continue

            # Snapshot updated card rows (with freshly copied local_path + md5)
            fresh_rows = {
                normalize_rel_path(r.get("rel_path", "")).lower(): r
                for r in get_card_files_list(card_path=cp)
            }
            batch_completed_rels: List[str] = []

            def _upload_cb(msg: Dict[str, Any]) -> None:
                nonlocal in_flight_upload_bytes, active_file_name
                mtype = msg.get("type")
                if mtype == "file_status_updated":
                    _emit(msg)
                    fobj = msg.get("file") or {}
                    if fobj.get("gdrive_status") == "MATCHED" and fobj.get("rel_path"):
                        batch_completed_rels.append(fobj["rel_path"])
                elif mtype == "gdrive_upload_progress":
                    with state_lock:
                        in_flight_upload_bytes = int(msg.get("uploaded_bytes") or 0)
                        if msg.get("current_file"):
                            active_file_name = f"Cloud: {msg['current_file']}"
                    _emit_progress(force=False)

            res = upload_fn(
                files_to_upload=batch_rels,
                card_path=cp,
                progress_callback=_upload_cb,
                cancel_event=cancel_event,
                graceful_stop_event=graceful_stop_event,
                camera_subfolder=route_sub,
            )

            with state_lock:
                in_flight_upload_bytes = 0
                uploaded_count += int(res.get("uploaded_count", 0))
                uploaded_bytes += int(res.get("uploaded_bytes", 0))
                errors.extend(res.get("errors", []))

            # Refresh rows to get newly recorded Drive IDs & MD5s, then unpin & optionally delete source
            post_rows = {
                normalize_rel_path(r.get("rel_path", "")).lower(): r
                for r in get_card_files_list(card_path=cp)
            }
            with state_lock:
                for rel in batch_rels:
                    rk = normalize_rel_path(rel).lower()
                    row = post_rows.get(rk) or fresh_rows.get(rk) or row_by_rel.get(rk)
                    if row and row.get("gdrive_status") == "MATCHED":
                        rec = receipt_rows_by_rel.setdefault(rk, {
                            "filename": row.get("filename") or os.path.basename(rel),
                            "rel_path": rel,
                            "file_size": row.get("file_size") or 0,
                            "local_path": row.get("local_path") or "",
                            "local_md5": row.get("local_md5") or row.get("md5") or "",
                        })
                        rec["gdrive_id"] = row.get("gdrive_id") or ""
                        rec["gdrive_md5"] = row.get("gdrive_md5") or ""
                        rec["status"] = "dual_backed_up" if rec.get("local_path") else "cloud_backed_up"

            if delete_source_mode == "cloud_verified" and not (cancel_event and cancel_event.is_set()):
                with verifier_factory() as verifier:
                    for rel in batch_rels:
                        rk = normalize_rel_path(rel).lower()
                        row = post_rows.get(rk) or fresh_rows.get(rk) or row_by_rel.get(rk)
                        if not row or row.get("gdrive_status") != "MATCHED" or not row.get("gdrive_id"):
                            continue
                        exp_md5 = row.get("md5") or row.get("gdrive_md5") or ""
                        exp_size = int(row.get("file_size") or 0)
                        if not exp_md5 or exp_size <= 0:
                            continue
                        del_ok, m_freed, p_del, p_freed, del_err = _verify_and_delete_single_source_file(
                            card_path=cp,
                            rel_path=rel,
                            row_id=row.get("id"),
                            expected_size=exp_size,
                            expected_md5=exp_md5,
                            local_path=row.get("local_path"),
                            require_cloud=True,
                            drive_id=row.get("gdrive_id"),
                            verifier=verifier,
                            clean_previews=clean_lowres_previews,
                            allow_backup_overlap=allow_backup_overlap,
                        )
                        if del_ok:
                            with state_lock:
                                source_deleted_count += 1
                                source_freed_bytes += m_freed
                                previews_deleted_count += p_del
                                previews_freed_bytes += p_freed
                                if rk in receipt_rows_by_rel:
                                    receipt_rows_by_rel[rk]["status"] = "dual_backed_up_and_source_freed"
                        elif del_err:
                            with state_lock:
                                errors.append(del_err)

            # Unpin local paths for files that finished cloud upload (and remove deferred card rows in after_local_copy mode)
            for rel in batch_rels:
                rk = normalize_rel_path(rel).lower()
                row = post_rows.get(rk) or fresh_rows.get(rk)
                if delete_source_mode == "after_local_copy" and row:
                    delete_card_files(
                        cp,
                        rel_paths=[rel],
                        row_ids=[int(row["id"])] if row.get("id") is not None else None,
                    )
                loc_p = row.get("local_path") if row else None
                if loc_p:
                    key = normalize_abs_key(loc_p).lower()
                    unpin_local_path(loc_p)
                    with state_lock:
                        pinned_paths.discard(key)

            _emit_progress(force=True)

    consumer_thread = threading.Thread(target=_upload_consumer_loop, daemon=True)
    consumer_thread.start()

    try:
        min_free_bytes = max(2 * 1024 * 1024 * 1024, int(float(local_cache_min_free_gb or 15.0) * (1024 ** 3)))

        for idx, item in enumerate(work_rows):
            if _should_stop():
                break

            rel_path = normalize_rel_path(item.get("rel_path", ""))
            fname = item.get("filename") or os.path.basename(rel_path)
            src_size = int(item.get("file_size") or 0)
            needs_local = item.get("local_status") != "MATCHED"
            needs_cloud = item.get("gdrive_status") != "MATCHED"

            if not needs_local:
                # Already backed up locally — pin & enqueue straight to cloud upload
                if item.get("local_path"):
                    pin_local_path(item["local_path"])
                    with state_lock:
                        pinned_paths.add(normalize_abs_key(item["local_path"]).lower())
                with state_lock:
                    copied_count += 1
                    copied_bytes += src_size
                    active_file_name = f"Queued for Cloud: {fname}"
                if needs_cloud:
                    _enqueue_for_upload(rel_path)
                _emit_progress(force=True)
                continue

            # Local cache space check + live cloud-verified eviction if needed
            if local_cache_mode and src_size > 0:
                needed_free = src_size + min_free_bytes
                cur_free = _safe_free_bytes(target_local_dir)
                if cur_free is not None and cur_free < needed_free:
                    with state_lock:
                        active_phase = "evicting_cache"
                        active_file_name = f"Freeing local cache for {fname}..."
                    _emit_progress(force=True)

                    ev_res = evict_cloud_verified_local_cache(
                        target_local_dir=target_local_dir,
                        bytes_needed=(needed_free - cur_free),
                        protected_paths=set(pinned_paths),
                        cancel_event=cancel_event,
                    )
                    with state_lock:
                        cache_evicted_count += int(ev_res.get("evicted_count", 0))
                        cache_evicted_bytes += int(ev_res.get("freed_bytes", 0))
                        errors.extend(ev_res.get("errors", []))

                    # If still not enough room for this file, wait for in-flight cloud uploads to finish so they can be evicted
                    while not _should_stop():
                        cur_free = _safe_free_bytes(target_local_dir)
                        if cur_free is None or cur_free >= src_size + (512 * 1024 * 1024):
                            break
                        with state_lock:
                            has_pinned = bool(pinned_paths)
                            active_file_name = f"Cache full — waiting on cloud upload to free space for {fname}..."
                        if not has_pinned:
                            break
                        _emit_progress(force=True)
                        time.sleep(2.0)
                        ev_res2 = evict_cloud_verified_local_cache(
                            target_local_dir=target_local_dir,
                            bytes_needed=(needed_free - cur_free),
                            protected_paths=set(pinned_paths),
                            cancel_event=cancel_event,
                        )
                        with state_lock:
                            cache_evicted_count += int(ev_res2.get("evicted_count", 0))
                            cache_evicted_bytes += int(ev_res2.get("freed_bytes", 0))
                            errors.extend(ev_res2.get("errors", []))
                        if ev_res2.get("evicted_count", 0) == 0 and not pinned_paths:
                            break

            with state_lock:
                active_phase = "copying"
                active_file_name = f"Local: {fname}"

            def _single_copy_cb(msg: Dict[str, Any]) -> None:
                nonlocal active_file_name
                if msg.get("type") == "file_status_updated":
                    _emit(msg)
                elif msg.get("type") == "copy_progress":
                    with state_lock:
                        if msg.get("current_file"):
                            active_file_name = f"Local: {msg['current_file']}"
                    _emit_progress(force=False)

            copy_res = copy_files_to_local(
                card_path=cp,
                target_local_dir=target_local_dir,
                files_to_copy=[rel_path],
                progress_callback=_single_copy_cb,
                cancel_event=cancel_event,
                graceful_stop_event=graceful_stop_event,
                allow_backup_overlap=allow_backup_overlap,
                camera_subfolder=route_sub,
            )

            with state_lock:
                copied_count += int(copy_res.get("copied_count", 0))
                copied_bytes += int(copy_res.get("copied_bytes", 0))
                errors.extend(copy_res.get("errors", []))

            if copy_res.get("disk_full"):
                break
            if _should_stop():
                break

            # Look up the newly verified local_path & md5
            refreshed = [
                r for r in get_card_files_list(card_path=cp)
                if normalize_rel_path(r.get("rel_path", "")).lower() == rel_path.lower()
            ]
            row_after = refreshed[0] if refreshed else None
            if row_after and row_after.get("local_status") == "MATCHED" and row_after.get("local_path"):
                loc_p = row_after["local_path"]
                pin_local_path(loc_p)
                with state_lock:
                    pinned_paths.add(normalize_abs_key(loc_p).lower())
                    rk_cur = rel_path.lower()
                    receipt_rows_by_rel.setdefault(rk_cur, {
                        "filename": fname,
                        "rel_path": rel_path,
                        "file_size": row_after.get("file_size") or src_size,
                        "local_path": loc_p,
                        "local_md5": row_after.get("local_md5") or row_after.get("md5") or "",
                        "gdrive_id": row_after.get("gdrive_id") or "",
                        "gdrive_md5": row_after.get("gdrive_md5") or "",
                        "status": "local_copied",
                        "notes": f"routed:{route_sub}" if route_sub else "",
                    })

                # Delete source file FIRST if after_local_copy is selected so card space is freed
                # immediately before the slow cloud upload runs from the pinned local copy.
                if delete_source_mode == "after_local_copy":
                    exp_md5 = row_after.get("local_md5") or row_after.get("md5") or ""
                    if exp_md5 and src_size > 0:
                        del_ok, m_freed, p_del, p_freed, del_err = _verify_and_delete_single_source_file(
                            card_path=cp,
                            rel_path=rel_path,
                            row_id=row_after.get("id"),
                            expected_size=src_size,
                            expected_md5=exp_md5,
                            local_path=loc_p,
                            require_cloud=False,
                            clean_previews=clean_lowres_previews,
                            allow_backup_overlap=allow_backup_overlap,
                            remove_cache_row=not needs_cloud,
                        )
                        if del_ok:
                            with state_lock:
                                source_deleted_count += 1
                                source_freed_bytes += m_freed
                                previews_deleted_count += p_del
                                previews_freed_bytes += p_freed
                                rk_cur = rel_path.lower()
                                if rk_cur in receipt_rows_by_rel:
                                    receipt_rows_by_rel[rk_cur]["notes"] = "source_freed_after_local_copy"
                        elif del_err:
                            with state_lock:
                                errors.append(del_err)

                if needs_cloud:
                    _enqueue_for_upload(rel_path)
                else:
                    unpin_local_path(loc_p)
                    with state_lock:
                        pinned_paths.discard(normalize_abs_key(loc_p).lower())
            _emit_progress(force=True)
    finally:
        with upload_cond:
            copy_finished = True
            upload_cond.notify_all()
        consumer_thread.join()

        # Ensure no stale pins remain if cancelled or errored
        with state_lock:
            leftover = list(pinned_paths)
            pinned_paths.clear()
        for pk in leftover:
            unpin_local_path(pk)

    # Final cleanup of orphaned low-res previews on the card
    if clean_lowres_previews and not (cancel_event and cancel_event.is_set()) and os.path.isdir(cp):
        try:
            pscan = scan_lowres_previews(cp, allow_backup_overlap=allow_backup_overlap)
            orphans = list(pscan.get("orphaned_paths", []))
            if orphans:
                pres = delete_lowres_previews(cp, orphans, allow_backup_overlap=allow_backup_overlap)
                previews_deleted_count += int(pres.get("deleted_count", 0))
                previews_freed_bytes += int(pres.get("freed_bytes", 0))
        except Exception as exc:
            errors.append(f"Preview cleanup warning: {exc}")

    was_cancelled = _should_stop()
    add_log(
        "INFO",
        f"Smart Upload {'stopped' if was_cancelled else 'completed'} for {cp}: "
        f"copied={copied_count}/{total_files}, uploaded={uploaded_count}/{total_files}, "
        f"source_deleted={source_deleted_count}, previews_deleted={previews_deleted_count}, "
        f"cache_evicted={cache_evicted_count}.",
    )

    receipt_meta = None
    if receipt_rows_by_rel:
        try:
            receipt_meta = write_verification_receipt(
                action="smart_upload",
                source_path=cp,
                source_label=receipt_label,
                records=list(receipt_rows_by_rel.values()),
                extra_local_dir=target_local_dir,
            )
        except Exception as rec_exc:
            add_log("WARNING", f"Could not write Smart Upload verification receipt: {rec_exc}")

    return {
        "copied_count": copied_count,
        "uploaded_count": uploaded_count,
        "source_deleted_count": source_deleted_count,
        "source_freed_bytes": source_freed_bytes,
        "previews_deleted_count": previews_deleted_count,
        "previews_freed_bytes": previews_freed_bytes,
        "cache_evicted_count": cache_evicted_count,
        "cache_evicted_bytes": cache_evicted_bytes,
        "total_files": total_files,
        "total_bytes": total_bytes,
        "errors": errors,
        "cancelled": was_cancelled,
        "receipt": receipt_meta,
    }
