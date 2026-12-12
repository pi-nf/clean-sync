#!/usr/bin/env python3
"""Safe, cryptographically verified duplicate finder & quarantine tool for D:\\.

Stages:
  1. scan       (100% read-only) Size -> 3-point partial SHA-256 -> full SHA-256
  2. choose     Interactive Folder Overlap Group & Same-Folder selection wizard
  3. quarantine Dry-run by default; --execute performs live re-verification & NTFS move
  4. restore    Instant undo from quarantine_manifest.jsonl (dry-run by default)
  5. purge      Permanent delete (--confirm-delete <run_id>), verifying keepers exist
"""

from __future__ import annotations

import argparse
import csv
import ctypes
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from typing import Any


PARTIAL_CHUNK_SIZE = 65_536  # 64 KB
FULL_HASH_CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB

DEFAULT_PROTECTED_SUBDIRS = ("Grad Video", "graduationFootage")
QUARANTINE_DIR_NAME = "_DUPLICATES_QUARANTINE"
QUARANTINE_MARKER_FILE = ".dedupe_quarantine_marker"

EXCLUDED_DIR_NAMES = {
    "$recycle.bin",
    "system volume information",
    "_duplicates_quarantine",
    ".tmp.drivedownload",
    ".tmp.driveupload",
    "avf_info",
}
CLOUD_SYNC_DIR_NAMES = {
    ".tmp.drivedownload",
    ".tmp.driveupload",
    ".shortcut-targets-by-id",
    "google drive",
    "my drive",
    "onedrive",
    "dropbox",
    ".dropbox.cache",
    "icloud drive",
    "iclouddrive",
}
CLOUD_SYNC_MARKER_NAMES = {
    ".tmp.drivedownload",
    ".tmp.driveupload",
    ".shortcut-targets-by-id",
    ".849c9593-d756-4e56-8d6e-42412f2a70fd",
    ".dropbox",
    ".dropbox.attr",
    ".dropbox.cache",
    ".onedrive",
    ".gd",
}
CLOUD_DOC_EXTENSIONS = (
    ".gdoc",
    ".gsheet",
    ".gslides",
    ".gdraw",
    ".gtable",
    ".gform",
    ".gsite",
    ".gmap",
    ".gnote",
    ".gshortcut",
)
EXCLUDED_DIR_SUFFIXES = (
    ".lrdata",
    ".lrcat-data",
)
EXCLUDED_FILE_NAMES = {
    "dumpstack.log.tmp",
    "pagefile.sys",
    "hiberfil.sys",
    "swapfile.sys",
    "desktop.ini",
    "thumbs.db",
    ".ds_store",
    QUARANTINE_MARKER_FILE,
}

FILE_ATTRIBUTE_SYSTEM = 0x4
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
CLOUD_PLACEHOLDER_ATTRS = (
    FILE_ATTRIBUTE_OFFLINE
    | FILE_ATTRIBUTE_RECALL_ON_OPEN
    | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)
DISALLOWED_WIN_ATTRS = (
    FILE_ATTRIBUTE_SYSTEM
    | FILE_ATTRIBUTE_REPARSE_POINT
    | CLOUD_PLACEHOLDER_ATTRS
)
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)

COPY_SUFFIX_PATTERNS = (
    re.compile(r"\s+\(\d+\)$", re.IGNORECASE),
    re.compile(r"\s+-\s+copy(?:\s+\(\d+\))?$", re.IGNORECASE),
    re.compile(r"^copy\s+of\s+", re.IGNORECASE),
    re.compile(r"_copy\d*$", re.IGNORECASE),
)

DEFAULT_REPORT_DIR = Path(__file__).resolve().parent / "dedupe_reports"


class SafetyError(RuntimeError):
    """Raised when a hard safety invariant is violated."""


def configure_stdio() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def strip_win_long_prefix(path: str) -> str:
    """Remove Windows extended-length prefix (\\\\?\\ or \\\\?\\UNC\\) for canonical comparison."""
    if os.name != "nt":
        return path
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


def abs_path(path: str) -> str:
    """Absolute normalized path without stripping legitimate filename whitespace."""
    p = strip_win_long_prefix(path)
    if len(p) == 2 and p[1] == ":":
        p += os.sep
    return strip_win_long_prefix(os.path.abspath(p))


def clean_path_input(path: str) -> str:
    """Clean a CLI/user-provided path string."""
    return abs_path(path.strip())


def norm_path(path: str) -> str:
    return os.path.normcase(abs_path(path))


def win_long_path(path: str) -> str:
    """Add Windows extended-length prefix (\\\\?\\) when approaching MAX_PATH."""
    if os.name != "nt":
        return path
    ap = abs_path(path)
    if len(ap) < 240:
        return ap
    if ap.startswith("\\\\"):
        return "\\\\?\\UNC\\" + ap.lstrip("\\")
    return "\\\\?\\" + ap


def resolve_realpath(path: str) -> str:
    """Resolve symlinks/junctions/SUBST/8.3 safely including >240-char Windows paths."""
    ap = abs_path(path)
    target = win_long_path(ap) if os.name == "nt" else ap
    if os.name == "nt" and not target.startswith("\\\\?\\"):
        # Always pass \\?\ on Windows when calling realpath so GetFinalPathNameByHandleW
        # handles junctions/symlinks reliably, then strip prefix back to canonical form.
        target = "\\\\?\\UNC\\" + ap.lstrip("\\") if ap.startswith("\\\\") else "\\\\?\\" + ap
    resolved = os.path.realpath(target, strict=False)
    return abs_path(resolved)


def is_under_dir(path: str, parent: str) -> bool:
    np = norm_path(path)
    nparent = norm_path(parent)
    try:
        return os.path.commonpath([np, nparent]) == nparent
    except ValueError:
        return False


def is_protected_path(path: str, protected_roots: list[str]) -> bool:
    for prot in protected_roots:
        if is_under_dir(path, prot):
            return True
        try:
            real_p = resolve_realpath(path)
            real_prot = resolve_realpath(prot)
            if is_under_dir(real_p, real_prot):
                return True
        except OSError:
            if os.path.lexists(win_long_path(path)):
                return True
    return False


def get_win_file_attributes(path: str) -> int:
    if os.name != "nt":
        return 0
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetFileAttributesW.restype = ctypes.c_uint32
        attrs = int(kernel32.GetFileAttributesW(win_long_path(path)))
        return attrs
    except Exception:
        return INVALID_FILE_ATTRIBUTES


def has_disallowed_win_attrs(path: str, allow_system: bool = False) -> bool:
    attrs = get_win_file_attributes(path)
    if attrs == INVALID_FILE_ATTRIBUTES:
        return True
    mask = (
        (FILE_ATTRIBUTE_REPARSE_POINT | CLOUD_PLACEHOLDER_ATTRS)
        if allow_system
        else DISALLOWED_WIN_ATTRS
    )
    return bool(attrs & mask)


def has_reparse_or_system_ancestor(path: str, stop_at: str | None = None) -> bool:
    """Fail closed if path or any ancestor (up to stop_at or drive root) is a symlink/reparse/system/cloud placeholder."""
    ap = abs_path(path)
    stop_norm = norm_path(stop_at) if stop_at else None
    cur = Path(ap)
    while True:
        cur_str = str(cur)
        is_drive_root = cur.parent == cur
        cur_os = win_long_path(cur_str)
        if os.path.islink(cur_os):
            return True
        if has_disallowed_win_attrs(cur_str, allow_system=is_drive_root):
            return True
        if stop_norm and norm_path(cur_str) == stop_norm:
            break
        if is_drive_root:
            break
        cur = cur.parent
    return False


def dir_has_cloud_sync_marker(dir_path: str) -> bool:
    """Return True if dir_path directly contains known cloud-sync markers or Google Drive doc stubs."""
    d_os = win_long_path(abs_path(dir_path))
    try:
        with os.scandir(d_os) as it:
            for entry in it:
                low = entry.name.lower()
                if low in CLOUD_SYNC_MARKER_NAMES or low.endswith(CLOUD_DOC_EXTENSIONS):
                    return True
    except OSError:
        return False
    return False


def is_cloud_sync_path(path: str, marker_cache: dict[str, bool] | None = None) -> bool:
    """Detect cloud-synced folders, markers, and cloud doc stubs anywhere along path or its realpath."""
    candidates = [abs_path(path)]
    try:
        rp = resolve_realpath(path)
        if norm_path(rp) != norm_path(candidates[0]):
            candidates.append(rp)
    except OSError:
        return True

    for cand in candidates:
        low_cand = cand.lower()
        if low_cand.endswith(CLOUD_DOC_EXTENSIONS):
            return True
        p_obj = Path(cand)
        if any(part.lower() in CLOUD_SYNC_DIR_NAMES for part in p_obj.parts):
            return True
        cur = p_obj if os.path.isdir(win_long_path(cand)) else p_obj.parent
        while True:
            cur_str = str(cur)
            cur_os = win_long_path(cur_str)
            if os.path.isdir(cur_os):
                cur_norm = norm_path(cur_str)
                if marker_cache is not None and cur_norm in marker_cache:
                    has_marker = marker_cache[cur_norm]
                else:
                    has_marker = dir_has_cloud_sync_marker(cur_str)
                    if marker_cache is not None:
                        marker_cache[cur_norm] = has_marker
                if has_marker:
                    return True
            if cur.parent == cur:
                break
            cur = cur.parent
    return False


def atomic_write_json(target_path: Path, data: Any, indent: int | None = 2) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f"{target_path.name}.{os.getpid()}.tmp")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=indent)
    os.replace(tmp_path, target_path)


