"""
Native Windows Folder & File Picker utility for Clean Sync.
Uses the modern Windows 10/11 COM IFileOpenDialog on a dedicated STA thread
without spawning PowerShell or flashing any console window, with a hidden
Tkinter child-process fallback if COM initialization fails or on non-Windows.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import sys
import threading
from typing import Any, Callable, List, Sequence, Tuple, Union

try:
    from .database import clean_path
except ImportError:
    from database import clean_path

logger = logging.getLogger(__name__)

_COINIT_APARTMENTTHREADED = 0x2
_RPC_E_CHANGED_MODE = 0x80010106
_CLSCTX_INPROC_SERVER = 0x1

_FOS_PICKFOLDERS = 0x00000020
_FOS_FORCEFILESYSTEM = 0x00000040
_FOS_PATHMUSTEXIST = 0x00000800
_FOS_FILEMUSTEXIST = 0x00001000
_SIGDN_FILESYSPATH = 0x80058000
_HRESULT_ERROR_CANCELLED = 0x800704C7

_OWNER_WINDOW_TITLE = "Clean Sync"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _COMDLG_FILTERSPEC(ctypes.Structure):
    _fields_ = [
        ("pszName", ctypes.c_wchar_p),
        ("pszSpec", ctypes.c_wchar_p),
    ]


def _make_guid(d1: int, d2: int, d3: int, d4: bytes) -> _GUID:
    return _GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*d4))


_CLSID_FILE_OPEN_DIALOG = _make_guid(
    0xDC1C5A9C, 0xE88A, 0x4DDE, bytes([0xA5, 0xA1, 0x60, 0xF8, 0x2A, 0x20, 0xAE, 0xF7])
)
_IID_IFILE_OPEN_DIALOG = _make_guid(
    0xD57C7288, 0xD4AD, 0x4768, bytes([0xBE, 0x02, 0x9D, 0x96, 0x95, 0x32, 0xD9, 0x60])
)
_IID_ISHELL_ITEM = _make_guid(
    0x43826D1E, 0xE718, 0x42EE, bytes([0xBC, 0x55, 0xA1, 0xE2, 0x61, 0xC3, 0x7B, 0xFE])
)

_TK_FALLBACK_SCRIPT = """
import json, os
try:
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    env_init = os.environ.get('PICKER_INIT_DIR', '')
    init_dir = env_init if env_init and os.path.isdir(env_init) else None
    mode = os.environ.get('PICKER_MODE', 'folder')
    title = os.environ.get('PICKER_TITLE', '')
    if mode == 'file':
        raw_filters = os.environ.get('PICKER_FILE_FILTERS', '[]')
        try:
            parsed = json.loads(raw_filters)
            filetypes = [tuple(pair) for pair in parsed if isinstance(pair, (list, tuple)) and len(pair) == 2]
        except Exception:
            filetypes = []
        if not filetypes:
            filetypes = [('All files', '*.*')]
        res = filedialog.askopenfilename(
            initialdir=init_dir,
            title=title or 'Select File',
            filetypes=filetypes,
        )
    else:
        res = filedialog.askdirectory(
            initialdir=init_dir,
            title=title or 'Select Directory',
        )
    root.destroy()
    if res:
        print(res)
except Exception:
    pass
