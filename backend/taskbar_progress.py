"""
Windows ITaskbarList3 COM Taskbar Progress Overlay helper.

Uses pure Python ctypes so PyInstaller requires zero external COM wrappers and
non-Windows / headless callers degrade silently into safe no-ops.
"""

from __future__ import annotations

import ctypes
import sys

TBPF_NOPROGRESS = 0x0
TBPF_INDETERMINATE = 0x1
TBPF_NORMAL = 0x2
TBPF_ERROR = 0x4
TBPF_PAUSED = 0x8


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _make_guid(d1: int, d2: int, d3: int, d4: bytes) -> _GUID:
    return _GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*d4))


_CLSID_TASKBAR_LIST = _make_guid(
    0x56FDF344, 0xFD6D, 0x11D0, bytes([0x95, 0x8A, 0x00, 0x60, 0x97, 0xC9, 0xA0, 0x90])
)
_IID_ITASKBAR_LIST3 = _make_guid(
    0xEA1AFB91, 0x9E28, 0x4B86, bytes([0x90, 0xE9, 0x9E, 0x9F, 0x8A, 0x5E, 0xEF, 0xAF])
)
_CLSCTX_INPROC_SERVER = 0x1
_COINIT_APARTMENTTHREADED = 0x2


class TaskbarProgress:
    """Thread-affine COM wrapper for Windows taskbar button progress bars."""

    def __init__(self) -> None:
        self._ptr = ctypes.c_void_p()
        self._vtable = None
        self._initialized = False

    def _ensure_init(self) -> bool:
        if self._initialized:
            return bool(self._vtable)
        self._initialized = True
        if sys.platform != "win32":
            return False
        try:
            ole32 = ctypes.windll.ole32
            # Best-effort COM init on current thread (S_OK, S_FALSE, or RPC_E_CHANGED_MODE)
            ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
            hr = ole32.CoCreateInstance(
                ctypes.byref(_CLSID_TASKBAR_LIST),
                None,
                _CLSCTX_INPROC_SERVER,
                ctypes.byref(_IID_ITASKBAR_LIST3),
                ctypes.byref(self._ptr),
            )
            if hr != 0 or not self._ptr.value:
                self._ptr = ctypes.c_void_p()
                return False

            vtable_ptr = ctypes.cast(self._ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            self._vtable = vtable_ptr

            # Slot 3: HRESULT HrInit(ITaskbarList3* this)
            hr_init_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtable_ptr[3])
            if hr_init_fn(self._ptr) != 0:
                self._vtable = None
                return False
            return True
        except Exception:
            self._vtable = None
            return False

    def set_state(self, hwnd: int, state: int) -> bool:
        if not hwnd or not self._ensure_init() or not self._vtable:
            return False
        try:
            # Slot 10: HRESULT SetProgressState(void* this, HWND hwnd, int tbpFlags)
            fn = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int
            )(self._vtable[10])
            return fn(self._ptr, ctypes.c_void_p(hwnd), int(state)) == 0
        except Exception:
            return False

    def set_progress(self, hwnd: int, completed: int, total: int = 100) -> bool:
        if not hwnd or not self._ensure_init() or not self._vtable:
            return False
        try:
            safe_total = max(1, int(total))
            safe_done = max(0, min(safe_total, int(completed)))
            # Slot 9: HRESULT SetProgressValue(void* this, HWND hwnd, ULONGLONG ullCompleted, ULONGLONG ullTotal)
            fn = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint64,
                ctypes.c_uint64,
            )(self._vtable[9])
            res = fn(self._ptr, ctypes.c_void_p(hwnd), safe_done, safe_total)
            if res == 0:
                self.set_state(hwnd, TBPF_NORMAL)
                return True
            return False
        except Exception:
            return False

    def clear(self, hwnd: int) -> bool:
        return self.set_state(hwnd, TBPF_NOPROGRESS)