def format_bytes(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{int(value)} B" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{num_bytes} B"


def resolve_protected_roots(
    root: str,
    protect_args: list[str] | None,
    no_default_protect: bool = False,
) -> list[str]:
    clean_root = clean_path_input(root)
    raw_list: list[str] = []
    if not no_default_protect:
        raw_list.extend(abs_path(os.path.join(clean_root, sub)) for sub in DEFAULT_PROTECTED_SUBDIRS)

    if protect_args:
        for p in protect_args:
            stripped = p.strip()
            if not stripped:
                continue
            is_drive_or_abs = os.path.isabs(stripped) or (len(stripped) >= 2 and stripped[1] == ":")
            if is_drive_or_abs:
                raw_list.append(abs_path(stripped))
            else:
                raw_list.append(abs_path(os.path.join(clean_root, stripped)))

    seen: set[str] = set()
    result: list[str] = []
    for item in raw_list:
        key = norm_path(item)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def compute_partial_sha256(path: str, size: int) -> str:
    hasher = hashlib.sha256()
    hasher.update(size.to_bytes(8, "little"))
    with open(win_long_path(path), "rb") as fh:
        if size <= PARTIAL_CHUNK_SIZE * 3:
            total_read = 0
            while True:
                chunk = fh.read(FULL_HASH_CHUNK_SIZE)
                if not chunk:
                    break
                total_read += len(chunk)
                hasher.update(chunk)
            if total_read != size:
                raise OSError(f"File size changed during partial hash ({total_read} != {size})")
        else:
            fh.seek(0)
            head = fh.read(PARTIAL_CHUNK_SIZE)
            if len(head) != PARTIAL_CHUNK_SIZE:
                raise OSError("Short read on head chunk during partial hash")
            hasher.update(head)

            mid_offset = (size // 2) - (PARTIAL_CHUNK_SIZE // 2)
            fh.seek(mid_offset)
            mid = fh.read(PARTIAL_CHUNK_SIZE)
            if len(mid) != PARTIAL_CHUNK_SIZE:
                raise OSError("Short read on middle chunk during partial hash")
            hasher.update(mid)

            fh.seek(size - PARTIAL_CHUNK_SIZE)
            tail = fh.read(PARTIAL_CHUNK_SIZE)
            if len(tail) != PARTIAL_CHUNK_SIZE:
                raise OSError("Short read on tail chunk during partial hash")
            hasher.update(tail)
    return hasher.hexdigest()


def compute_full_sha256(path: str, expected_size: int | None = None) -> str:
    hasher = hashlib.sha256()
    total_read = 0
    with open(win_long_path(path), "rb") as fh:
        while True:
            chunk = fh.read(FULL_HASH_CHUNK_SIZE)
            if not chunk:
                break
            total_read += len(chunk)
            hasher.update(chunk)
    if expected_size is not None and total_read != expected_size:
        raise OSError(f"File size changed during full hash ({total_read} != {expected_size})")
    return hasher.hexdigest()


def files_byte_equal(path_a: str, path_b: str) -> bool:
    with open(win_long_path(path_a), "rb") as fa, open(win_long_path(path_b), "rb") as fb:
        while True:
            ca = fa.read(FULL_HASH_CHUNK_SIZE)
            cb = fb.read(FULL_HASH_CHUNK_SIZE)
            if ca != cb:
                return False
            if not ca:
                return True


def has_copy_suffix(path: str) -> bool:
    stem = Path(path).stem
    return any(pat.search(stem) for pat in COPY_SUFFIX_PATTERNS)


def dir_priority_key(dir_path: str, root: str, protected_roots: list[str]) -> tuple[int, int, str]:
    ndir = norm_path(dir_path)
    nroot = norm_path(root)

    if is_protected_path(dir_path, protected_roots):
        tier = 0
    elif ndir == nroot:
        tier = 7
    else:
        try:
            rel = os.path.relpath(ndir, nroot)
        except ValueError:
            rel = ndir
        top = rel.split(os.sep)[0].lower()
        tier_map = {
            "dcim": 1,
            "micsd": 2,
            "server_salvaged_files": 4,
            "sd_card_recovery_2026-12-03": 5,
            "dump": 6,
        }
        tier = tier_map.get(top, 3)

    try:
        rel_depth = 0 if ndir == nroot else len(Path(os.path.relpath(ndir, nroot)).parts)
    except ValueError:
        rel_depth = len(Path(ndir).parts)

    return (tier, rel_depth, ndir)


def file_priority_key(
    file_rec: dict[str, Any],
    root: str,
    protected_roots: list[str],
    tie_mode: str = "cleanest",
) -> tuple[Any, ...]:
    path = file_rec["path"]
    parent_dir = file_rec["parent_dir"]
    tier, rel_depth, _ = dir_priority_key(parent_dir, root, protected_roots)
    if tier != 0 and is_protected_path(path, protected_roots):
        tier = 0
    npath = norm_path(path)
    mtime_ns = int(file_rec["mtime_ns"])

    if tie_mode == "oldest":
        return (tier, mtime_ns, 1 if has_copy_suffix(path) else 0, rel_depth, len(npath), npath)
    if tie_mode == "newest":
        return (tier, -mtime_ns, 1 if has_copy_suffix(path) else 0, rel_depth, len(npath), npath)

    copy_penalty = 1 if has_copy_suffix(path) else 0
    return (tier, copy_penalty, rel_depth, len(npath), mtime_ns, npath)


def _entry_metadata(entry: os.DirEntry[str], entry_path: str) -> tuple[bool, bool, bool, os.stat_result | None]:
    """Return (is_symlink, is_dir, is_file, stat_result) handling Windows >=240-char DirEntry paths."""
    if os.name == "nt" and len(entry_path) >= 240:
        lst = os.lstat(win_long_path(entry_path))
        mode = lst.st_mode
        return (stat.S_ISLNK(mode), stat.S_ISDIR(mode), stat.S_ISREG(mode), lst)
    if entry.is_symlink():
        return (True, False, False, None)
    if entry.is_dir(follow_symlinks=False):
        return (False, True, False, None)
    if entry.is_file(follow_symlinks=False):
        return (False, False, True, entry.stat(follow_symlinks=False))
    return (False, False, False, None)


def walk_files(root: str) -> tuple[list[dict[str, Any]], dict[str, int], list[dict[str, str]]]:
    clean_root = clean_path_input(root)
    if has_reparse_or_system_ancestor(clean_root):
        raise SafetyError(f"Refusing to scan symlink, reparse point, system, or cloud-placeholder root: {clean_root}")
    if any(
        part.lower() in EXCLUDED_DIR_NAMES or part.lower().endswith(EXCLUDED_DIR_SUFFIXES)
        for part in Path(clean_root).parts
    ):
        raise SafetyError(f"Refusing to scan excluded directory: {clean_root}")
    if is_cloud_sync_path(clean_root):
        raise SafetyError(f"Refusing to scan cloud-synced directory: {clean_root}")

    stats = {
        "dirs_visited": 0,
        "files_seen": 0,
        "skipped_excluded_dirs": 0,
        "skipped_excluded_files": 0,
        "skipped_symlinks_or_reparse": 0,
        "skipped_system_attrs": 0,
        "skipped_system_dirs": 0,
        "skipped_cloud_sync_dirs": 0,
        "skipped_cloud_placeholders": 0,
        "skipped_zero_byte": 0,
        "skipped_hardlinks": 0,
        "walk_errors": 0,
    }
    errors: list[dict[str, str]] = []
    files: list[dict[str, Any]] = []

    stack = [clean_root]
    while stack:
        current_dir = stack.pop()
        stats["dirs_visited"] += 1
        try:
            with os.scandir(win_long_path(current_dir)) as it:
                entries = list(it)
        except OSError as exc:
            stats["walk_errors"] += 1
            errors.append({"stage": "walk", "path": current_dir, "error": str(exc)})
            continue

        entry_names_lower = {e.name.lower() for e in entries}
        if QUARANTINE_MARKER_FILE in entry_names_lower:
            if norm_path(current_dir) == norm_path(clean_root):
                raise SafetyError(f"Refusing to scan quarantine directory: {current_dir}")
            stats["skipped_excluded_dirs"] += 1
            continue
        if any(
            name in CLOUD_SYNC_MARKER_NAMES or name.endswith(CLOUD_DOC_EXTENSIONS)
            for name in entry_names_lower
        ):
            if norm_path(current_dir) == norm_path(clean_root):
                raise SafetyError(f"Refusing to scan cloud-synced directory: {current_dir}")
            stats["skipped_cloud_sync_dirs"] += 1
            errors.append(
                {
                    "stage": "skipped_cloud_sync_dir",
                    "path": current_dir,
                    "error": "Skipped directory containing cloud-sync markers or docs",
                }
            )
            continue

        entries.sort(key=lambda e: e.name.lower())
        subdirs: list[str] = []

        for entry in entries:
            entry_path = os.path.join(current_dir, entry.name)
            lower_name = entry.name.lower()

            attrs = get_win_file_attributes(entry_path)
            if attrs == INVALID_FILE_ATTRIBUTES:
                stats["walk_errors"] += 1
                errors.append({"stage": "win_attrs", "path": entry_path, "error": "GetFileAttributesW failed"})
                continue
            if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                stats["skipped_symlinks_or_reparse"] += 1
                continue
            if attrs & CLOUD_PLACEHOLDER_ATTRS:
                stats["skipped_cloud_placeholders"] += 1
                continue

            try:
                is_sym, is_dir, is_file, st = _entry_metadata(entry, entry_path)
            except OSError as exc:
                stats["walk_errors"] += 1
                errors.append({"stage": "stat", "path": entry_path, "error": str(exc)})
                continue

            if is_sym:
                stats["skipped_symlinks_or_reparse"] += 1
                continue

            if is_dir:
                if lower_name in CLOUD_SYNC_DIR_NAMES:
                    stats["skipped_cloud_sync_dirs"] += 1
                    errors.append(
                        {
                            "stage": "skipped_cloud_sync_dir",
                            "path": entry_path,
                            "error": "Skipped cloud-synced directory",
                        }
                    )
                    continue
                if lower_name in EXCLUDED_DIR_NAMES or lower_name.endswith(EXCLUDED_DIR_SUFFIXES):
                    stats["skipped_excluded_dirs"] += 1
                    continue
                if attrs & FILE_ATTRIBUTE_SYSTEM:
                    stats["skipped_system_dirs"] += 1
                    errors.append(
                        {
                            "stage": "skipped_system_dir",
                            "path": entry_path,
                            "error": "Skipped directory with Windows SYSTEM attribute",
                        }
                    )
                    continue
                subdirs.append(entry_path)
                continue

            if attrs & FILE_ATTRIBUTE_SYSTEM:
                stats["skipped_system_attrs"] += 1
                continue

            if not is_file or st is None:
                continue

            stats["files_seen"] += 1
            if lower_name.endswith(CLOUD_DOC_EXTENSIONS):
                stats["skipped_cloud_placeholders"] += 1
                continue
            if lower_name in EXCLUDED_FILE_NAMES:
                stats["skipped_excluded_files"] += 1
                continue

            if st.st_size == 0:
                stats["skipped_zero_byte"] += 1
                continue

            files.append(
                {
                    "path": entry_path,
                    "parent_dir": abs_path(current_dir),
                    "size": int(st.st_size),
                    "mtime_ns": int(st.st_mtime_ns),
                }
            )

        for sd in reversed(subdirs):
            stack.append(sd)

    return files, stats, errors


def load_hash_cache(cache_path: Path) -> dict[str, dict[str, Any]]:
    if not cache_path.exists():
        return {}
    try:
        with open(cache_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def save_hash_cache(cache_path: Path, cache: dict[str, dict[str, Any]]) -> None:
    atomic_write_json(cache_path, cache, indent=None)


def build_groups(
    duplicate_sets: list[dict[str, Any]],
    root: str,
    protected_roots: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    overlap_buckets: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    same_folder_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    protected_only_sets: list[dict[str, Any]] = []

    for dset in duplicate_sets:
        files = sorted(dset["files"], key=lambda f: file_priority_key(f, root, protected_roots))
        dset["files"] = files

        if all(is_protected_path(f["path"], protected_roots) for f in files):
            protected_only_sets.append(dset)
            continue

        dir_by_norm: dict[str, str] = {}
        for f in files:
            np = norm_path(f["parent_dir"])
            dir_by_norm.setdefault(np, f["parent_dir"])

        if len(dir_by_norm) == 1:
            only_norm_dir = next(iter(dir_by_norm))
            same_folder_buckets[only_norm_dir].append(dset)
        else:
            sorted_dirs = sorted(
                dir_by_norm.values(),
                key=lambda dp: dir_priority_key(dp, root, protected_roots),
            )
            key = tuple(norm_path(dp) for dp in sorted_dirs)
            overlap_buckets[key].append(dset)

    overlap_groups: list[dict[str, Any]] = []
    for norm_dir_tuple, sets in overlap_buckets.items():
        dir_display: dict[str, str] = {}
        for s in sets:
            for f in s["files"]:
                nd = norm_path(f["parent_dir"])
                dir_display.setdefault(nd, f["parent_dir"])

        folders: list[dict[str, Any]] = []
        for nd in norm_dir_tuple:
            dp = dir_display[nd]
            folders.append(
                {
                    "norm_dir": nd,
                    "dir_path": dp,
                    "protected": is_protected_path(dp, protected_roots),
                    "file_count": sum(1 for s in sets for f in s["files"] if norm_path(f["parent_dir"]) == nd),
                    "total_bytes": sum(
                        s["size"] for s in sets for f in s["files"] if norm_path(f["parent_dir"]) == nd
                    ),
                }
            )

        protected_dirs = [f["norm_dir"] for f in folders if f["protected"]]
        default_keep_dirs = protected_dirs if protected_dirs else [folders[0]["norm_dir"]]
        default_keep_set = set(default_keep_dirs)

        recoverable_bytes = 0
        recoverable_files = 0
        for s in sets:
            removable = [f for f in s["files"] if norm_path(f["parent_dir"]) not in default_keep_set]
            recoverable_files += len(removable)
            recoverable_bytes += sum(s["size"] for f in removable if int(f.get("st_nlink", 1)) <= 1)

        sets_sorted = sorted(sets, key=lambda s: (-s["size"], s["files"][0]["path"].lower()))
        overlap_groups.append(
            {
                "group_id": "",
                "kind": "overlap",
                "folders": folders,
                "default_keep_dirs": default_keep_dirs,
                "duplicate_set_count": len(sets_sorted),
                "total_files": sum(len(s["files"]) for s in sets_sorted),
                "recoverable_files_default": recoverable_files,
                "recoverable_bytes_default": recoverable_bytes,
                "sets": sets_sorted,
            }
        )

    overlap_groups.sort(key=lambda g: (-g["recoverable_bytes_default"], -g["duplicate_set_count"]))
    for idx, grp in enumerate(overlap_groups, start=1):
        grp["group_id"] = f"OVL-{idx:03d}"

    same_folder_groups: list[dict[str, Any]] = []
    for norm_dir, sets in same_folder_buckets.items():
        dir_path = sets[0]["files"][0]["parent_dir"]
        sets_sorted = sorted(sets, key=lambda s: (-s["size"], s["files"][0]["path"].lower()))
        recoverable_files = sum(len(s["files"]) - 1 for s in sets_sorted)
        recoverable_bytes = sum(
            s["size"] for s in sets_sorted for f in s["files"][1:] if int(f.get("st_nlink", 1)) <= 1
        )
        same_folder_groups.append(
            {
                "group_id": "",
                "kind": "same_folder",
                "norm_dir": norm_dir,
                "dir_path": dir_path,
                "duplicate_set_count": len(sets_sorted),
                "total_files": sum(len(s["files"]) for s in sets_sorted),
                "recoverable_files": recoverable_files,
                "recoverable_bytes": recoverable_bytes,
                "sets": sets_sorted,
            }
        )

    same_folder_groups.sort(key=lambda g: (-g["recoverable_bytes"], -g["duplicate_set_count"]))
    for idx, grp in enumerate(same_folder_groups, start=1):
        grp["group_id"] = f"SAME-{idx:03d}"

    return overlap_groups, same_folder_groups, protected_only_sets


def run_scan(
    root: str,
    protected_roots: list[str],
    report_dir: Path,
    use_cache: bool = True,
    quiet: bool = False,
    no_default_protect: bool = False,
) -> tuple[dict[str, Any], Path]:
    clean_root = clean_path_input(root)
    if not os.path.isdir(clean_root):
        raise FileNotFoundError(f"Scan root does not exist or is not a directory: {clean_root}")

    t_start = time.monotonic()
    if not quiet:
        print(f"[scan] Walking {clean_root} (read-only)...")
        print(f"[scan] Protected keep-only folders: {', '.join(protected_roots)}")

    files, walk_stats, errors = walk_files(clean_root)
    if not quiet:
        print(
            f"[scan] Walked {walk_stats['dirs_visited']:,} dirs, {len(files):,} candidate files "
            f"(skipped: {walk_stats['skipped_zero_byte']:,} 0-byte, "
            f"{walk_stats['skipped_excluded_dirs']:,} excluded dirs, "
            f"{walk_stats['skipped_excluded_files']:,} excluded files)"
        )

    # Stage 1: Exact byte size + priority-aware NTFS hard-link deduplication
    by_size: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for rec in files:
        by_size[rec["size"]].append(rec)

    size_candidates: list[list[dict[str, Any]]] = []
    for grp in by_size.values():
        if len(grp) < 2:
            continue
        # Sort by file priority before collapsing hardlinks so protected/higher-priority paths are kept
        grp_sorted = sorted(grp, key=lambda r: file_priority_key(r, clean_root, protected_roots))
        seen_inodes: dict[tuple[int, int], str] = {}
        deduped_grp: list[dict[str, Any]] = []
        for rec in grp_sorted:
            try:
                full_st = os.stat(win_long_path(rec["path"]), follow_symlinks=False)
                if int(full_st.st_size) != rec["size"]:
                    errors.append(
                        {
                            "stage": "hardlink_stat",
                            "path": rec["path"],
                            "error": f"File size changed during scan ({full_st.st_size} != {rec['size']})",
                        }
                    )
                    continue
                rec["st_dev"] = int(full_st.st_dev)
                rec["st_ino"] = int(full_st.st_ino)
                rec["st_nlink"] = int(full_st.st_nlink)
                inode_key = (rec["st_dev"], rec["st_ino"])
                if full_st.st_ino != 0:
                    existing = seen_inodes.get(inode_key)
                    if existing is not None and os.path.samefile(
                        win_long_path(existing), win_long_path(rec["path"])
                    ):
                        walk_stats["skipped_hardlinks"] += 1
                        continue
                    seen_inodes.setdefault(inode_key, rec["path"])
            except OSError as exc:
                errors.append({"stage": "hardlink_stat", "path": rec["path"], "error": str(exc)})
                continue
            deduped_grp.append(rec)
        if len(deduped_grp) >= 2:
            size_candidates.append(deduped_grp)

    size_candidate_files = sum(len(grp) for grp in size_candidates)
    size_candidate_bytes = sum(grp[0]["size"] * len(grp) for grp in size_candidates)
    if not quiet:
        print(
            f"[scan] Stage 1 (exact size): {len(size_candidates):,} size buckets, "
            f"{size_candidate_files:,} files ({format_bytes(size_candidate_bytes)})"
        )

    # Stage 2: 3-point partial SHA-256
    by_partial: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for grp in size_candidates:
        size = grp[0]["size"]
        for rec in grp:
            try:
                p_hash = compute_partial_sha256(rec["path"], size)
                by_partial[(size, p_hash)].append(rec)
            except OSError as exc:
                errors.append({"stage": "partial_hash", "path": rec["path"], "error": str(exc)})

    partial_candidates = [grp for grp in by_partial.values() if len(grp) >= 2]
    partial_candidate_files = sum(len(grp) for grp in partial_candidates)
    partial_candidate_bytes = sum(grp[0]["size"] * len(grp) for grp in partial_candidates)
    if not quiet:
        print(
            f"[scan] Stage 2 (3-point partial SHA-256): {len(partial_candidates):,} buckets, "
            f"{partial_candidate_files:,} files ({format_bytes(partial_candidate_bytes)})"
        )

    # Stage 3: Full SHA-256
    cache_path = report_dir / "hash_cache.json"
    hash_cache = load_hash_cache(cache_path) if use_cache else {}
    cache_dirty = False
    if use_cache and hash_cache:
        walked_norms = {norm_path(f["path"]) for f in files}
        stale_keys = [k for k in hash_cache if is_under_dir(k, clean_root) and k not in walked_norms]
        for k in stale_keys:
            del hash_cache[k]
            cache_dirty = True

    cache_hits = 0
    hashed_bytes = 0
    newly_hashed_bytes = 0
    hashed_files = 0
    last_progress = time.monotonic()
    t_hash_start = time.monotonic()

    by_full: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for grp in partial_candidates:
        size = grp[0]["size"]
        for rec in grp:
            npath = norm_path(rec["path"])
            cached = hash_cache.get(npath) if use_cache else None
            full_hash: str | None = None
            rec_dev = rec.get("st_dev", 0)
            rec_ino = rec.get("st_ino", 0)
            dev_ino_ok = (
                rec_ino == 0
                or (cached is not None and cached.get("st_dev") == rec_dev and cached.get("st_ino") == rec_ino)
            )
            if (
                cached
                and cached.get("size") == size
                and cached.get("mtime_ns") == rec["mtime_ns"]
                and dev_ino_ok
                and isinstance(cached.get("sha256"), str)
                and SHA256_RE.match(cached["sha256"])
            ):
                full_hash = cached["sha256"]
                cache_hits += 1
            else:
                try:
                    full_hash = compute_full_sha256(rec["path"], expected_size=size)
                    newly_hashed_bytes += size
                    if use_cache:
                        hash_cache[npath] = {
                            "size": size,
                            "mtime_ns": rec["mtime_ns"],
                            "st_dev": rec_dev,
                            "st_ino": rec_ino,
                            "sha256": full_hash,
                        }
                        cache_dirty = True
                except OSError as exc:
                    errors.append({"stage": "full_hash", "path": rec["path"], "error": str(exc)})
                    continue

            hashed_files += 1
            hashed_bytes += size
            by_full[(size, full_hash)].append(rec)

            now = time.monotonic()
            if not quiet and (now - last_progress >= 2.0 or hashed_files == partial_candidate_files):
                elapsed = max(now - t_hash_start, 0.001)
                mb_s = (newly_hashed_bytes / (1024 * 1024)) / elapsed
                pct = (hashed_bytes / max(partial_candidate_bytes, 1)) * 100.0
                print(
                    f"[scan] Stage 3 (full SHA-256): {hashed_files}/{partial_candidate_files} files "
                    f"({format_bytes(hashed_bytes)} / {format_bytes(partial_candidate_bytes)}, "
                    f"{pct:.1f}%, {mb_s:.1f} MB/s disk read)"
                )
                last_progress = now

    if use_cache and cache_dirty:
        save_hash_cache(cache_path, hash_cache)

    duplicate_sets: list[dict[str, Any]] = []
    for (size, full_hash), recs in by_full.items():
        if len(recs) >= 2:
            duplicate_sets.append(
                {
                    "sha256": full_hash,
                    "size": size,
                    "files": recs,
                }
            )

    overlap_groups, same_folder_groups, protected_only_sets = build_groups(
        duplicate_sets, clean_root, protected_roots
    )

    total_overlap_recoverable = sum(g["recoverable_bytes_default"] for g in overlap_groups)
    total_same_recoverable = sum(g["recoverable_bytes"] for g in same_folder_groups)
    total_recoverable = total_overlap_recoverable + total_same_recoverable
    protected_only_extra_bytes = sum(s["size"] * (len(s["files"]) - 1) for s in protected_only_sets)

    run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = report_dir / run_stamp
    counter = 1
    while run_dir.exists():
        counter += 1
        run_dir = report_dir / f"{run_stamp}_{counter}"
    run_dir.mkdir(parents=True, exist_ok=True)

    duration_sec = round(time.monotonic() - t_start, 2)
    report: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "root": clean_root,
        "protected_roots": [abs_path(p) for p in protected_roots],
        "no_default_protect": no_default_protect,
        "duration_seconds": duration_sec,
        "stats": {
            **walk_stats,
            "total_candidate_files": len(files),
            "total_candidate_bytes": sum(f["size"] for f in files),
            "stage1_size_buckets": len(size_candidates),
            "stage1_files": size_candidate_files,
            "stage2_partial_buckets": len(partial_candidates),
            "stage2_files": partial_candidate_files,
            "stage3_cache_hits": cache_hits,
            "verified_duplicate_sets": len(duplicate_sets),
            "overlap_groups": len(overlap_groups),
            "same_folder_groups": len(same_folder_groups),
            "protected_only_sets": len(protected_only_sets),
            "protected_only_extra_bytes": protected_only_extra_bytes,
            "recoverable_bytes_overlap_default": total_overlap_recoverable,
            "recoverable_bytes_same_folder": total_same_recoverable,
            "recoverable_bytes_total_default": total_recoverable,
            "error_count": len(errors),
        },
        "errors": errors,
        "overlap_groups": overlap_groups,
        "same_folder_groups": same_folder_groups,
        "protected_only_sets": protected_only_sets,
    }

    scan_json_path = run_dir / "scan_report.json"
    atomic_write_json(scan_json_path, report, indent=2)

    csv_path = run_dir / "duplicates.csv"
    write_duplicates_csv(csv_path, overlap_groups, same_folder_groups, protected_only_sets, protected_roots)

    summary_path = run_dir / "scan_summary.md"
    write_scan_summary(summary_path, report, scan_json_path, csv_path)

    if not quiet:
        print(f"[scan] Complete in {duration_sec:.2f}s. Zero files modified on {clean_root}.")
        print(
            f"[scan] Verified {len(duplicate_sets):,} duplicate sets | "
            f"{len(overlap_groups):,} Folder Overlap Groups | "
            f"{len(same_folder_groups):,} Same-Folder Groups | "
            f"{format_bytes(total_recoverable)} recoverable by default"
        )
        print(f"[scan] Summary: {summary_path}")

    return report, scan_json_path


def write_duplicates_csv(
    csv_path: Path,
    overlap_groups: list[dict[str, Any]],
    same_folder_groups: list[dict[str, Any]],
    protected_only_sets: list[dict[str, Any]],
    protected_roots: list[str],
) -> None:
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            ["group_id", "group_kind", "sha256", "size_bytes", "size_human", "protected", "default_action", "path"]
        )
        for grp in overlap_groups:
            keep_set = set(grp["default_keep_dirs"])
            for s in grp["sets"]:
                for f in s["files"]:
                    is_prot = is_protected_path(f["path"], protected_roots)
                    action = "KEEP" if norm_path(f["parent_dir"]) in keep_set or is_prot else "DUPLICATE_CANDIDATE"
                    writer.writerow(
                        [grp["group_id"], "overlap", s["sha256"], s["size"], format_bytes(s["size"]), is_prot, action, f["path"]]
                    )
        for grp in same_folder_groups:
            for s in grp["sets"]:
                for idx, f in enumerate(s["files"]):
                    is_prot = is_protected_path(f["path"], protected_roots)
                    action = "KEEP" if idx == 0 or is_prot else "DUPLICATE_CANDIDATE"
                    writer.writerow(
                        [grp["group_id"], "same_folder", s["sha256"], s["size"], format_bytes(s["size"]), is_prot, action, f["path"]]
                    )
        for idx, s in enumerate(protected_only_sets, start=1):
            for f in s["files"]:
                writer.writerow(
                    [f"PROT-{idx:03d}", "protected_only", s["sha256"], s["size"], format_bytes(s["size"]), True, "PROTECTED_SKIP", f["path"]]
                )


def write_scan_summary(
    summary_path: Path,
    report: dict[str, Any],
    scan_json_path: Path,
    csv_path: Path,
) -> None:
    st = report["stats"]
    lines: list[str] = [
        f"# Deduplication Scan Summary (`{report['root']}`)",
        "",
        f"- **Generated:** {report['generated_at']}",
        f"- **Duration:** {report['duration_seconds']}s",
        f"- **Protected Keep-Only Folders:** {', '.join(f'`{p}`' for p in report['protected_roots'])}",
        f"- **Candidate Files Scanned:** {st['total_candidate_files']:,} ({format_bytes(st['total_candidate_bytes'])})",
        f"- **Verified Exact Duplicate Sets:** {st['verified_duplicate_sets']:,}",
        f"- **Default Recoverable Space:** **{format_bytes(st['recoverable_bytes_total_default'])}** "
        f"(Overlap: {format_bytes(st['recoverable_bytes_overlap_default'])}, "
        f"Same-Folder: {format_bytes(st['recoverable_bytes_same_folder'])})",
        f"- **Skipped Safety Exclusions:** {st['skipped_zero_byte']:,} zero-byte, "
        f"{st['skipped_hardlinks']:,} hardlinks, {st['skipped_symlinks_or_reparse']:,} symlinks/reparse points, "
        f"{st['skipped_system_attrs']:,} system files, {st.get('skipped_system_dirs', 0):,} system dirs, "
        f"{st.get('skipped_cloud_sync_dirs', 0):,} cloud-sync dirs, {st.get('skipped_cloud_placeholders', 0):,} cloud placeholders, "
        f"{st['skipped_excluded_dirs']:,} excluded dirs, {st.get('skipped_excluded_files', 0):,} excluded files",
        f"- **Errors:** {st['error_count']}",
        "",
        "## Folder Overlap Groups",
        "",
    ]

    if report["overlap_groups"]:
        lines.append("| Group | Sets | Default Recoverable | Folders (Keep default marked `*`) |")
        lines.append("| --- | ---: | ---: | --- |")
        for grp in report["overlap_groups"]:
            keep_set = set(grp["default_keep_dirs"])
            folder_desc = "<br>".join(
                f"{'* ' if f['norm_dir'] in keep_set else ''}`{f['dir_path']}`"
                f"{' [PROTECTED]' if f['protected'] else ''}"
                for f in grp["folders"]
            )
            lines.append(
                f"| {grp['group_id']} | {grp['duplicate_set_count']} | "
                f"{format_bytes(grp['recoverable_bytes_default'])} | {folder_desc} |"
            )
    else:
        lines.append("_None found._")

    lines.extend(["", "## Same-Folder Duplicate Groups", ""])
    if report["same_folder_groups"]:
        lines.append("| Group | Sets | Recoverable | Directory |")
        lines.append("| --- | ---: | ---: | --- |")
        for grp in report["same_folder_groups"]:
            lines.append(
                f"| {grp['group_id']} | {grp['duplicate_set_count']} | "
                f"{format_bytes(grp['recoverable_bytes'])} | `{grp['dir_path']}` |"
            )
    else:
        lines.append("_None found._")

    lines.extend(
        [
            "",
            "## Protected-Only Duplicates (Left Untouched)",
            f"- Duplicate sets solely inside protected folders: **{st['protected_only_sets']:,}** "
            f"({format_bytes(st['protected_only_extra_bytes'])} extra within protected folders; never touched).",
        ]
    )

    if report["errors"]:
        lines.extend(["", "## Scan Warnings / Errors", ""])
        for err in report["errors"][:50]:
            lines.append(f"- `{err['stage']}` `{err['path']}`: {err['error']}")

    lines.extend(
        [
            "",
            "## Next Step",
            "Run the interactive folder-selection wizard (still read-only on `D:\\`):",
            "```powershell",
            f'python scripts/dedupe_d_drive.py choose --scan "{scan_json_path}"',
            "```",
            f"Full spreadsheet export: `{csv_path}`",
            "",
        ]
    )

    with open(summary_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def find_latest_scan_report(report_dir: Path) -> Path:
    candidates = sorted(report_dir.glob("*/scan_report.json"), key=lambda p: p.parent.name, reverse=True)
    if not candidates:
        raise FileNotFoundError(f"No scan_report.json found under {report_dir}")
    return candidates[0]


def effective_protected_roots_for_plan(
    plan: dict[str, Any],
    extra_protected_roots: list[str] | None = None,
) -> list[str]:
    root = abs_path(plan["root"])
    raw: list[str] = []
    if not plan.get("no_default_protect", False):
        raw.extend(abs_path(os.path.join(root, sub)) for sub in DEFAULT_PROTECTED_SUBDIRS)
    for p in plan.get("protected_roots", []):
        raw.append(abs_path(p))
    if extra_protected_roots:
        for p in extra_protected_roots:
            stripped = p.strip()
            if not stripped:
                continue
            is_drive_or_abs = os.path.isabs(stripped) or (len(stripped) >= 2 and stripped[1] == ":")
            raw.append(abs_path(stripped) if is_drive_or_abs else abs_path(os.path.join(root, stripped)))

    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        key = norm_path(item)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def path_contains_dir_name(path: str, dir_name: str) -> bool:
    target = dir_name.lower()
    ap = abs_path(path)
    if any(part.lower() == target for part in Path(ap).parts):
        return True
    try:
        rp = resolve_realpath(ap)
        if any(part.lower() == target for part in Path(rp).parts):
            return True
    except OSError:
        return True
    return False


def validate_action_plan_safety(
    plan: dict[str, Any],
    extra_protected_roots: list[str] | None = None,
) -> None:
    if not isinstance(plan.get("root"), str) or not plan["root"].strip():
        raise SafetyError("Action plan is missing a valid scan root.")
    root = abs_path(plan["root"])
    try:
        real_root = resolve_realpath(root)
    except OSError as exc:
        raise SafetyError(f"Cannot resolve scan root ({root}): {exc}") from exc
    protected_roots = effective_protected_roots_for_plan(plan, extra_protected_roots)
    actions = plan["actions"]
    dup_norms: set[str] = set()
    dup_canons: set[str] = set()
    cloud_cache: dict[str, bool] = {}
    for act in actions:
        dup = act["duplicate_path"]
        keeper = act["keeper_path"]
        size = int(act.get("size", 0))
        sha = str(act.get("sha256", ""))
        if size <= 0:
            raise SafetyError(f"Action has invalid non-positive size ({size}): {dup}")
        if not SHA256_RE.match(sha):
            raise SafetyError(f"Action has invalid SHA-256 digest: {dup}")
        if not is_under_dir(dup, root):
            raise SafetyError(f"Duplicate path is outside scan root ({root}): {dup}")
        try:
            real_dup = resolve_realpath(dup)
            real_keeper = resolve_realpath(keeper)
        except OSError as exc:
            raise SafetyError(f"Failed to resolve canonical path for action ({dup}): {exc}") from exc
        if not is_under_dir(real_dup, real_root):
            raise SafetyError(f"Duplicate canonical path escapes scan root ({real_root}): {real_dup}")
        if is_protected_path(dup, protected_roots):
            raise SafetyError(f"Protected path cannot be scheduled for quarantine: {dup}")
        if path_contains_dir_name(dup, QUARANTINE_DIR_NAME):
            raise SafetyError(f"Duplicate path is already inside {QUARANTINE_DIR_NAME}: {dup}")
        if path_contains_dir_name(keeper, QUARANTINE_DIR_NAME):
            raise SafetyError(f"Keeper path cannot be inside {QUARANTINE_DIR_NAME}: {keeper}")
        if is_cloud_sync_path(dup, marker_cache=cloud_cache):
            raise SafetyError(f"Refusing to touch cloud-synced path: {dup}")
        if is_cloud_sync_path(keeper, marker_cache=cloud_cache):
            raise SafetyError(f"Refusing to rely on cloud-synced keeper: {keeper}")
        ndup = norm_path(dup)
        nkeeper = norm_path(keeper)
        canon_dup = norm_path(real_dup)
        canon_keeper = norm_path(real_keeper)
        if ndup == nkeeper or canon_dup == canon_keeper:
            raise SafetyError(f"Duplicate path equals keeper path: {dup}")
        if ndup in dup_norms or canon_dup in dup_canons:
            raise SafetyError(f"Duplicate path listed multiple times in plan: {dup}")
        dup_norms.add(ndup)
        dup_canons.add(canon_dup)

    for act in actions:
        keeper = act["keeper_path"]
        nkeeper = norm_path(keeper)
        canon_keeper = norm_path(resolve_realpath(keeper))
        if nkeeper in dup_norms or canon_keeper in dup_canons:
            raise SafetyError(
                f"Keeper path is also scheduled as a duplicate in the same plan: {keeper}"
            )


def materialize_actions_from_decisions(
    report: dict[str, Any],
    decisions: dict[str, Any],
) -> list[dict[str, Any]]:
    root = report["root"]
    protected_roots = effective_protected_roots_for_plan(report)
    actions: list[dict[str, Any]] = []

    for grp in report["overlap_groups"]:
        dec = decisions.get(grp["group_id"])
        if not dec or dec.get("mode") == "skip":
            continue
        keep_dirs = {norm_path(d) for d in dec["keep_dirs"]}
        for f in grp["folders"]:
            if f["protected"] or is_protected_path(f["dir_path"], protected_roots):
                keep_dirs.add(f["norm_dir"])
        if not keep_dirs:
            raise SafetyError(f"Group {grp['group_id']} has no keeper directory selected.")

        for s in grp["sets"]:
            keepers = [
                f
                for f in s["files"]
                if norm_path(f["parent_dir"]) in keep_dirs or is_protected_path(f["path"], protected_roots)
            ]
            if not keepers:
                raise SafetyError(f"No keeper found in {grp['group_id']} for sha256={s['sha256']}")
            keepers.sort(key=lambda f: file_priority_key(f, root, protected_roots))
            chosen_keeper = keepers[0]
            dups = [
                f
                for f in s["files"]
                if norm_path(f["parent_dir"]) not in keep_dirs and not is_protected_path(f["path"], protected_roots)
            ]
            for d in dups:
                if is_protected_path(d["path"], protected_roots):
                    raise SafetyError(f"Refusing to queue protected file: {d['path']}")
                actions.append(
                    {
                        "group_id": grp["group_id"],
                        "sha256": s["sha256"],
                        "size": s["size"],
                        "keeper_path": chosen_keeper["path"],
                        "duplicate_path": d["path"],
                    }
                )

    for grp in report["same_folder_groups"]:
        dec = decisions.get(grp["group_id"])
        if not dec or dec.get("mode") == "skip":
            continue
        tie_mode = dec.get("tie_mode", "cleanest")
        for s in grp["sets"]:
            ordered = sorted(s["files"], key=lambda f: file_priority_key(f, root, protected_roots, tie_mode=tie_mode))
            chosen_keeper = ordered[0]
            for d in ordered[1:]:
                if is_protected_path(d["path"], protected_roots):
                    continue
                actions.append(
                    {
                        "group_id": grp["group_id"],
                        "sha256": s["sha256"],
                        "size": s["size"],
                        "keeper_path": chosen_keeper["path"],
                        "duplicate_path": d["path"],
                    }
                )

    return actions


def inspect_overlap_group(grp: dict[str, Any], limit: int = 25) -> None:
    print(f"\n--- Inspecting {grp['group_id']} ({grp['duplicate_set_count']} sets, showing up to {limit}) ---")
    for idx, s in enumerate(grp["sets"][:limit], start=1):
        print(f"  {idx}. {format_bytes(s['size'])} | sha256={s['sha256'][:12]}...")
        for f in s["files"]:
            print(f"       {f['path']}")
    if len(grp["sets"]) > limit:
        print(f"  ... ({len(grp['sets']) - limit} more sets in CSV)")
    print("")


def run_choose(
    scan_path: Path,
    out_path: Path,
    resume: bool = False,
    auto_default: bool = False,
    input_fn: Any = input,
) -> dict[str, Any]:
    with open(scan_path, "r", encoding="utf-8") as fh:
        report = json.load(fh)

    decisions: dict[str, Any] = {}
    if resume and out_path.exists():
        with open(out_path, "r", encoding="utf-8") as fh:
            prev = json.load(fh)
        prev_gen = prev.get("scan_generated_at")
        cur_gen = report.get("generated_at")
        if prev_gen is not None and cur_gen is not None:
            if prev_gen != cur_gen:
                raise SafetyError(
                    "Cannot --resume: existing action_plan.json was generated from a different scan report "
                    f"({prev_gen} != {cur_gen})."
                )
        elif prev.get("scan_report_path") and norm_path(prev["scan_report_path"]) != norm_path(str(scan_path)):
            raise SafetyError(
                "Cannot --resume: existing action_plan.json points to a different scan report "
                f"({prev['scan_report_path']} != {scan_path})."
            )
        if isinstance(prev.get("decisions"), dict):
            decisions = prev["decisions"]

    overlap_groups = report["overlap_groups"]
    same_folder_groups = report["same_folder_groups"]

    quit_early = False
    try:
        for idx, grp in enumerate(overlap_groups, start=1):
            gid = grp["group_id"]
            if resume and gid in decisions:
                continue

            if auto_default:
                decisions[gid] = {"mode": "keep_dirs", "keep_dirs": grp["default_keep_dirs"]}
                continue

            default_indices = [
                str(i)
                for i, f in enumerate(grp["folders"], start=1)
                if f["norm_dir"] in set(grp["default_keep_dirs"])
            ]
            default_str = ",".join(default_indices)
            samples = ", ".join(
                f"{os.path.basename(s['files'][0]['path'])} ({format_bytes(s['size'])})"
                for s in grp["sets"][:4]
            )
            print(f"\n=== Folder Overlap Group {idx} / {len(overlap_groups)} [{gid}] ===")
            print(
                f"{grp['duplicate_set_count']} exact duplicate sets | "
                f"{format_bytes(grp['recoverable_bytes_default'])} recoverable (default)"
            )
            print(f"Samples: {samples}")
            for f_idx, f in enumerate(grp["folders"], start=1):
                tags: list[str] = []
                if f["protected"]:
                    tags.append("PROTECTED - ALWAYS KEPT")
                if f["norm_dir"] in set(grp["default_keep_dirs"]):
                    tags.append("recommended default")
                tag_str = f" ({', '.join(tags)})" if tags else ""
                print(f"  [{f_idx}] {f['dir_path']} [{f['file_count']} files]{tag_str}")

            while True:
                raw = input_fn(
                    f"Enter folder number(s) to KEEP (e.g. '1' or '1,2'), "
                    f"[Enter] default ({default_str}), [i] inspect, [s] skip, [q] save & quit: "
                ).strip()
                low = raw.lower()
                if low == "i":
                    inspect_overlap_group(grp)
                    continue
                if low == "s":
                    decisions[gid] = {"mode": "skip"}
                    break
                if low == "q":
                    quit_early = True
                    break
                if raw == "":
                    decisions[gid] = {"mode": "keep_dirs", "keep_dirs": grp["default_keep_dirs"]}
                    break

                tokens = [t.strip() for t in raw.split(",") if t.strip()]
                try:
                    chosen_nums = [int(t) for t in tokens]
                except ValueError:
                    print("Invalid input. Enter numbers separated by commas, Enter, i, s, or q.")
                    continue

                if not chosen_nums or any(n < 1 or n > len(grp["folders"]) for n in chosen_nums):
                    print(f"Enter numbers between 1 and {len(grp['folders'])}.")
                    continue

                keep_dirs: list[str] = []
                for n in chosen_nums:
                    nd = grp["folders"][n - 1]["norm_dir"]
                    if nd not in keep_dirs:
                        keep_dirs.append(nd)
                auto_added: list[str] = []
                for f in grp["folders"]:
                    if f["protected"] and f["norm_dir"] not in keep_dirs:
                        keep_dirs.append(f["norm_dir"])
                        auto_added.append(f["dir_path"])
                if auto_added:
                    keep_set = set(keep_dirs)
                    queued_in_grp = sum(
                        1
                        for s in grp["sets"]
                        for sf in s["files"]
                        if norm_path(sf["parent_dir"]) not in keep_set
                    )
                    print(
                        f"  Note: protected folder(s) automatically kept ({', '.join(auto_added)}); "
                        f"{queued_in_grp:,} file(s) queued for quarantine in {gid}."
                    )
                decisions[gid] = {"mode": "keep_dirs", "keep_dirs": keep_dirs}
                break

            if quit_early:
                break

        if not quit_early:
            for idx, grp in enumerate(same_folder_groups, start=1):
                gid = grp["group_id"]
                if resume and gid in decisions:
                    continue

                if auto_default:
                    decisions[gid] = {"mode": "same_folder", "tie_mode": "cleanest"}
                    continue

                samples = ", ".join(
                    f"{os.path.basename(s['files'][0]['path'])} ({format_bytes(s['size'])})"
                    for s in grp["sets"][:4]
                )
                print(f"\n=== Same-Folder Group {idx} / {len(same_folder_groups)} [{gid}] ===")
                print(f"Folder: {grp['dir_path']}")
                print(
                    f"{grp['duplicate_set_count']} duplicate sets | "
                    f"{format_bytes(grp['recoverable_bytes'])} recoverable"
                )
                print(f"Samples: {samples}")
                print("  [1] Keep cleanest / shortest name (default)")
                print("  [2] Keep oldest modified")
                print("  [3] Keep newest modified")

                while True:
                    raw = input_fn("Choose [1-3], [Enter] default (1), [i] inspect, [s] skip, [q] save & quit: ").strip()
                    low = raw.lower()
                    if low == "i":
                        inspect_overlap_group(grp)
                        continue
                    if low == "s":
                        decisions[gid] = {"mode": "skip"}
                        break
                    if low == "q":
                        quit_early = True
                        break
                    if raw in ("", "1"):
                        decisions[gid] = {"mode": "same_folder", "tie_mode": "cleanest"}
                        break
                    if raw == "2":
                        decisions[gid] = {"mode": "same_folder", "tie_mode": "oldest"}
                        break
                    if raw == "3":
                        decisions[gid] = {"mode": "same_folder", "tie_mode": "newest"}
                        break
                    print("Invalid choice.")

                if quit_early:
                    break
    except (KeyboardInterrupt, EOFError):
        quit_early = True
        print("\n[choose] Interrupted; saving partial decisions...")

    actions = materialize_actions_from_decisions(report, decisions)
    plan = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "scan_report_path": str(scan_path),
        "scan_generated_at": report.get("generated_at"),
        "root": report["root"],
        "protected_roots": report["protected_roots"],
        "no_default_protect": bool(report.get("no_default_protect", False)),
        "completed": not quit_early,
        "decisions": decisions,
        "summary": {
            "total_actions": len(actions),
            "total_recoverable_bytes": sum(a["size"] for a in actions),
        },
        "actions": actions,
    }
    validate_action_plan_safety(plan)

    atomic_write_json(out_path, plan, indent=2)

    summary_md = out_path.with_name(f"{out_path.stem}_summary.md")
    with open(summary_md, "w", encoding="utf-8") as fh:
        fh.write(
            "\n".join(
                [
                    "# Action Plan Summary",
                    "",
                    f"- **Completed All Groups:** {plan['completed']}",
                    f"- **Files Queued for Quarantine:** {len(actions):,}",
                    f"- **Space to Reclaim:** {format_bytes(plan['summary']['total_recoverable_bytes'])}",
                    "",
                    "## Next Step (Dry-Run Preview First)",
                    "```powershell",
                    f'python scripts/dedupe_d_drive.py quarantine --plan "{out_path}"',
                    "```",
                    "Then execute quarantine when ready:",
                    "```powershell",
                    f'python scripts/dedupe_d_drive.py quarantine --plan "{out_path}" --execute',
                    "```",
                    "",
                ]
            )
        )

    return plan


def _nearest_existing_ancestor(path: str) -> str | None:
    cur = Path(abs_path(path))
    while True:
        if os.path.exists(win_long_path(str(cur))):
            return str(cur)
        if cur.parent == cur:
            return None
        cur = cur.parent


def same_volume(path_a: str, path_b: str) -> bool:
    try:
        ap_a = resolve_realpath(path_a)
        ap_b = resolve_realpath(path_b)
    except OSError:
        return False
    drive_a = os.path.splitdrive(ap_a)[0].lower()
    drive_b = os.path.splitdrive(ap_b)[0].lower()
    if drive_a or drive_b:
        if drive_a != drive_b:
            return False
    anc_a = _nearest_existing_ancestor(ap_a)
    anc_b = _nearest_existing_ancestor(ap_b)
    if not anc_a or not anc_b:
        return False
    try:
        dev_a = int(os.stat(win_long_path(anc_a)).st_dev)
        dev_b = int(os.stat(win_long_path(anc_b)).st_dev)
        if dev_a == 0 or dev_b == 0 or dev_a != dev_b:
            return False
    except OSError:
        return False
    return True


def run_quarantine(
    plan_path: Path,
    quarantine_root: str | None = None,
    execute: bool = False,
    byte_compare: bool = False,
    extra_protected: list[str] | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    with open(plan_path, "r", encoding="utf-8") as fh:
        plan = json.load(fh)

    validate_action_plan_safety(plan, extra_protected_roots=extra_protected)

    root = abs_path(plan["root"])
    protected_roots = effective_protected_roots_for_plan(plan, extra_protected)
    q_root = (
        clean_path_input(quarantine_root)
        if quarantine_root
        else abs_path(os.path.join(root, QUARANTINE_DIR_NAME))
    )

    if not same_volume(root, q_root):
        raise SafetyError(
            f"Quarantine root ({q_root}) must be on the same drive/volume as root ({root}) for zero-extra-space atomic move."
        )
    if norm_path(q_root) == norm_path(root):
        raise SafetyError(f"Quarantine root cannot be identical to scan root ({root}).")
    if is_protected_path(q_root, protected_roots):
        raise SafetyError(f"Quarantine root cannot be inside a protected folder: {q_root}")
    if any(is_under_dir(prot, q_root) for prot in protected_roots):
        raise SafetyError(f"Quarantine root cannot enclose a protected folder: {q_root}")
    cloud_cache: dict[str, bool] = {}
    if is_cloud_sync_path(q_root, marker_cache=cloud_cache):
        raise SafetyError(f"Quarantine root cannot be inside a cloud-synced directory: {q_root}")
    anc_q = _nearest_existing_ancestor(q_root)
    if anc_q and has_reparse_or_system_ancestor(anc_q):
        raise SafetyError(f"Quarantine root ancestor cannot be a symlink, reparse point, or system directory: {anc_q}")

    actions = plan["actions"]
    try:
        real_q_root = resolve_realpath(q_root)
    except OSError as exc:
        raise SafetyError(f"Cannot resolve quarantine root ({q_root}): {exc}") from exc
    for act in actions:
        for role, p in (("duplicate", act["duplicate_path"]), ("keeper", act["keeper_path"])):
            if is_under_dir(p, q_root) or is_under_dir(resolve_realpath(p), real_q_root):
                raise SafetyError(f"{role.capitalize()} path cannot be inside quarantine_root ({q_root}): {p}")

    total_bytes = sum(a["size"] for a in actions)
    if not quiet:
        if plan.get("completed") is False:
            print("[quarantine:WARNING] This action plan is incomplete (saved early before finishing all groups).")
        mode_label = "EXECUTE" if execute else "DRY-RUN"
        print(f"[quarantine:{mode_label}] {len(actions):,} files queued ({format_bytes(total_bytes)}) -> {q_root}")

    if not execute:
        if not quiet:
            for act in actions[:20]:
                print(f"  [dry-run] MOVE {act['duplicate_path']}  (keeper: {act['keeper_path']})")
            if len(actions) > 20:
                print(f"  ... ({len(actions) - 20} more files)")
        return {
            "executed": False,
            "queued_count": len(actions),
            "queued_bytes": total_bytes,
            "moved_count": 0,
            "moved_bytes": 0,
            "skipped_live_mismatch": 0,
            "skipped_move_error": 0,
        }

    base_run_id = datetime.now().strftime("run_%Y%m%d_%H%M%S")
    run_id = base_run_id
    run_q_dir = Path(q_root) / run_id
    manifest_jsonl = plan_path.parent / f"quarantine_manifest_{run_id}.jsonl"
    counter = 1
    while os.path.exists(win_long_path(str(run_q_dir))) or manifest_jsonl.exists():
        counter += 1
        run_id = f"{base_run_id}_{counter}"
        run_q_dir = Path(q_root) / run_id
        manifest_jsonl = plan_path.parent / f"quarantine_manifest_{run_id}.jsonl"
    os.makedirs(win_long_path(str(run_q_dir)), exist_ok=True)
    marker_path = win_long_path(str(Path(q_root) / QUARANTINE_MARKER_FILE))
    if not os.path.lexists(marker_path):
        with open(marker_path, "w", encoding="utf-8") as mk:
            mk.write("dedupe_d_drive quarantine root\n")

    manifest_summary = plan_path.parent / f"quarantine_manifest_{run_id}.json"

    live_keeper_hashes: dict[tuple[str, int, int, int], str] = {}
    moved_count = 0
    moved_bytes = 0
    skipped_live_mismatch = 0
    skipped_move_error = 0
    processed_bytes = 0
    warnings: list[dict[str, str]] = []
    t_start = time.monotonic()
    last_progress = t_start
    total_actions = len(actions)

    with open(manifest_jsonl, "a", encoding="utf-8") as mf:
        for idx, act in enumerate(actions, start=1):
            dup_path = act["duplicate_path"]
            keeper_path = act["keeper_path"]
            expected_size = int(act["size"])
            expected_sha = act["sha256"]

            if is_protected_path(dup_path, protected_roots):
                raise SafetyError(f"Protected path encountered during quarantine execution: {dup_path}")
            if is_cloud_sync_path(dup_path, marker_cache=cloud_cache) or is_cloud_sync_path(keeper_path, marker_cache=cloud_cache):
                raise SafetyError(f"Cloud-synced path encountered during quarantine execution: {dup_path}")

            k_os = win_long_path(keeper_path)
            d_os = win_long_path(dup_path)

            # Live verification of keeper
            try:
                if (
                    not os.path.isfile(k_os)
                    or os.path.islink(k_os)
                    or has_disallowed_win_attrs(keeper_path)
                    or has_reparse_or_system_ancestor(keeper_path, stop_at=root)
                ):
                    raise OSError("Keeper missing, symlink, reparse point, cloud placeholder, or system file")
                k_stat = os.stat(k_os, follow_symlinks=False)
                if int(k_stat.st_size) != expected_size:
                    raise OSError(f"Keeper size changed ({k_stat.st_size} != {expected_size})")
                k_cache_key = (
                    norm_path(keeper_path),
                    int(k_stat.st_size),
                    int(k_stat.st_mtime_ns),
                    int(k_stat.st_ino),
                )
                k_sha = live_keeper_hashes.get(k_cache_key)
                if k_sha is None:
                    k_sha = compute_full_sha256(keeper_path, expected_size=expected_size)
                    live_keeper_hashes[k_cache_key] = k_sha
                if k_sha != expected_sha:
                    raise OSError("Keeper SHA-256 mismatch")
            except OSError as exc:
                skipped_live_mismatch += 1
                warnings.append({"path": dup_path, "reason": f"keeper_check_failed: {exc}"})
                continue

            # Live verification of duplicate
            try:
                if (
                    not os.path.isfile(d_os)
                    or os.path.islink(d_os)
                    or has_disallowed_win_attrs(dup_path)
                    or has_reparse_or_system_ancestor(dup_path, stop_at=root)
                ):
                    raise OSError("Duplicate missing, symlink, reparse point, cloud placeholder, or system file")
                if os.path.samefile(k_os, d_os):
                    raise OSError("Duplicate and keeper refer to same file (hardlink/samefile)")
                d_stat = os.stat(d_os, follow_symlinks=False)
                if int(d_stat.st_size) != expected_size:
                    raise OSError(f"Duplicate size changed ({d_stat.st_size} != {expected_size})")
                d_sha = compute_full_sha256(dup_path, expected_size=expected_size)
                if d_sha != expected_sha:
                    raise OSError("Duplicate SHA-256 mismatch")
                if byte_compare and not files_byte_equal(keeper_path, dup_path):
                    raise OSError("Byte-by-byte comparison failed")
            except OSError as exc:
                skipped_live_mismatch += 1
                warnings.append({"path": dup_path, "reason": f"duplicate_check_failed: {exc}"})
                continue

            try:
                rel_dup = os.path.relpath(abs_path(dup_path), root)
            except ValueError as exc:
                skipped_live_mismatch += 1
                warnings.append({"path": dup_path, "reason": f"relpath_failed: {exc}"})
                continue

            if rel_dup == ".." or rel_dup.startswith(".." + os.sep) or os.path.isabs(rel_dup):
                raise SafetyError(f"Duplicate path escapes scan root ({root}): {dup_path}")

            target_path = Path(abs_path(os.path.join(str(run_q_dir), rel_dup)))
            if not is_under_dir(str(target_path), str(run_q_dir)):
                raise SafetyError(f"Computed quarantine target escapes {run_q_dir}: {target_path}")

            t_os = win_long_path(str(target_path))
            if os.path.lexists(t_os):
                skipped_live_mismatch += 1
                warnings.append({"path": dup_path, "reason": f"quarantine_target_exists: {target_path}"})
                continue

            try:
                os.makedirs(win_long_path(str(target_path.parent)), exist_ok=True)
                os.rename(d_os, t_os)
            except OSError as exc:
                skipped_move_error += 1
                warnings.append({"path": dup_path, "reason": f"move_failed: {exc}"})
                continue

            record = {
                "run_id": run_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "group_id": act.get("group_id", ""),
                "sha256": expected_sha,
                "size": expected_size,
                "root": root,
                "no_default_protect": bool(plan.get("no_default_protect", False)),
                "keeper_path": keeper_path,
                "original_path": dup_path,
                "quarantine_path": str(target_path),
                "quarantine_root": q_root,
                "quarantine_run_dir": str(run_q_dir),
                "protected_roots": protected_roots,
            }
            mf.write(json.dumps(record) + "\n")
            mf.flush()
            os.fsync(mf.fileno())

            moved_count += 1
            moved_bytes += expected_size
            processed_bytes += expected_size

            now = time.monotonic()
            if not quiet and (now - last_progress >= 2.0 or idx == total_actions):
                elapsed = max(now - t_start, 0.001)
                mb_s = (processed_bytes / (1024 * 1024)) / elapsed
                pct = (idx / max(total_actions, 1)) * 100.0
                print(
                    f"[quarantine:EXECUTE] {idx:,}/{total_actions:,} processed ({pct:.1f}%) | "
                    f"moved {moved_count:,} ({format_bytes(moved_bytes)}, {mb_s:.1f} MB/s)"
                )
                last_progress = now

    summary = {
        "schema_version": 1,
        "executed": True,
        "run_id": run_id,
        "root": root,
        "quarantine_root": q_root,
        "quarantine_dir": str(run_q_dir),
        "manifest_jsonl": str(manifest_jsonl),
        "moved_count": moved_count,
        "moved_bytes": moved_bytes,
        "skipped_live_mismatch": skipped_live_mismatch,
        "skipped_move_error": skipped_move_error,
        "warnings": warnings,
    }
    atomic_write_json(manifest_summary, summary, indent=2)

    if not quiet:
        print(
            f"[quarantine:EXECUTE] Moved {moved_count:,} files ({format_bytes(moved_bytes)}) "
            f"to {run_q_dir}. Skipped mismatches: {skipped_live_mismatch}, move errors: {skipped_move_error}."
        )
        print(f"  Manifest:      {manifest_jsonl}")
        print(f'  Undo:          python scripts/dedupe_d_drive.py restore --manifest "{manifest_jsonl}" --execute')
        print(f'  Purge preview: python scripts/dedupe_d_drive.py purge --manifest "{manifest_jsonl}" --dry-run')
        print(
            f'  Purge delete:  python scripts/dedupe_d_drive.py purge --manifest "{manifest_jsonl}" '
            f'--confirm-delete {run_id}'
        )

    return summary


def load_manifest_records(manifest_path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with open(manifest_path, "r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            text = line.strip()
            if not text:
                continue
            try:
                rec = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Corrupt JSONL entry in {manifest_path}:{lineno}: {exc}") from exc
            if not isinstance(rec, dict):
                raise ValueError(f"Invalid manifest entry (expected JSON object) at {manifest_path}:{lineno}")
            records.append(rec)
    return records


def cleanup_empty_dirs(start_dir: Path, stop_at: Path) -> None:
    cur = Path(abs_path(str(start_dir)))
    stop_norm = norm_path(str(stop_at))
    while True:
        if norm_path(str(cur)) == stop_norm:
            break
        cur_os = win_long_path(str(cur))
        try:
            if os.path.isdir(cur_os) and not any(os.scandir(cur_os)):
                os.rmdir(cur_os)
                if cur.parent == cur:
                    break
                cur = cur.parent
            else:
                break
        except OSError:
            break


def _cleanup_quarantine_empty_dirs(q_path_str: str, rec: dict[str, Any]) -> None:
    q_norm = Path(abs_path(q_path_str))
    rec_q_root = rec.get("quarantine_root")
    q_root_path: Path | None = None
    if isinstance(rec_q_root, str) and rec_q_root.strip():
        candidate = Path(abs_path(rec_q_root))
        if is_under_dir(str(q_norm), str(candidate)) and candidate.parent != candidate:
            q_root_path = candidate
    if q_root_path is None:
        q_parts = [p for p in q_norm.parents if p.name.lower() == QUARANTINE_DIR_NAME.lower()]
        if q_parts and q_parts[0].parent != q_parts[0]:
            q_root_path = q_parts[0]
    if q_root_path is None:
        return

    cleanup_empty_dirs(q_norm.parent, q_root_path)
    q_root_os = win_long_path(str(q_root_path))
    try:
        if os.path.isdir(q_root_os):
            remaining = list(os.scandir(q_root_os))
            if len(remaining) == 1 and remaining[0].name.lower() == QUARANTINE_MARKER_FILE:
                os.unlink(win_long_path(str(q_root_path / remaining[0].name)))
                os.rmdir(q_root_os)
            elif not remaining:
                os.rmdir(q_root_os)
    except OSError:
        pass


def effective_protected_roots_for_record(
    rec: dict[str, Any],
    extra_protected: list[str] | None = None,
) -> list[str]:
    raw: list[str] = []
    rec_root = rec.get("root")
    root_base: str | None = abs_path(rec_root) if isinstance(rec_root, str) and rec_root.strip() else None
    if root_base is None:
        rec_q_root = rec.get("quarantine_root")
        if isinstance(rec_q_root, str) and rec_q_root.strip():
            root_base = str(Path(abs_path(rec_q_root)).parent)
        elif isinstance(rec.get("original_path"), str) and rec["original_path"].strip():
            drv = os.path.splitdrive(abs_path(rec["original_path"]))[0]
            root_base = (drv + os.sep) if drv else os.sep

    if root_base and not rec.get("no_default_protect", False):
        raw.extend(abs_path(os.path.join(root_base, sub)) for sub in DEFAULT_PROTECTED_SUBDIRS)

    rec_protected = rec.get("protected_roots")
    if isinstance(rec_protected, list):
        for p in rec_protected:
            if isinstance(p, str) and p.strip():
                raw.append(abs_path(p))

    if extra_protected:
        for p in extra_protected:
            stripped = p.strip()
            if not stripped:
                continue
            is_drive_or_abs = os.path.isabs(stripped) or (len(stripped) >= 2 and stripped[1] == ":")
            if is_drive_or_abs or not root_base:
                raw.append(abs_path(stripped))
            else:
                raw.append(abs_path(os.path.join(root_base, stripped)))

    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        key = norm_path(item)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def _unlink_with_readonly_retry(os_path: str, st: os.stat_result) -> None:
    try:
        os.unlink(os_path)
    except PermissionError:
        if os.name == "nt" or not (st.st_mode & stat.S_IWRITE):
            os.chmod(os_path, st.st_mode | stat.S_IWRITE)
            os.unlink(os_path)
        else:
            raise


def _validate_restore_record(
    rec: dict[str, Any],
    cloud_cache: dict[str, bool],
) -> tuple[str, str, str | None, int, str]:
    q_norm = abs_path(rec["quarantine_path"])
    orig_norm = abs_path(rec["original_path"])
    rec_run_id = str(rec.get("run_id", ""))
    expected_size = int(rec.get("size", 0))
    expected_sha = str(rec.get("sha256", ""))
    if expected_size <= 0:
        raise SafetyError(f"Manifest entry has invalid non-positive size ({expected_size}): {q_norm}")
    if not SHA256_RE.match(expected_sha):
        raise SafetyError(f"Manifest entry has invalid SHA-256 digest: {q_norm}")

    q_root_norm = _assert_quarantine_containment(q_norm, rec, rec_run_id)
    protected_roots = effective_protected_roots_for_record(rec)
    if is_protected_path(q_norm, protected_roots):
        raise SafetyError(f"Refusing to restore from protected path: {q_norm}")
    if is_cloud_sync_path(q_norm, marker_cache=cloud_cache) or is_cloud_sync_path(orig_norm, marker_cache=cloud_cache):
        raise SafetyError(f"Refusing to restore involving cloud-synced directory: {orig_norm}")
    if not same_volume(q_norm, orig_norm):
        raise SafetyError(f"Restore source and destination must be on the same volume: {q_norm} -> {orig_norm}")
    return q_norm, orig_norm, q_root_norm, expected_size, expected_sha


def run_restore(
    manifest_path: Path,
    execute: bool = False,
    filter_substr: str | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    records = load_manifest_records(manifest_path)
    cloud_cache: dict[str, bool] = {}
    for rec in records:
        _validate_restore_record(rec, cloud_cache)

    if filter_substr:
        low_filter = filter_substr.lower()
        records = [r for r in records if low_filter in r["original_path"].lower()]

    restored_count = 0
    restored_bytes = 0
    skipped = 0
    warnings: list[dict[str, str]] = []

    if not execute:
        restorable_count = 0
        missing_in_quarantine = 0
        blocked_by_existing = 0
        sample_paths: list[str] = []
        for rec in records:
            q_norm = abs_path(rec["quarantine_path"])
            orig_norm = abs_path(rec["original_path"])
            q_os = win_long_path(q_norm)
            orig_os = win_long_path(orig_norm)
            if not os.path.lexists(q_os):
                missing_in_quarantine += 1
            elif os.path.lexists(orig_os):
                blocked_by_existing += 1
            else:
                restorable_count += 1
                if len(sample_paths) < 20:
                    sample_paths.append(rec["original_path"])
        if not quiet:
            print(
                f"[restore:DRY-RUN] {restorable_count:,} / {len(records):,} files ready to restore from {manifest_path} "
                f"(missing in quarantine: {missing_in_quarantine:,}, blocked by existing file: {blocked_by_existing:,})"
            )
            for sp in sample_paths:
                print(f"  [dry-run] RESTORE {sp}")
            if restorable_count > len(sample_paths):
                print(f"  ... ({restorable_count - len(sample_paths)} more files)")
        return {
            "executed": False,
            "candidate_count": len(records),
            "restorable_count": restorable_count,
            "missing_in_quarantine": missing_in_quarantine,
            "blocked_by_existing": blocked_by_existing,
            "restored_count": 0,
            "restored_bytes": 0,
            "skipped": 0,
        }

    t_start = time.monotonic()
    last_progress = t_start
    total_records = len(records)

    for idx, rec in enumerate(records, start=1):
        q_norm, orig_norm, q_root_norm, expected_size, expected_sha = _validate_restore_record(rec, cloud_cache)
        q_os = win_long_path(q_norm)
        orig_os = win_long_path(orig_norm)

        if not os.path.lexists(q_os):
            skipped += 1
            warnings.append({"path": orig_norm, "reason": "quarantine_file_missing"})
            continue
        if (
            not os.path.isfile(q_os)
            or os.path.islink(q_os)
            or has_disallowed_win_attrs(q_norm)
            or has_reparse_or_system_ancestor(q_norm, stop_at=q_root_norm)
        ):
            skipped += 1
            warnings.append({"path": orig_norm, "reason": "quarantine_file_invalid_type_or_attrs"})
            continue
        if os.path.lexists(orig_os):
            skipped += 1
            warnings.append({"path": orig_norm, "reason": "original_path_already_exists"})
            continue
        orig_anc = _nearest_existing_ancestor(str(Path(orig_norm).parent))
        if orig_anc and has_reparse_or_system_ancestor(orig_anc):
            skipped += 1
            warnings.append({"path": orig_norm, "reason": "original_parent_reparse_or_system"})
            continue

        try:
            actual_sha = compute_full_sha256(q_norm, expected_size=expected_size)
        except OSError as exc:
            skipped += 1
            warnings.append({"path": orig_norm, "reason": f"quarantine_read_failed: {exc}"})
            continue

        if actual_sha != expected_sha:
            skipped += 1
            warnings.append({"path": orig_norm, "reason": "sha256_mismatch_in_quarantine"})
            continue

        try:
            os.makedirs(win_long_path(str(Path(orig_norm).parent)), exist_ok=True)
            os.rename(q_os, orig_os)
        except OSError as exc:
            skipped += 1
            warnings.append({"path": orig_norm, "reason": f"restore_move_failed: {exc}"})
            continue

        restored_count += 1
        restored_bytes += expected_size

        _cleanup_quarantine_empty_dirs(q_norm, rec)

        now = time.monotonic()
        if not quiet and (now - last_progress >= 2.0 or idx == total_records):
            pct = (idx / max(total_records, 1)) * 100.0
            print(
                f"[restore:EXECUTE] {idx:,}/{total_records:,} ({pct:.1f}%) | "
                f"restored {restored_count:,} ({format_bytes(restored_bytes)})"
            )
            last_progress = now

    if not quiet:
        print(
            f"[restore:EXECUTE] Restored {restored_count:,} files ({format_bytes(restored_bytes)}). "
            f"Skipped: {skipped}."
        )

    return {
        "executed": True,
        "restored_count": restored_count,
        "restored_bytes": restored_bytes,
        "skipped": skipped,
        "warnings": warnings,
    }


def _assert_quarantine_containment(q_norm: str, rec: dict[str, Any], expected_run_id: str) -> str | None:
    """Validate q_norm is strictly contained within quarantine (normalized & realpath)."""
    if (
        not expected_run_id
        or "/" in expected_run_id
        or "\\" in expected_run_id
        or expected_run_id in (".", "..")
    ):
        raise SafetyError(f"Invalid manifest run_id: {expected_run_id!r}")

    parent_parts_lower = [part.lower() for part in Path(q_norm).parent.parts]
    if expected_run_id.lower() not in parent_parts_lower:
        raise SafetyError(f"Refusing to operate on path not inside run directory '{expected_run_id}': {q_norm}")

    rec_q_root = rec.get("quarantine_root")
    rec_q_run_dir = rec.get("quarantine_run_dir")

    if isinstance(rec_q_root, str) and rec_q_root.strip():
        q_root_norm = abs_path(rec_q_root)
        if Path(q_root_norm).parent == Path(q_root_norm):
            raise SafetyError(f"Refusing operation with filesystem root as quarantine_root: {q_root_norm}")
        if os.path.lexists(win_long_path(q_root_norm)):
            if os.path.islink(win_long_path(q_root_norm)) or has_disallowed_win_attrs(q_root_norm):
                raise SafetyError(f"Quarantine root has disallowed attributes or is a reparse point: {q_root_norm}")
        if not is_under_dir(q_norm, q_root_norm) or norm_path(q_norm) == norm_path(q_root_norm):
            raise SafetyError(f"Refusing operation on path outside quarantine_root ({q_root_norm}): {q_norm}")
        if isinstance(rec_q_run_dir, str) and rec_q_run_dir.strip():
            run_dir_norm = abs_path(rec_q_run_dir)
            if Path(run_dir_norm).name.lower() != expected_run_id.lower():
                raise SafetyError(f"Quarantine run dir does not match run_id ({expected_run_id}): {run_dir_norm}")
            if not is_under_dir(q_norm, run_dir_norm) or norm_path(q_norm) == norm_path(run_dir_norm):
                raise SafetyError(f"Refusing operation on path outside quarantine run dir ({run_dir_norm}): {q_norm}")
            try:
                if not is_under_dir(resolve_realpath(run_dir_norm), resolve_realpath(q_root_norm)):
                    raise SafetyError(f"Resolved run dir escapes quarantine_root ({q_root_norm}): {run_dir_norm}")
            except OSError as exc:
                raise SafetyError(f"Cannot resolve quarantine run dir ({run_dir_norm}): {exc}") from exc
        if os.path.lexists(win_long_path(q_norm)):
            try:
                real_q = resolve_realpath(q_norm)
                real_q_root = resolve_realpath(q_root_norm)
            except OSError as exc:
                raise SafetyError(f"Cannot resolve quarantine path ({q_norm}): {exc}") from exc
            if not is_under_dir(real_q, real_q_root):
                raise SafetyError(f"Resolved path escapes quarantine_root ({real_q_root}): {real_q}")
        return q_root_norm

    # Legacy manifest without recorded quarantine_root: enforce normalized _DUPLICATES_QUARANTINE parent
    if QUARANTINE_DIR_NAME.lower() not in parent_parts_lower:
        raise SafetyError(f"Refusing operation on path outside {QUARANTINE_DIR_NAME}: {q_norm}")
    if os.path.lexists(win_long_path(q_norm)):
        try:
            real_q = resolve_realpath(q_norm)
        except OSError as exc:
            raise SafetyError(f"Cannot resolve quarantine path ({q_norm}): {exc}") from exc
        real_parent_parts = [part.lower() for part in Path(real_q).parent.parts]
        if QUARANTINE_DIR_NAME.lower() not in real_parent_parts:
            raise SafetyError(f"Resolved path escapes {QUARANTINE_DIR_NAME}: {real_q}")
    return None


def run_purge(
    manifest_path: Path,
    confirm_delete: str | None = None,
    verify_keepers_hash: bool = True,
    dry_run: bool = False,
    extra_protected: list[str] | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    if not verify_keepers_hash:
        raise SafetyError("Bypassing live SHA-256 verification during purge is disabled for safety.")

    records = load_manifest_records(manifest_path)
    if not records:
        return {
            "executed": not dry_run,
            "deleted_count": 0,
            "deleted_bytes": 0,
            "refused_count": 0,
            "warnings": [],
        }

    run_ids = {r["run_id"] for r in records}
    if len(run_ids) != 1:
        raise SafetyError(f"Expected single run_id in manifest, found: {sorted(run_ids)}")
    expected_run_id = next(iter(run_ids))
    if not dry_run and confirm_delete != expected_run_id:
        raise SafetyError(
            f"--confirm-delete '{confirm_delete}' does not match manifest run_id '{expected_run_id}'. Zero files deleted."
        )
    if dry_run and confirm_delete is not None and confirm_delete != expected_run_id:
        raise SafetyError(
            f"--confirm-delete '{confirm_delete}' does not match manifest run_id '{expected_run_id}'."
        )

    purge_log = manifest_path.with_name(f"purge_log_{expected_run_id}.jsonl")
    live_keeper_hashes: dict[tuple[str, int, int, int], str] = {}
    cloud_cache: dict[str, bool] = {}
    deleted_count = 0
    deleted_bytes = 0
    would_delete_count = 0
    would_delete_bytes = 0
    refused_count = 0
    warnings: list[dict[str, str]] = []
    t_start = time.monotonic()
    last_progress = t_start
    total_records = len(records)

    plog = None if dry_run else open(purge_log, "a", encoding="utf-8")
    try:
        for idx, rec in enumerate(records, start=1):
            q_norm = abs_path(rec["quarantine_path"])
            keeper_norm = abs_path(rec["keeper_path"])
            expected_size = int(rec.get("size", 0))
            expected_sha = str(rec.get("sha256", ""))
            if expected_size <= 0:
                raise SafetyError(f"Manifest entry has invalid non-positive size ({expected_size}): {q_norm}")
            if not SHA256_RE.match(expected_sha):
                raise SafetyError(f"Manifest entry has invalid SHA-256 digest: {q_norm}")

            # Hard safety invariants (raise SafetyError on violation)
            q_root_norm = _assert_quarantine_containment(q_norm, rec, expected_run_id)
            protected_roots = effective_protected_roots_for_record(rec, extra_protected=extra_protected)
            if is_protected_path(q_norm, protected_roots):
                raise SafetyError(f"Refusing to purge protected path: {q_norm}")
            if is_cloud_sync_path(q_norm, marker_cache=cloud_cache):
                raise SafetyError(f"Refusing to purge path inside a cloud-synced directory: {q_norm}")
            if norm_path(q_norm) == norm_path(keeper_norm):
                raise SafetyError(f"Refusing to purge path identical to keeper: {q_norm}")

            q_os = win_long_path(q_norm)
            k_os = win_long_path(keeper_norm)

            if not os.path.lexists(q_os):
                refused_count += 1
                warnings.append({"path": q_norm, "reason": "already_missing"})
                continue

            # Verify quarantined file itself before deleting
            try:
                if (
                    not os.path.isfile(q_os)
                    or os.path.islink(q_os)
                    or has_disallowed_win_attrs(q_norm)
                    or has_reparse_or_system_ancestor(q_norm, stop_at=q_root_norm)
                ):
                    raise OSError("Quarantine target is not a regular file or has disallowed attributes")
                q_stat = os.stat(q_os, follow_symlinks=False)
                if int(q_stat.st_size) != expected_size:
                    raise OSError(f"Quarantine file size mismatch ({q_stat.st_size} != {expected_size})")
            except OSError as exc:
                refused_count += 1
                warnings.append({"path": q_norm, "reason": f"quarantine_verification_failed: {exc}"})
                continue

            # Verify keeper still exists outside quarantine with matching size & live full SHA-256
            try:
                if path_contains_dir_name(keeper_norm, QUARANTINE_DIR_NAME):
                    raise OSError("Keeper is inside quarantine")
                if q_root_norm and (
                    is_under_dir(keeper_norm, q_root_norm)
                    or is_under_dir(resolve_realpath(keeper_norm), resolve_realpath(q_root_norm))
                ):
                    raise OSError("Keeper is inside quarantine_root")
                if is_cloud_sync_path(keeper_norm, marker_cache=cloud_cache):
                    raise OSError("Keeper is inside a cloud-synced directory")
                if (
                    not os.path.isfile(k_os)
                    or os.path.islink(k_os)
                    or has_disallowed_win_attrs(keeper_norm)
                    or has_reparse_or_system_ancestor(keeper_norm)
                ):
                    raise OSError("Keeper missing, symlink, reparse point, cloud placeholder, or system file")
                if os.path.samefile(k_os, q_os):
                    raise OSError("Keeper and quarantine path refer to same file (hardlink/samefile)")
                k_stat = os.stat(k_os, follow_symlinks=False)
                if int(k_stat.st_size) != expected_size:
                    raise OSError(f"Keeper size mismatch ({k_stat.st_size} != {expected_size})")
                k_cache_key = (
                    norm_path(keeper_norm),
                    int(k_stat.st_size),
                    int(k_stat.st_mtime_ns),
                    int(k_stat.st_ino),
                )
                k_sha = live_keeper_hashes.get(k_cache_key)
                if k_sha is None:
                    k_sha = compute_full_sha256(keeper_norm, expected_size=expected_size)
                    live_keeper_hashes[k_cache_key] = k_sha
                if k_sha != expected_sha:
                    raise OSError("Keeper SHA-256 mismatch")
                q_sha = compute_full_sha256(q_norm, expected_size=expected_size)
                if q_sha != expected_sha:
                    raise OSError("Quarantine file SHA-256 mismatch")
            except OSError as exc:
                refused_count += 1
                warnings.append({"path": q_norm, "reason": f"keeper_verification_failed: {exc}"})
                continue

            if dry_run:
                would_delete_count += 1
                would_delete_bytes += expected_size
            else:
                try:
                    _unlink_with_readonly_retry(q_os, q_stat)
                except OSError as exc:
                    refused_count += 1
                    warnings.append({"path": q_norm, "reason": f"unlink_failed: {exc}"})
                    continue

                assert plog is not None
                plog.write(
                    json.dumps(
                        {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "run_id": expected_run_id,
                            "deleted_quarantine_path": q_norm,
                            "verified_keeper_path": keeper_norm,
                            "size": expected_size,
                            "sha256": expected_sha,
                        }
                    )
                    + "\n"
                )
                plog.flush()
                os.fsync(plog.fileno())
                deleted_count += 1
                deleted_bytes += expected_size

                _cleanup_quarantine_empty_dirs(q_norm, rec)

            now = time.monotonic()
            if not quiet and (now - last_progress >= 2.0 or idx == total_records):
                pct = (idx / max(total_records, 1)) * 100.0
                mode_tag = "DRY-RUN" if dry_run else "EXECUTE"
                done_cnt = would_delete_count if dry_run else deleted_count
                done_bytes = would_delete_bytes if dry_run else deleted_bytes
                print(
                    f"[purge:{mode_tag}] {idx:,}/{total_records:,} ({pct:.1f}%) | "
                    f"verified={done_cnt:,} ({format_bytes(done_bytes)}), refused={refused_count:,}"
                )
                last_progress = now
    finally:
        if plog is not None:
            plog.close()

    if not quiet:
        if dry_run:
            print(
                f"[purge:DRY-RUN] {would_delete_count:,} quarantined files verified safe to delete "
                f"({format_bytes(would_delete_bytes)}). Refused/Skipped: {refused_count}. Zero files deleted."
            )
        else:
            print(
                f"[purge] Permanently deleted {deleted_count:,} quarantined files "
                f"({format_bytes(deleted_bytes)} reclaimed). Refused/Skipped: {refused_count}."
            )

    result: dict[str, Any] = {
        "executed": not dry_run,
        "deleted_count": deleted_count,
        "deleted_bytes": deleted_bytes,
        "refused_count": refused_count,
        "warnings": warnings,
    }
    if dry_run:
        result["would_delete_count"] = would_delete_count
        result["would_delete_bytes"] = would_delete_bytes
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Safe cryptographic duplicate finder & quarantine tool for D:\\.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Read-only scan of root drive/directory")
    p_scan.add_argument("--root", default="D:\\", help="Root path to scan (default: D:\\)")
    p_scan.add_argument(
        "--protect",
        action="append",
        help="Additional protected keep-only directory (repeatable; relative paths resolve under --root; added to defaults)",
    )
    p_scan.add_argument(
        "--no-default-protect",
        action="store_true",
        help="Disable automatic protection of default folders (Grad Video, graduationFootage)",
    )
    p_scan.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR), help="Directory on C:\\ for reports")
    p_scan.add_argument("--no-cache", action="store_true", help="Disable scan hash cache")

    p_choose = sub.add_parser("choose", help="Choose keeper folders per Folder Overlap Group")
    p_choose.add_argument("--scan", help="Path to scan_report.json (default: latest in report dir)")
    p_choose.add_argument("--out", help="Output path for action_plan.json")
    p_choose.add_argument("--resume", action="store_true", help="Resume an incomplete action_plan.json")
    p_choose.add_argument("--auto-default", action="store_true", help="Accept recommended defaults without prompting")
    p_choose.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR), help="Report directory")

    p_quar = sub.add_parser("quarantine", help="Quarantine approved duplicates (dry-run by default)")
    p_quar.add_argument("--plan", required=True, help="Path to action_plan.json")
    p_quar.add_argument("--quarantine-root", help="Override quarantine folder (must be on same volume)")
    p_quar.add_argument("--protect", action="append", help="Additional protected keep-only directory to enforce")
    p_quar.add_argument("--execute", action="store_true", help="Actually move duplicates to quarantine")
    p_quar.add_argument("--byte-compare", action="store_true", help="Also run chunk-by-chunk byte compare")

    p_rest = sub.add_parser("restore", help="Restore quarantined files back to original paths")
    p_rest.add_argument("--manifest", required=True, help="Path to quarantine_manifest_*.jsonl")
    p_rest.add_argument("--execute", action="store_true", help="Actually move files back")
    p_rest.add_argument("--filter", dest="filter_substr", help="Only restore paths containing substring")

    p_purge = sub.add_parser("purge", help="Permanently delete quarantined files after keeper verification")
    p_purge.add_argument("--manifest", required=True, help="Path to quarantine_manifest_*.jsonl")
    p_purge.add_argument(
        "--confirm-delete",
        help="Must match the manifest run_id (required unless --dry-run is set)",
    )
    p_purge.add_argument("--dry-run", action="store_true", help="Verify keepers and preview deletions without deleting")
    p_purge.add_argument("--protect", action="append", help="Additional protected keep-only directory to enforce")
    p_purge.add_argument(
        "--verify-keepers-hash",
        action="store_true",
        default=True,
        help="Re-hash keepers and quarantined files live before deleting (always enabled)",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "scan":
            protected = resolve_protected_roots(
                args.root,
                args.protect,
                no_default_protect=args.no_default_protect,
            )
            run_scan(
                root=args.root,
                protected_roots=protected,
                report_dir=Path(args.report_dir),
                use_cache=not args.no_cache,
                no_default_protect=args.no_default_protect,
            )
            return 0

        if args.command == "choose":
            scan_path = Path(args.scan) if args.scan else find_latest_scan_report(Path(args.report_dir))
            out_path = Path(args.out) if args.out else scan_path.with_name("action_plan.json")
            plan = run_choose(
                scan_path=scan_path,
                out_path=out_path,
                resume=args.resume,
                auto_default=args.auto_default,
            )
            print(
                f"[choose] Saved {out_path} | {plan['summary']['total_actions']:,} files queued "
                f"({format_bytes(plan['summary']['total_recoverable_bytes'])})"
            )
            return 0

        if args.command == "quarantine":
            run_quarantine(
                plan_path=Path(args.plan),
                quarantine_root=args.quarantine_root,
                execute=args.execute,
                byte_compare=args.byte_compare,
                extra_protected=args.protect,
            )
            return 0

        if args.command == "restore":
            run_restore(
                manifest_path=Path(args.manifest),
                execute=args.execute,
                filter_substr=args.filter_substr,
            )
            return 0

        if args.command == "purge":
            if not args.dry_run and not args.confirm_delete:
                raise SafetyError("--confirm-delete <run_id> is required unless --dry-run is specified.")
            run_purge(
                manifest_path=Path(args.manifest),
                confirm_delete=args.confirm_delete,
                verify_keepers_hash=True,
                dry_run=args.dry_run,
                extra_protected=args.protect,
            )
            return 0

    except SafetyError as exc:
        print(f"SAFETY ABORT: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
