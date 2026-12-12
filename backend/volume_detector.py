import os
import sys
import time
import threading
from collections import deque
import psutil
from typing import List, Dict, Any, Optional, Callable

try:
    from .database import (
        get_local_backup_paths,
        get_setting,
        paths_overlap,
        is_path_within,
        clean_path,
        normalize_abs_key,
        resolve_real_path,
        is_system_drive_root,
        _contains_mock_marker,
        _is_demo_mode_active,
    )
except ImportError:
    from database import (
        get_local_backup_paths,
        get_setting,
        paths_overlap,
        is_path_within,
        clean_path,
        normalize_abs_key,
        resolve_real_path,
        is_system_drive_root,
        _contains_mock_marker,
        _is_demo_mode_active,
    )

DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3
_EXTERNAL_BUS_TYPES = frozenset({4, 7, 12, 13})  # 1394, USB, SD, MMC
_BUS_TYPE_NVME = 17
_GENERIC_HARDWARE_LABELS = frozenset({
    "generic storage device",
    "storage device",
    "mass storage device",
    "usb disk",
    "usb flash disk",
    "usb mass storage device",
})
_CAMERA_MEDIA_EXTS = {
    ".CR3", ".CR2", ".CRW", ".ARW", ".SR2", ".NEF", ".NRW", ".RAF", ".DNG",
    ".ORF", ".RW2", ".PEF", ".SRW",
    ".MP4", ".MOV", ".MTS", ".M2TS", ".MXF", ".M4V", ".MKV", ".AVI",
    ".INSV", ".360", ".BRAW", ".CRM",
    ".WAV", ".MP3", ".M4A", ".AAC", ".FLAC",
    ".JPG", ".JPEG", ".HIF", ".HEIF", ".HEIC", ".PNG", ".TIF", ".TIFF", ".WEBP",
}
_SKIP_SCAN_SUBDIRS = {
    "SYSTEM VOLUME INFORMATION",
    "LOST+FOUND",
    "RECYCLER",
    "$RECYCLE.BIN",
    "MISC",
}


def is_system_drive(path: str) -> bool:
    """Returns True if path (logically or via realpath/SUBST/junction) is the Windows system drive root."""
    if not path:
        return False
    cp = clean_path(path)
    if not cp:
        return False
    sys_drive = clean_path(os.environ.get("SystemDrive", "C:") + "\\")
    sys_real = resolve_real_path(sys_drive)
    cp_real = resolve_real_path(cp)
    return (
        normalize_abs_key(cp) == normalize_abs_key(sys_drive)
        or normalize_abs_key(cp_real) == normalize_abs_key(sys_real)
    )


def _drive_root(path: str) -> str:
    """Returns the normalized filesystem drive/mount root (preserving NTFS folder mountpoints) for Win32 volume APIs."""
    if not path:
        return ""
    if sys.platform == "win32":
        abs_p = os.path.normpath(os.path.abspath(path))
        drive, tail = os.path.splitdrive(abs_p)
        if drive and (not tail or tail == "\\"):
            return drive + "\\"
        return abs_p.rstrip("\\") + "\\"
    return path if path.endswith(("/", "\\")) else path + os.sep


