"""
Per-Camera & Source Routing Rules for Clean Sync.

Resolves a sanitized, filesystem- and Google-Drive-safe camera/source folder name
so simultaneous multi-source dumps stay neatly isolated locally and in Google Drive
when ``per_camera_routing`` is enabled.
"""

from __future__ import annotations

import os
import re
from typing import Optional

try:
    from .database import clean_path, get_setting
    from .volume_detector import get_drive_info
except ImportError:
    from database import clean_path, get_setting
    from volume_detector import get_drive_info


_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *{f"COM{i}" for i in range(1, 10)},
    *{f"LPT{i}" for i in range(1, 10)},
}

_GENERIC_LABELS = {
    "",
    "external card",
    "removable disk",
    "local disk",
    "drive",
    "usb drive",
    "sd card",
}


def sanitize_route_segment(name: Optional[str]) -> str:
    """Return a single filesystem-safe folder name, or ``''`` if empty/unsafe."""
    if not name:
        return ""
    # Remove control characters and Windows forbidden filename chars
    cleaned = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", str(name)).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = cleaned.strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        return ""
    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned[:64].strip(" .")


def _detect_camera_brand_folder(card_path: str) -> str:
    """Inspect card directory markers (DJI/Sony/Canon/Fuji/Nikon) when volume label is absent."""
    try:
        dcim_dir = os.path.join(card_path, "DCIM")
        if os.path.isdir(dcim_dir):
            entries = [e.upper() for e in os.listdir(dcim_dir)]
            if any(e.startswith("DJI") for e in entries):
                return "DJI_Camera"
            if any("CANON" in e for e in entries):
                return "Canon_Camera"
            if any("FUJI" in e for e in entries):
                return "Fujifilm_Camera"
            if any("NIKON" in e or e.startswith("NCFL") for e in entries):
                return "Nikon_Camera"
        if os.path.isdir(os.path.join(card_path, "PRIVATE", "M4ROOT")):
            return "Sony_Camera"
    except OSError:
        pass
    return ""


def _is_meaningful_label(raw: Optional[str], drive_letter: Optional[str] = None) -> bool:
    if not raw:
        return False
    low = raw.strip().rstrip("\\/:").lower()
    if low in _GENERIC_LABELS:
        return False
    if drive_letter and low == drive_letter.lower():
        return False
    if re.fullmatch(r"[a-z]", low):
        return False
    return True


def resolve_camera_route_name(card_path: str, explicit_label: Optional[str] = None) -> str:
    """
    Determine a deterministic, safe subfolder name for ``card_path``.

    Order of precedence:
    1. Meaningful ``explicit_label`` (if supplied and not generic).
    2. Removable/fixed drive volume label (e.g. ``OsmoNano``).
    3. Camera brand signature inside ``DCIM`` / ``PRIVATE/M4ROOT``.
    4. Folder basename for non-root directories, else ``Drive_<LETTER>`` or ``Camera``.
    """
    cleaned_path = clean_path(card_path)
    drive_match = re.match(r"^([a-zA-Z]):(?:[\\/]?)$", cleaned_path or "")
    drive_letter = drive_match.group(1).upper() if drive_match else None

    if _is_meaningful_label(explicit_label, drive_letter=drive_letter):
        seg = sanitize_route_segment(explicit_label)
        if seg:
            return seg

    if cleaned_path:
        try:
            dinfo = get_drive_info(cleaned_path)
            if dinfo:
                lbl = dinfo.get("label")
                if _is_meaningful_label(lbl, drive_letter=drive_letter):
                    seg = sanitize_route_segment(lbl)
                    if seg:
                        return seg
        except Exception:
            pass

        if os.path.isdir(cleaned_path):
            detected = _detect_camera_brand_folder(cleaned_path)
            if detected:
                return detected

        # Subfolder (e.g. staging folder D:\QuickDump -> QuickDump)
        if not drive_letter:
            base = os.path.basename(cleaned_path.rstrip("\\/"))
            seg = sanitize_route_segment(base)
            if seg:
                return seg

    if drive_letter:
        return f"Drive_{drive_letter}"

    return "Camera"


def is_per_camera_routing_enabled() -> bool:
    """Return True when user settings enable per-camera subfolder routing."""
    return (get_setting("per_camera_routing", "false") or "false").strip().lower() == "true"
