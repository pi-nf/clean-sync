"""
Checksum Verification Receipts & CSV Export for Clean Sync.

Writes immutable per-offload CSV audit manifests containing source details,
file sizes, local backup paths + MD5 checksums, and Google Drive IDs + MD5s.
"""

from __future__ import annotations

import csv
import datetime
import os
import re
from typing import Any, Dict, List, Optional

try:
    from .app_paths import get_data_dir
    from .camera_routing import sanitize_route_segment
    from .database import clean_path, is_path_within
except ImportError:
    from app_paths import get_data_dir
    from camera_routing import sanitize_route_segment
    from database import clean_path, is_path_within


RECEIPT_COLUMNS = [
    "timestamp",
    "action",
    "source_label",
    "source_path",
    "filename",
    "rel_path",
    "file_size",
    "local_path",
    "local_md5",
    "gdrive_id",
    "gdrive_md5",
    "status",
    "notes",
]

_SAFE_RECEIPT_RE = re.compile(r"^[A-Za-z0-9._-]+\.csv$")


def get_receipts_dir() -> str:
    """Return (and ensure) the Clean Sync CSV receipts folder inside the data dir."""
    rdir = os.path.join(get_data_dir(), "receipts")
    os.makedirs(rdir, exist_ok=True)
    return rdir


def _build_unique_receipt_filename(directory: str, base_stem: str) -> str:
    candidate = f"{base_stem}.csv"
    idx = 1
    while os.path.exists(os.path.join(directory, candidate)):
        candidate = f"{base_stem}_{idx}.csv"
        idx += 1
    return candidate


def _write_csv_file(path: str, rows: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=RECEIPT_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row.get(col, "") for col in RECEIPT_COLUMNS})
    os.replace(tmp_path, path)


def write_verification_receipt(
    action: str,
    source_path: str,
    source_label: str,
    records: List[Dict[str, Any]],
    extra_local_dir: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Persist a CSV verification manifest for completed file operations.

    Returns receipt metadata dict or ``None`` if ``records`` is empty.
    """
    if not records:
        return None

    now = datetime.datetime.now(datetime.timezone.utc)
    iso_stamp = now.isoformat().replace("+00:00", "Z")
    file_stamp = now.strftime("%Y%m%d_%H%M%SZ")

    safe_action = sanitize_route_segment(action) or "offload"
    safe_label = sanitize_route_segment(source_label) or "source"
    receipts_dir = get_receipts_dir()
    stem = f"{file_stamp}_{safe_action}_{safe_label}"
    filename = _build_unique_receipt_filename(receipts_dir, stem)
    primary_path = os.path.join(receipts_dir, filename)

    normalized_rows: List[Dict[str, Any]] = []
    total_bytes = 0
    for rec in records:
        try:
            sz = int(rec.get("file_size") or 0)
        except (TypeError, ValueError):
            sz = 0
        total_bytes += max(0, sz)
        normalized_rows.append({
            "timestamp": rec.get("timestamp") or iso_stamp,
            "action": rec.get("action") or action,
            "source_label": rec.get("source_label") or source_label,
            "source_path": rec.get("source_path") or source_path,
            "filename": rec.get("filename") or "",
            "rel_path": rec.get("rel_path") or "",
            "file_size": sz,
            "local_path": rec.get("local_path") or "",
            "local_md5": rec.get("local_md5") or "",
            "gdrive_id": rec.get("gdrive_id") or "",
            "gdrive_md5": rec.get("gdrive_md5") or "",
            "status": rec.get("status") or "",
            "notes": rec.get("notes") or "",
        })

    _write_csv_file(primary_path, normalized_rows)

    mirror_path: Optional[str] = None
    cleaned_extra = clean_path(extra_local_dir)
    if cleaned_extra and os.path.isdir(cleaned_extra):
        try:
            mirror_dir = os.path.join(cleaned_extra, "CleanSync_Receipts")
            candidate_mirror = os.path.join(mirror_dir, filename)
            _write_csv_file(candidate_mirror, normalized_rows)
            mirror_path = candidate_mirror
        except OSError:
            mirror_path = None

    return {
        "filename": filename,
        "path": primary_path,
        "mirror_path": mirror_path,
        "action": action,
        "source_label": source_label,
        "row_count": len(normalized_rows),
        "total_bytes": total_bytes,
        "created_at": iso_stamp,
    }


def list_receipts(limit: int = 50) -> List[Dict[str, Any]]:
    """List saved verification receipt CSVs newest-first."""
    receipts_dir = get_receipts_dir()
    if not os.path.isdir(receipts_dir):
        return []

    items: List[Dict[str, Any]] = []
    for fname in os.listdir(receipts_dir):
        if not fname.lower().endswith(".csv"):
            continue
        full = os.path.join(receipts_dir, fname)
        if not os.path.isfile(full):
            continue
        try:
            st = os.stat(full)
        except OSError:
            continue

        row_count = 0
        action = ""
        source_label = ""
        created_at = datetime.datetime.fromtimestamp(
            st.st_mtime, tz=datetime.timezone.utc
        ).isoformat().replace("+00:00", "Z")
        try:
            with open(full, "r", encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    if row_count == 0:
                        action = row.get("action") or ""
                        source_label = row.get("source_label") or ""
                        if row.get("timestamp"):
                            created_at = row["timestamp"]
                    row_count += 1
        except OSError:
            pass

        items.append({
            "filename": fname,
            "size_bytes": st.st_size,
            "created_at": created_at,
            "row_count": row_count,
            "action": action,
            "source_label": source_label,
            "_mtime": st.st_mtime,
        })

    items.sort(key=lambda r: (r["_mtime"], r["filename"]), reverse=True)
    for item in items:
        item.pop("_mtime", None)
    return items[: max(1, int(limit))]


def resolve_receipt_path(filename: str) -> str:
    """Validate and resolve a receipt CSV filename inside ``get_receipts_dir()``."""
    raw = (filename or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw or not _SAFE_RECEIPT_RE.match(raw):
        raise ValueError("Invalid verification receipt filename.")
    receipts_dir = get_receipts_dir()
    full = os.path.abspath(os.path.join(receipts_dir, raw))
    if not is_path_within(full, receipts_dir):
        raise ValueError("Receipt path escapes receipts directory.")
    if not os.path.isfile(full):
        raise FileNotFoundError(f"Receipt not found: {raw}")
    return full