def _query_windows_storage_device(mountpoint: str) -> Optional[Dict[str, Any]]:
    """
    Query Win32 storage descriptor and hotplug metadata for a mounted Windows drive
    without opening volume read/write access (dwDesiredAccess=0), so non-admin users
    can inspect USB/SD/Thunderbolt readers without blocking Safe Eject.
    """
    if sys.platform != "win32" or not mountpoint:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        abs_mp = os.path.normpath(os.path.abspath(mountpoint))
        drive, tail = os.path.splitdrive(abs_mp)
        if not drive or (tail and tail != "\\"):
            return None

        FILE_SHARE_READ = 0x00000001
        FILE_SHARE_WRITE = 0x00000002
        OPEN_EXISTING = 3
        IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
        IOCTL_STORAGE_GET_HOTPLUG_INFO = 0x002D0C14
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        class _STORAGE_PROPERTY_QUERY(ctypes.Structure):
            _fields_ = [
                ("PropertyId", ctypes.c_uint32),
                ("QueryType", ctypes.c_uint32),
                ("AdditionalParameters", ctypes.c_byte * 1),
            ]

        class _STORAGE_DEVICE_DESCRIPTOR(ctypes.Structure):
            _fields_ = [
                ("Version", ctypes.c_uint32),
                ("Size", ctypes.c_uint32),
                ("DeviceType", ctypes.c_ubyte),
                ("DeviceTypeModifier", ctypes.c_ubyte),
                ("RemovableMedia", ctypes.c_ubyte),
                ("CommandQueueing", ctypes.c_ubyte),
                ("VendorIdOffset", ctypes.c_uint32),
                ("ProductIdOffset", ctypes.c_uint32),
                ("ProductRevisionOffset", ctypes.c_uint32),
                ("SerialNumberOffset", ctypes.c_uint32),
                ("BusType", ctypes.c_uint32),
                ("RawPropertiesLength", ctypes.c_uint32),
                ("RawDeviceProperties", ctypes.c_ubyte * 1),
            ]

        class _STORAGE_HOTPLUG_INFO(ctypes.Structure):
            _fields_ = [
                ("Size", ctypes.c_uint32),
                ("MediaRemovable", ctypes.c_ubyte),
                ("MediaHotplug", ctypes.c_ubyte),
                ("DeviceHotplug", ctypes.c_ubyte),
                ("WriteCacheEnableOverride", ctypes.c_ubyte),
            ]

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateFileW.restype = ctypes.c_void_p
        dev_path = rf"\\.\{drive}"
        handle = kernel32.CreateFileW(
            ctypes.c_wchar_p(dev_path),
            0,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if not handle or handle == INVALID_HANDLE_VALUE:
            return None

        try:
            query = _STORAGE_PROPERTY_QUERY(0, 0)
            buf = ctypes.create_string_buffer(1024)
            bytes_ret = wintypes.DWORD(0)
            prop_ok = bool(
                kernel32.DeviceIoControl(
                    ctypes.c_void_p(handle),
                    IOCTL_STORAGE_QUERY_PROPERTY,
                    ctypes.byref(query),
                    ctypes.sizeof(query),
                    buf,
                    len(buf),
                    ctypes.byref(bytes_ret),
                    None,
                )
            )

            bus_type: Optional[int] = None
            removable_media = False
            vendor = ""
            product = ""
            if prop_ok:
                desc = _STORAGE_DEVICE_DESCRIPTOR.from_buffer(buf)
                raw = buf.raw

                def _read_ascii(offset: int) -> str:
                    if 0 < offset < len(raw):
                        end = raw.find(b"\x00", offset)
                        slice_bytes = raw[offset:end] if end != -1 else raw[offset:]
                        return slice_bytes.decode("ascii", "ignore").strip()
                    return ""

                bus_type = int(desc.BusType)
                removable_media = bool(desc.RemovableMedia)
                vendor = _read_ascii(int(desc.VendorIdOffset))
                product = _read_ascii(int(desc.ProductIdOffset))

            hotplug = _STORAGE_HOTPLUG_INFO()
            hp_ret = wintypes.DWORD(0)
            hp_ok = bool(
                kernel32.DeviceIoControl(
                    ctypes.c_void_p(handle),
                    IOCTL_STORAGE_GET_HOTPLUG_INFO,
                    None,
                    0,
                    ctypes.byref(hotplug),
                    ctypes.sizeof(hotplug),
                    ctypes.byref(hp_ret),
                    None,
                )
            )

            if not prop_ok and not hp_ok:
                return None

            return {
                "bus_type": bus_type,
                "removable_media": removable_media,
                "vendor": vendor,
                "product": product,
                "media_removable": bool(hotplug.MediaRemovable) if hp_ok else False,
                "media_hotplug": bool(hotplug.MediaHotplug) if hp_ok else False,
                "device_hotplug": bool(hotplug.DeviceHotplug) if hp_ok else False,
            }
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:
        return None


def _is_external_storage_descriptor(desc: Optional[Dict[str, Any]]) -> bool:
    """Return True if a Windows storage descriptor identifies an external/removable device."""
    if not desc:
        return False
    if desc.get("removable_media"):
        return True
    if desc.get("bus_type") in _EXTERNAL_BUS_TYPES:
        return True
    if desc.get("media_removable") or desc.get("media_hotplug"):
        return True
    if desc.get("bus_type") == _BUS_TYPE_NVME and desc.get("device_hotplug"):
        return True
    return False


def _format_hardware_label(vendor: str, product: str) -> str:
    """Format a non-generic hardware display label from USB vendor and product strings."""
    v = (vendor or "").strip()
    p = (product or "").strip()
    if v and p:
        combined = p if p.lower().startswith(v.lower()) else f"{v} {p}"
    else:
        combined = p or v
    combined_lower = " ".join(combined.lower().split())
    if not combined_lower or combined_lower in _GENERIC_HARDWARE_LABELS:
        return ""
    if combined_lower.startswith("generic ") and combined_lower.endswith("device"):
        return ""
    return " ".join(combined.split())


def is_removable_drive(mountpoint: str, opts: str = "") -> bool:
    """Check whether a drive is removable or an external bus/hotplug storage device."""
    if sys.platform == "win32":
        try:
            if is_system_drive(mountpoint):
                return False
            import ctypes
            root = _drive_root(mountpoint)
            drive_type = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
            if drive_type == DRIVE_REMOVABLE:
                return True
            if drive_type == DRIVE_FIXED:
                return _is_external_storage_descriptor(_query_windows_storage_device(mountpoint))
            return False
        except Exception:
            return "removable" in opts.lower()
    return "removable" in opts.lower()


def get_volume_label(mountpoint: str) -> str:
    """Attempt to get drive label on Windows or POSIX, falling back to hardware name for drive roots."""
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            volume_name_buf = ctypes.create_unicode_buffer(1024)
            fs_name_buf = ctypes.create_unicode_buffer(1024)
            path = _drive_root(mountpoint)
            res = kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(path),
                volume_name_buf,
                ctypes.sizeof(volume_name_buf),
                None,
                None,
                None,
                fs_name_buf,
                ctypes.sizeof(fs_name_buf),
            )
            if res and volume_name_buf.value:
                return volume_name_buf.value
            if normalize_abs_key(mountpoint) == normalize_abs_key(path):
                hw_desc = _query_windows_storage_device(mountpoint)
                if hw_desc:
                    hw_label = _format_hardware_label(
                        hw_desc.get("vendor", ""),
                        hw_desc.get("product", ""),
                    )
                    if hw_label:
                        return hw_label
        except Exception:
            pass
    return os.path.basename(mountpoint.rstrip("\\/")) or mountpoint


