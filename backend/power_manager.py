"""
Refcounted Windows sleep-prevention helper during active Clean Sync transfers.
Safe no-op on non-Windows platforms.
"""

import sys
import threading

_lock = threading.Lock()
_active_refs = 0

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _set_execution_state(flags: int) -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


def acquire_wake_lock() -> None:
    """Prevent Windows from entering idle sleep while a transfer is active."""
    global _active_refs
    with _lock:
        _active_refs += 1
        if _active_refs == 1:
            _set_execution_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)


def release_wake_lock() -> None:
    """Release one wake-lock reference; restores normal sleep policy when 0."""
    global _active_refs
    with _lock:
        if _active_refs > 0:
            _active_refs -= 1
        if _active_refs == 0:
            _set_execution_state(ES_CONTINUOUS)
