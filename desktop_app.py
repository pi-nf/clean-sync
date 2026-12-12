"""
Clean Sync Desktop Application Wrapper.
Starts the FastAPI backend on an unused localhost port and hosts the React UI
inside a dark Studio Black native desktop window (pywebview), with automatic
browser fallback if WebView2 is unavailable.

Usage:
    python desktop_app.py              # Launch desktop application
    python desktop_app.py --smoke-test # Boot backend on free port, verify / and /api/status, exit 0
"""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser


def _ensure_backend_on_path() -> None:
    """Ensure ``backend/`` is importable in both source and frozen PyInstaller modes."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
        backend_dir = os.path.join(meipass, "backend")
        for candidate in (meipass, backend_dir):
            if os.path.isdir(candidate) and candidate not in sys.path:
                sys.path.insert(0, candidate)
    else:
        root_dir = os.path.dirname(os.path.abspath(__file__))
        backend_dir = os.path.join(root_dir, "backend")
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)
        if root_dir not in sys.path:
            sys.path.insert(0, root_dir)


def _pick_free_port(preferred: int = 8000) -> int:
    """Prefer ``preferred`` if bindable on 127.0.0.1, else pick an ephemeral free port."""
    for port in (preferred, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
        except OSError:
            continue
    raise RuntimeError("Could not allocate a free localhost TCP port for Clean Sync.")


def _enable_windows_dark_titlebar(window_title: str) -> None:
    """Apply DWM immersive dark titlebar attribute on Windows 10/11."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = None
        for _ in range(25):
            hwnd = user32.FindWindowW(None, window_title)
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd:
            return
        value = ctypes.c_int(1)
        for attr in (20, 19):
            res = dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attr),
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            if res == 0:
                break
    except Exception:
        pass


def _wait_for_server(port: int, app_token: str, timeout_s: float = 20.0) -> bool:
    """Poll /api/status with ``X-App-Token`` until uvicorn responds with HTTP 200."""
    url = f"http://127.0.0.1:{port}/api/status"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            req = urllib.request.Request(url, headers={"X-App-Token": app_token})
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.15)
    return False


def _run_smoke_test(port: int, app_token: str) -> int:
    """Verify compiled UI + API endpoints respond cleanly, then return exit code."""
    root_req = urllib.request.Request(f"http://127.0.0.1:{port}/")
    with urllib.request.urlopen(root_req, timeout=5.0) as resp:
        html = resp.read().decode("utf-8", errors="ignore")
        if resp.status != 200 or "Clean Sync" not in html:
            raise RuntimeError(f"Unexpected root UI response: status={resp.status}")

    api_req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/status",
        headers={"X-App-Token": app_token},
    )
    with urllib.request.urlopen(api_req, timeout=5.0) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
        if resp.status != 200 or "busy" not in payload:
            raise RuntimeError(f"Unexpected /api/status response: {payload}")

    print("SMOKE_OK")
    return 0


def _write_smoke_result(text: str) -> None:
    data_dir = os.environ.get("CLEANSYNC_DATA_DIR", "").strip()
    if not data_dir:
        return
    try:
        os.makedirs(data_dir, exist_ok=True)
        with open(os.path.join(data_dir, "smoke_result.txt"), "w", encoding="utf-8") as fh:
            fh.write(text)
    except OSError:
        pass


def main() -> int:
    # PyInstaller console=False sets sys.stdout / sys.stderr to None on Windows
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    smoke_test = "--smoke-test" in sys.argv
    try:
        port = _pick_free_port(8000 if not smoke_test else 0)
        app_token = os.environ.get("CFX_APP_TOKEN") or secrets.token_urlsafe(32)

        os.environ["CLEANSYNC_PORT"] = str(port)
        os.environ["CFX_APP_TOKEN"] = app_token

        _ensure_backend_on_path()

        import uvicorn
        from main import app  # noqa: E402

        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            log_config=None,
            access_log=False,
        )
        server = uvicorn.Server(config)
        # pywebview / non-main thread runs server without installing signal handlers inside uvicorn
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        server_thread = threading.Thread(target=server.run, name="CleanSyncServer", daemon=True)
        server_thread.start()

        try:
            if not _wait_for_server(port, app_token, timeout_s=25.0):
                raise RuntimeError(f"Clean Sync backend failed to start on 127.0.0.1:{port}")

            if smoke_test:
                code = _run_smoke_test(port, app_token)
                _write_smoke_result("SMOKE_OK\n")
                return code

            url = f"http://127.0.0.1:{port}/"
            window_title = "Clean Sync"

            try:
                import webview

                def _on_loaded() -> None:
                    _enable_windows_dark_titlebar(window_title)

                win = webview.create_window(
                    title=window_title,
                    url=url,
                    width=1360,
                    height=880,
                    min_size=(1024, 680),
                    background_color="#000000",
                    text_select=True,
                )
                win.events.loaded += _on_loaded
                webview.start(debug=False)
            except Exception:
                webbrowser.open(url)
                while server_thread.is_alive():
                    time.sleep(0.5)

            return 0
        finally:
            server.should_exit = True
            server_thread.join(timeout=5.0)
    except Exception:
        if smoke_test:
            _write_smoke_result(traceback.format_exc())
            return 1
        raise


if __name__ == "__main__":
    raise SystemExit(main())