def get_volume_serial(mountpoint: str) -> Optional[int]:
    """Attempt to read the filesystem volume serial number on Windows."""
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            serial = ctypes.c_ulong(0)
            path = _drive_root(mountpoint)
            res = kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(path),
                None,
                0,
                ctypes.byref(serial),
                None,
                None,
                None,
                0,
            )
            if res:
                return int(serial.value)
        except Exception:
            pass
    return None


_poll_backup_cache = threading.local()


def _get_effective_backup_roots(local_paths: Optional[List[str]] = None) -> List[str]:
    if local_paths is not None:
        return [clean_path(p) for p in local_paths if clean_path(p)]
    cached = getattr(_poll_backup_cache, "roots", None)
    if cached is not None:
        return cached
    roots: List[str] = list(get_local_backup_paths())
    allow_mock = _is_demo_mode_active()
    for setting_key in ("local_save_path", "local_backup_path"):
        val = clean_path(get_setting(setting_key, "") or "")
        if val and (allow_mock or not _contains_mock_marker(val)):
            roots.append(val)
    deduped: List[str] = []
    seen: set[str] = set()
    for r in roots:
        k = normalize_abs_key(r)
        if k and k not in seen:
            seen.add(k)
            deduped.append(r)
    return deduped


def is_drive_local_backup(path: str, local_paths: Optional[List[str]] = None) -> bool:
    """
    Returns True if `path` equals, contains, or is contained within any configured
    local backup root directory (logically or via realpath/junction/SUBST) using
    `os.path.commonpath()` via `paths_overlap()`.
    """
    if not path:
        return False
    try:
        configured = _get_effective_backup_roots(local_paths)
        for lp in configured:
            if lp and paths_overlap(path, lp):
                return True
    except Exception:
        pass
    return False