"""


def _winfunctype(restype: Any, *argtypes: Any) -> Any:
    factory = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
    return factory(restype, *argtypes)


def _get_vtable(com_ptr: ctypes.c_void_p) -> Any:
    return ctypes.cast(com_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents


def _release_com_ptr(com_ptr: ctypes.c_void_p) -> None:
    if com_ptr and com_ptr.value:
        try:
            vtable = _get_vtable(com_ptr)
            release_fn = _winfunctype(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
            release_fn(com_ptr)
        except Exception:
            pass


def _find_owner_hwnd(user32: Any, window_title: str = _OWNER_WINDOW_TITLE) -> int:
    try:
        hwnd = user32.FindWindowW(None, window_title)
        return int(hwnd) if hwnd else 0
    except Exception:
        return 0


def _configure_win32_apis(ole32: Any, shell32: Any, user32: Any) -> None:
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    ole32.CoInitializeEx.restype = ctypes.c_long

    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long

    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None

    shell32.SHCreateItemFromParsingName.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    shell32.SHCreateItemFromParsingName.restype = ctypes.c_long

    user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    user32.FindWindowW.restype = ctypes.c_void_p


def _normalize_file_filters(
    file_filter: Union[Tuple[str, str], Sequence[Tuple[str, str]]],
) -> List[Tuple[str, str]]:
    if (
        isinstance(file_filter, (tuple, list))
        and len(file_filter) == 2
        and isinstance(file_filter[0], str)
        and isinstance(file_filter[1], str)
    ):
        pairs: Sequence[Any] = [file_filter]
    else:
        pairs = file_filter or []

    normalized: List[Tuple[str, str]] = []
    for pair in pairs:
        if isinstance(pair, (tuple, list)) and len(pair) == 2:
            label = str(pair[0]).strip()
            spec = str(pair[1]).strip()
            if label and spec:
                normalized.append((label, spec))

    return normalized or [("All files", "*.*")]


def _show_com_file_open_dialog(
    *,
    pick_folders: bool,
    title: str,
    file_filters: Sequence[Tuple[str, str]],
    initial_dir: str,
) -> str:
    """
    Runs IFileOpenDialog synchronously on the current thread (must be STA).
    Returns selected filesystem path, or '' on user cancel. Raises on COM failure.
    """
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        raise RuntimeError("ctypes.windll is unavailable")

    ole32 = windll.ole32
    shell32 = windll.shell32
    user32 = windll.user32
    _configure_win32_apis(ole32, shell32, user32)

    hr_com = int(ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED))
    u_hr_com = hr_com & 0xFFFFFFFF
    should_uninit = hr_com in (0, 1)
    if hr_com < 0 and u_hr_com != _RPC_E_CHANGED_MODE:
        raise OSError(f"CoInitializeEx failed with HRESULT 0x{u_hr_com:08x}")

    try:
        dialog_ptr = ctypes.c_void_p()
        hr_create = int(
            ole32.CoCreateInstance(
                ctypes.byref(_CLSID_FILE_OPEN_DIALOG),
                None,
                _CLSCTX_INPROC_SERVER,
                ctypes.byref(_IID_IFILE_OPEN_DIALOG),
                ctypes.byref(dialog_ptr),
            )
        )
        if hr_create != 0 or not dialog_ptr.value:
            raise OSError(f"CoCreateInstance(FileOpenDialog) failed: 0x{hr_create & 0xFFFFFFFF:08x}")

        try:
            vt = _get_vtable(dialog_ptr)

            # IFileDialog::GetOptions (slot 10) & SetOptions (slot 9)
            options = ctypes.c_uint(0)
            get_options_fn = _winfunctype(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)
            )(vt[10])
            hr_get_opts = int(get_options_fn(dialog_ptr, ctypes.byref(options)))
            if hr_get_opts != 0:
                raise OSError(f"IFileOpenDialog.GetOptions failed: 0x{hr_get_opts & 0xFFFFFFFF:08x}")

            if pick_folders:
                desired_opts = (
                    options.value | _FOS_PICKFOLDERS | _FOS_FORCEFILESYSTEM | _FOS_PATHMUSTEXIST
                )
            else:
                desired_opts = (
                    (options.value & ~_FOS_PICKFOLDERS)
                    | _FOS_FORCEFILESYSTEM
                    | _FOS_PATHMUSTEXIST
                    | _FOS_FILEMUSTEXIST
                )

            set_options_fn = _winfunctype(ctypes.c_long, ctypes.c_void_p, ctypes.c_uint)(vt[9])
            hr_set_opts = int(set_options_fn(dialog_ptr, desired_opts))
            if hr_set_opts != 0:
                raise OSError(f"IFileOpenDialog.SetOptions failed: 0x{hr_set_opts & 0xFFFFFFFF:08x}")

            if title:
                set_title_fn = _winfunctype(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p)(vt[17])
                set_title_fn(dialog_ptr, title)

            specs_array = None
            if not pick_folders and file_filters:
                specs_array = (_COMDLG_FILTERSPEC * len(file_filters))(
                    *[_COMDLG_FILTERSPEC(name, spec) for name, spec in file_filters]
                )
                set_types_fn = _winfunctype(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.c_uint,
                    ctypes.POINTER(_COMDLG_FILTERSPEC),
                )(vt[4])
                hr_types = int(set_types_fn(dialog_ptr, len(file_filters), specs_array))
                if hr_types == 0:
                    set_type_idx_fn = _winfunctype(ctypes.c_long, ctypes.c_void_p, ctypes.c_uint)(vt[5])
                    set_type_idx_fn(dialog_ptr, 1)

            if initial_dir:
                folder_item = ctypes.c_void_p()
                hr_item = int(
                    shell32.SHCreateItemFromParsingName(
                        ctypes.c_wchar_p(initial_dir),
                        None,
                        ctypes.byref(_IID_ISHELL_ITEM),
                        ctypes.byref(folder_item),
                    )
                )
                if hr_item == 0 and folder_item.value:
                    try:
                        # IFileDialog::SetFolder (slot 12)
                        set_folder_fn = _winfunctype(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(
                            vt[12]
                        )
                        set_folder_fn(dialog_ptr, folder_item)
                    finally:
                        _release_com_ptr(folder_item)

            hwnd_owner = _find_owner_hwnd(user32)
            # IModalWindow::Show (slot 3)
            show_fn = _winfunctype(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(vt[3])
            hr_show = int(show_fn(dialog_ptr, ctypes.c_void_p(hwnd_owner)))

            if (hr_show & 0xFFFFFFFF) == _HRESULT_ERROR_CANCELLED:
                return ""
            if hr_show != 0:
                raise OSError(f"IFileOpenDialog.Show failed: 0x{hr_show & 0xFFFFFFFF:08x}")

            # IFileDialog::GetResult (slot 20)
            result_item = ctypes.c_void_p()
            get_result_fn = _winfunctype(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(vt[20])
            hr_res = int(get_result_fn(dialog_ptr, ctypes.byref(result_item)))
            if hr_res != 0 or not result_item.value:
                raise OSError(f"IFileOpenDialog.GetResult failed: 0x{hr_res & 0xFFFFFFFF:08x}")

            try:
                res_vt = _get_vtable(result_item)
                psz_name = ctypes.c_void_p()
                # IShellItem::GetDisplayName (slot 5)
                get_display_name_fn = _winfunctype(
                    ctypes.c_long,
                    ctypes.c_void_p,
                    ctypes.c_uint,
                    ctypes.POINTER(ctypes.c_void_p),
                )(res_vt[5])
                hr_name = int(get_display_name_fn(result_item, _SIGDN_FILESYSPATH, ctypes.byref(psz_name)))
                try:
                    if hr_name != 0 or not psz_name.value:
                        raise OSError(
                            f"IShellItem.GetDisplayName failed: 0x{hr_name & 0xFFFFFFFF:08x}"
                        )
                    return ctypes.wstring_at(psz_name.value)
                finally:
                    if psz_name.value:
                        ole32.CoTaskMemFree(psz_name)
            finally:
                _release_com_ptr(result_item)
        finally:
            _release_com_ptr(dialog_ptr)
    finally:
        if should_uninit:
            ole32.CoUninitialize()


def _run_com_dialog_sta(
    *,
    pick_folders: bool,
    title: str,
    file_filters: Sequence[Tuple[str, str]],
    initial_dir: str,
) -> Tuple[bool, str]:
    """
    Executes the COM IFileOpenDialog on a dedicated STA thread.
    Returns (handled, selected_path). When handled is True, COM completed
    (selected a path or cancelled cleanly) and fallback must NOT run.
    """
    outcome: dict = {"handled": False, "path": "", "error": None}

    def _worker() -> None:
        try:
            outcome["path"] = _show_com_file_open_dialog(
                pick_folders=pick_folders,
                title=title,
                file_filters=file_filters,
                initial_dir=initial_dir,
            )
            outcome["handled"] = True
        except Exception as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=_worker, name="CleanSyncFileDialogSTA", daemon=True)
    thread.start()
    thread.join()

    if outcome["error"] is not None:
        logger.warning(f"Native COM dialog failed, falling back to Tkinter: {outcome['error']}")
    return bool(outcome["handled"]), str(outcome["path"] or "")


def _pick_via_tkinter_subprocess(
    *,
    pick_folders: bool,
    title: str,
    initial_dir: str,
    file_filters: Sequence[Tuple[str, str]] = (),
) -> str:
    child_env = os.environ.copy()
    child_env["PICKER_MODE"] = "folder" if pick_folders else "file"
    child_env["PICKER_INIT_DIR"] = initial_dir
    child_env["PICKER_TITLE"] = title
    child_env["PICKER_FILE_FILTERS"] = json.dumps(list(file_filters))

    creationflags = _CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _TK_FALLBACK_SCRIPT],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=child_env,
            timeout=90,
            creationflags=creationflags,
        )
        if proc.returncode == 0 and proc.stdout:
            lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
            if lines:
                return lines[-1]
    except Exception as exc:
        logger.error(f"Fallback Tkinter picker error: {exc}")
    return ""


def _pick_native_dialog(
    *,
    pick_folders: bool,
    title: str,
    initial_dir: str,
    file_filters: Sequence[Tuple[str, str]] = (),
    validator: Callable[[str], bool],
) -> str:
    clean_init = clean_path(initial_dir) if initial_dir else ""
    if not (clean_init and os.path.isdir(clean_init)):
        clean_init = ""

    if sys.platform == "win32":
        handled, raw_selected = _run_com_dialog_sta(
            pick_folders=pick_folders,
            title=title,
            file_filters=file_filters,
            initial_dir=clean_init,
        )
        if handled:
            if not raw_selected:
                return ""
            chosen = clean_path(raw_selected)
            return chosen if (chosen and validator(chosen)) else ""

    raw_fallback = _pick_via_tkinter_subprocess(
        pick_folders=pick_folders,
        title=title,
        initial_dir=clean_init,
        file_filters=file_filters,
    )
    if not raw_fallback:
        return ""
    chosen = clean_path(raw_fallback)
    return chosen if (chosen and validator(chosen)) else ""


def pick_folder_native(initial_dir: str = "") -> str:
    """
    Opens a modern Windows 10/11 Explorer folder picker (IFileOpenDialog with
    FOS_PICKFOLDERS) on an STA thread without spawning PowerShell/console windows.
    Returns the normalized directory path, or empty string if cancelled.
    """
    return _pick_native_dialog(
        pick_folders=True,
        title="Select Backup Directory",
        initial_dir=initial_dir,
        validator=os.path.isdir,
    )


def pick_file_native(
    title: str = "Select File",
    file_filter: Union[Tuple[str, str], Sequence[Tuple[str, str]]] = ("All files", "*.*"),
    initial_dir: str = "",
) -> str:
    """
    Opens a modern Windows 10/11 Explorer file picker (IFileOpenDialog) on an STA
    thread without spawning PowerShell/console windows.
    Returns the normalized file path, or empty string if cancelled.
    """
    return _pick_native_dialog(
        pick_folders=False,
        title=title or "Select File",
        initial_dir=initial_dir,
        file_filters=_normalize_file_filters(file_filter),
        validator=os.path.isfile,
    )