def validate_card_path_against_backups(card_path: str, local_paths: Optional[List[str]] = None) -> str:
    """
    Validates that `card_path` is not the system drive root and does not overlap
    (equal, parent of, or child of — logically or via realpath/junction/SUBST)
    any configured local backup directory or local_save_path.
    Returns cleaned path or raises ValueError.
    """
    cp = clean_path(card_path)
    if not cp:
        return ""
    if is_system_drive(cp) or is_system_drive_root(cp):
        raise ValueError(f"Refusing to use Windows system directory '{cp}' as a camera card.")
    configured = _get_effective_backup_roots(local_paths)
    for lp in configured:
        if lp and paths_overlap(cp, lp):
            raise ValueError(
                f"Refusing to use '{cp}' as a camera card because it overlaps configured "
                f"Local Backup Directory '{lp}'."
            )
    return cp


def validate_staging_path(path: str) -> str:
    """
    Validates a Quick Dump staging folder path.
    Allows subfolders on local drives (e.g. D:\\QuickDump), while rejecting
    protected system directories and bare drive roots (e.g. D:\\ or junctions/SUBST to D:\\).
    """
    cp = clean_path(path)
    if not cp:
        return ""
    if is_system_drive(cp) or is_system_drive_root(cp):
        raise ValueError(f"Refusing to use protected system directory '{cp}' as a Quick Dump folder.")
    cp_real = resolve_real_path(cp)
    if os.path.dirname(cp) == cp or (cp_real and os.path.dirname(cp_real) == cp_real):
        raise ValueError(
            f"Refusing to use bare drive root '{cp}' as a Quick Dump folder. "
            "Choose a dedicated subfolder (e.g. D:\\QuickDump)."
        )
    return cp


def _is_valid_media_entry(entry_name: str, full_path: str) -> bool:
    if not entry_name or entry_name.startswith(".") or entry_name.startswith("$"):
        return False
    _, ext = os.path.splitext(entry_name)
    if ext.upper() not in _CAMERA_MEDIA_EXTS:
        return False
    try:
        return os.path.isfile(full_path) and os.path.getsize(full_path) >= 1024
    except OSError:
        return False


def check_has_camera_structure(path: str) -> bool:
    """
    Checks if the given removable non-backup volume has camera media structure:
    - Standard camera root/subfolder markers (`DCIM`, `AVCHD`, `BDMV`, `MP_ROOT`,
      `PRIVATE/M4ROOT`, `PRIVATE/AVCHD`, `PRIVATE/SONY`, `M4ROOT/CLIP`), OR
    - Bounded BFS (up to depth 3, max 40 directories, up to 250 entries/dir)
      finding any valid camera media file.
    """
    if not path or not os.path.isdir(path):
        return False
    if is_system_drive(path) or is_drive_local_backup(path):
        return False

    root_markers = {"DCIM", "AVCHD", "BDMV", "MP_ROOT"}
    nested_markers = {
        "PRIVATE": {"M4ROOT", "AVCHD", "SONY"},
        "M4ROOT": {"CLIP"},
    }
    max_depth = 3
    max_dirs = 40
    max_entries_per_dir = 250

    queue = deque([(path, 0)])
    dirs_visited = 0

    while queue and dirs_visited < max_dirs:
        cur_dir, depth = queue.popleft()
        dirs_visited += 1
        try:
            entries = os.listdir(cur_dir)[:max_entries_per_dir]
        except (PermissionError, OSError):
            continue

        for entry in entries:
            entry_upper = entry.upper()
            subpath = os.path.join(cur_dir, entry)

            if depth == 0 and entry_upper in root_markers and os.path.isdir(subpath):
                return True

            if depth == 0 and entry_upper in nested_markers and os.path.isdir(subpath):
                try:
                    sub_entries = os.listdir(subpath)[:max_entries_per_dir]
                    for se in sub_entries:
                        if se.upper() in nested_markers[entry_upper] and os.path.isdir(os.path.join(subpath, se)):
                            return True
                except (PermissionError, OSError):
                    pass

            if _is_valid_media_entry(entry, subpath):
                return True

            if (
                depth < max_depth
                and not entry.startswith(".")
                and not entry.startswith("$")
                and entry_upper not in _SKIP_SCAN_SUBDIRS
                and os.path.isdir(subpath)
            ):
                queue.append((subpath, depth + 1))

    return False


def get_drive_info(
    mountpoint: str,
    fstype: str = "",
    opts: str = "",
) -> Optional[Dict[str, Any]]:
    """
    Get rich info for a mountpoint.
    Checks DRIVE_REMOVABLE and backup overlap BEFORE calling check_has_camera_structure (listdir),
    avoiding unnecessary directory traversal on fixed HDDs.
    """
    try:
        is_removable = is_removable_drive(mountpoint, opts)
        is_backup = is_drive_local_backup(mountpoint)

        usage = psutil.disk_usage(mountpoint)
        label = get_volume_label(mountpoint)
        serial = get_volume_serial(mountpoint)

        # Only inspect directory structure for removable non-backup drives (or mock card path)
        if not is_backup and (is_removable or "mock_data" in mountpoint.lower()):
            has_dcim = check_has_camera_structure(mountpoint)
        else:
            has_dcim = False

        return {
            "mountpoint": mountpoint,
            "device": mountpoint,
            "label": label or ("Local Backup Disk" if is_backup else ("Removable Disk" if is_removable else "Local Disk")),
            "volume_serial": serial,
            "fstype": fstype,
            "opts": opts,
            "is_removable": is_removable,
            "has_dcim": has_dcim,
            "is_backup_dest": is_backup,
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
            "percent_used": usage.percent,
            "total_gb": round(usage.total / (1024**3), 2),
            "free_gb": round(usage.free / (1024**3), 2),
            "used_gb": round(usage.used / (1024**3), 2),
        }
    except (PermissionError, OSError):
        return None


def list_all_drives() -> List[Dict[str, Any]]:
    """List all available drives (used by Settings UI)."""
    drives = []
    _poll_backup_cache.roots = _get_effective_backup_roots()
    try:
        partitions = psutil.disk_partitions(all=False)
        for p in partitions:
            if not p.mountpoint:
                continue
            info = get_drive_info(p.mountpoint, p.fstype, p.opts)
            if info:
                drives.append(info)
    except Exception as e:
        print(f"Error listing partitions: {e}")
    finally:
        _poll_backup_cache.roots = None
    return drives


class VolumeDetectorService:
    """
    Lightweight removable-volume mount/unmount detector.
    Diffs mounted drive letters first and checks DRIVE_REMOVABLE before performing
    disk_usage, GetVolumeInformationW, or listdir. Does not hold open directory handles
    (no watchdog observer) so Windows Safe Eject is never blocked.
    """

    _MAX_EXTERNAL_PROBE_RETRIES = 5

    def __init__(self, event_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None):
        self.event_callback = event_callback
        self.known_drives: Dict[str, Dict[str, Any]] = {}
        self.running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._drives_lock = threading.RLock()
        self._paused_drives: set[str] = set()

    def pause_drive(self, mountpoint: str) -> None:
        key = normalize_abs_key(mountpoint)
        if not key:
            return
        with self._drives_lock:
            self._paused_drives.add(key)

    def resume_drive(self, mountpoint: str) -> None:
        key = normalize_abs_key(mountpoint)
        if not key:
            return
        with self._drives_lock:
            self._paused_drives.discard(key)

    def is_drive_paused(self, mountpoint: str) -> bool:
        key = normalize_abs_key(mountpoint)
        with self._drives_lock:
            return key in self._paused_drives

    def _snapshot_partitions(self) -> Dict[str, Any]:
        snap: Dict[str, Any] = {}
        for p in psutil.disk_partitions(all=False):
            if p.mountpoint:
                key = normalize_abs_key(p.mountpoint)
                snap[key] = p
        return snap

    def start(self):
        with self._lock:
            if self.running:
                return
            self.running = True
            # Initial lightweight inventory: only query full drive info for removable non-backup drives
            _poll_backup_cache.roots = _get_effective_backup_roots()
            try:
                with self._drives_lock:
                    for key, p in self._snapshot_partitions().items():
                        mp = p.mountpoint
                        if is_removable_drive(mp, p.opts) and not is_drive_local_backup(mp) and not is_system_drive(mp):
                            info = get_drive_info(mp, p.fstype, p.opts)
                            if info:
                                info["ready"] = True
                                self.known_drives[key] = info
                            else:
                                self.known_drives[key] = {
                                    "mountpoint": mp,
                                    "device": mp,
                                    "is_removable": True,
                                    "has_dcim": False,
                                    "ready": False,
                                    "volume_serial": None,
                                }
                        else:
                            self.known_drives[key] = {
                                "mountpoint": mp,
                                "device": mp,
                                "is_removable": False,
                                "has_dcim": False,
                                "ready": True,
                                "volume_serial": None,
                                "probe_retries": self._MAX_EXTERNAL_PROBE_RETRIES,
                            }
            except Exception as e:
                print(f"Initial volume snapshot warning: {e}")
            finally:
                _poll_backup_cache.roots = None

            self._thread = threading.Thread(target=self._poll_loop, daemon=True)
            self._thread.start()

    def stop(self):
        with self._lock:
            self.running = False
            thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)

    def _poll_once(self):
        current_parts = self._snapshot_partitions()
        events_to_emit: List[tuple[str, Dict[str, Any]]] = []

        _poll_backup_cache.roots = _get_effective_backup_roots()
        try:
            with self._drives_lock:
                current_keys = set(current_parts.keys())
                known_keys = set(self.known_drives.keys())

                # 1. Newly mounted drives: diff drive letters FIRST, check DRIVE_REMOVABLE BEFORE I/O
                added_keys = current_keys - known_keys
                for key in added_keys:
                    p = current_parts[key]
                    mp = p.mountpoint
                    if is_system_drive(mp) or is_drive_local_backup(mp):
                        self.known_drives[key] = {
                            "mountpoint": mp,
                            "device": mp,
                            "is_removable": False,
                            "has_dcim": False,
                            "ready": True,
                            "volume_serial": None,
                            "probe_retries": self._MAX_EXTERNAL_PROBE_RETRIES,
                        }
                        continue

                    removable = is_removable_drive(mp, p.opts)
                    if not removable:
                        self.known_drives[key] = {
                            "mountpoint": mp,
                            "device": mp,
                            "is_removable": False,
                            "has_dcim": False,
                            "ready": False,
                            "volume_serial": None,
                            "probe_retries": 0,
                        }
                        continue

                    drive = get_drive_info(mp, p.fstype, p.opts)
                    if drive:
                        drive["ready"] = True
                        self.known_drives[key] = drive
                        events_to_emit.append(("volume_mounted", drive))
                    else:
                        self.known_drives[key] = {
                            "mountpoint": mp,
                            "device": mp,
                            "is_removable": True,
                            "has_dcim": False,
                            "ready": False,
                            "volume_serial": None,
                        }

                # 2. Existing removable drives: detect delayed readiness or media swap on same drive letter
                for key in (current_keys & known_keys):
                    p = current_parts[key]
                    mp = p.mountpoint
                    prev = self.known_drives.get(key, {})
                    if is_system_drive(mp) or is_drive_local_backup(mp):
                        continue

                    if not prev.get("is_removable"):
                        retries = int(prev.get("probe_retries", self._MAX_EXTERNAL_PROBE_RETRIES))
                        if retries >= self._MAX_EXTERNAL_PROBE_RETRIES:
                            continue
                        if not is_removable_drive(mp, p.opts):
                            prev["probe_retries"] = retries + 1
                            continue
                        drive = get_drive_info(mp, p.fstype, p.opts)
                        if drive:
                            drive["ready"] = True
                            self.known_drives[key] = drive
                            events_to_emit.append(("volume_mounted", drive))
                        else:
                            self.known_drives[key] = {
                                "mountpoint": mp,
                                "device": mp,
                                "is_removable": True,
                                "has_dcim": False,
                                "ready": False,
                                "volume_serial": None,
                            }
                        continue

                    if key in self._paused_drives:
                        continue

                    # Fast-path when removable drive is already ready & camera structure known:
                    # avoid recurring 2s directory traversals or DeviceIoControl calls so Windows Format/Eject stays unblocked.
                    if prev.get("ready") and prev.get("has_dcim"):
                        try:
                            usage = psutil.disk_usage(mp)
                            cur_serial = get_volume_serial(mp)
                        except (PermissionError, OSError):
                            self.known_drives[key] = {
                                "mountpoint": mp,
                                "device": mp,
                                "is_removable": True,
                                "has_dcim": False,
                                "ready": False,
                                "volume_serial": None,
                            }
                            events_to_emit.append(("volume_unmounted", prev))
                            continue

                        prev_serial = prev.get("volume_serial")
                        serial_changed = (
                            prev_serial is not None and cur_serial is not None and prev_serial != cur_serial
                        )
                        if not serial_changed and int(usage.total) == int(prev.get("total_bytes") or 0):
                            updated = dict(prev)
                            updated["used_bytes"] = usage.used
                            updated["free_bytes"] = usage.free
                            updated["percent_used"] = usage.percent
                            updated["used_gb"] = round(usage.used / (1024**3), 2)
                            updated["free_gb"] = round(usage.free / (1024**3), 2)
                            self.known_drives[key] = updated
                            continue

                    fresh = get_drive_info(mp, p.fstype, p.opts)
                    if fresh is None:
                        if prev.get("ready"):
                            self.known_drives[key] = {
                                "mountpoint": mp,
                                "device": mp,
                                "is_removable": True,
                                "has_dcim": False,
                                "ready": False,
                                "volume_serial": None,
                            }
                            events_to_emit.append(("volume_unmounted", prev))
                        continue

                    fresh["ready"] = True
                    if not prev.get("ready") or (not prev.get("has_dcim") and fresh.get("has_dcim")):
                        self.known_drives[key] = fresh
                        events_to_emit.append(("volume_mounted", fresh))
                        continue

                    prev_serial = prev.get("volume_serial")
                    new_serial = fresh.get("volume_serial")
                    serial_changed = (
                        prev_serial is not None and new_serial is not None and prev_serial != new_serial
                    )
                    meta_changed = (
                        fresh.get("label") != prev.get("label")
                        or fresh.get("total_bytes") != prev.get("total_bytes")
                    )
                    if serial_changed or meta_changed:
                        self.known_drives[key] = fresh
                        events_to_emit.append(("volume_unmounted", prev))
                        events_to_emit.append(("volume_mounted", fresh))

                # 3. Unmounted drives
                removed_keys = known_keys - current_keys
                for key in removed_keys:
                    self._paused_drives.discard(key)
                    unmounted_drive = self.known_drives.pop(key, {"mountpoint": key, "device": key})
                    events_to_emit.append(("volume_unmounted", unmounted_drive))
        finally:
            _poll_backup_cache.roots = None

        if self.event_callback:
            for ev_name, payload in events_to_emit:
                self.event_callback(ev_name, payload)

    def _poll_loop(self):
        while self.running:
            try:
                self._poll_once()
            except Exception as e:
                print(f"Error in volume poll loop: {e}")

            time.sleep(2.0)


def eject_removable_drive(mountpoint: str) -> tuple[bool, str]:
    """
    Safely locks, dismounts, and ejects a removable Windows drive using Win32 IOCTLs,
    falling back to Shell.Application Eject verb if needed.
    """
    cp = clean_path(mountpoint)
    if not cp or is_system_drive(cp) or is_drive_local_backup(cp):
        return False, f"Refusing to eject protected or local backup drive '{mountpoint}'."

    if sys.platform != "win32":
        return False, "Safe drive eject is currently supported on Windows."

    drive, _ = os.path.splitdrive(os.path.normpath(os.path.abspath(cp)))
    if not drive:
        return False, f"Invalid drive mountpoint '{mountpoint}'."

    try:
        import ctypes
        from ctypes import wintypes

        GENERIC_READ = 0x80000000
        GENERIC_WRITE = 0x40000000
        FILE_SHARE_READ = 0x00000001
        FILE_SHARE_WRITE = 0x00000002
        OPEN_EXISTING = 3
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
        FSCTL_LOCK_VOLUME = 0x00090018
        FSCTL_DISMOUNT_VOLUME = 0x00090020
        IOCTL_STORAGE_EJECT_MEDIA = 0x002D4808

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateFileW.restype = ctypes.c_void_p
        handle = kernel32.CreateFileW(
            ctypes.c_wchar_p(rf"\\.\{drive}"),
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if handle and handle != INVALID_HANDLE_VALUE:
            try:
                bytes_ret = wintypes.DWORD(0)
                locked = False
                for _ in range(5):
                    if kernel32.DeviceIoControl(
                        ctypes.c_void_p(handle),
                        FSCTL_LOCK_VOLUME,
                        None,
                        0,
                        None,
                        0,
                        ctypes.byref(bytes_ret),
                        None,
                    ):
                        locked = True
                        break
                    time.sleep(0.15)
                if locked:
                    kernel32.DeviceIoControl(
                        ctypes.c_void_p(handle),
                        FSCTL_DISMOUNT_VOLUME,
                        None,
                        0,
                        None,
                        0,
                        ctypes.byref(bytes_ret),
                        None,
                    )
                    if kernel32.DeviceIoControl(
                        ctypes.c_void_p(handle),
                        IOCTL_STORAGE_EJECT_MEDIA,
                        None,
                        0,
                        None,
                        0,
                        ctypes.byref(bytes_ret),
                        None,
                    ):
                        return True, f"Safely ejected {drive}."
                    return True, f"Locked and dismounted {drive}; ready to unplug or format."
            finally:
                kernel32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:
        pass

    try:
        import subprocess
        ps_cmd = (
            f"$app = New-Object -ComObject Shell.Application; "
            f"$item = $app.Namespace(17).ParseName('{drive}'); "
            f"if ($item) {{ $item.InvokeVerb('Eject'); 'OK' }}"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0 and "OK" in proc.stdout:
            return True, f"Eject requested for {drive}."
    except Exception as e:
        return False, f"Could not eject {drive}: {e}"

    return False, f"{drive} still has open handles in another Windows process."
