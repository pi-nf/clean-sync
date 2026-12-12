"""
Clean Sync Desktop Application Wrapper.
Starts the FastAPI backend on an unused localhost port and hosts the React UI
inside a dark Studio Black native desktop window (pywebview) with Windows
Taskbar Progress overlay (`ITaskbarList3`) and System Tray background mode,
plus automatic browser fallback if WebView2 is unavailable.

Usage:
    python desktop_app.py              # Launch desktop application with tray & taskbar progress
    python desktop_app.py --no-tray    # Launch without minimizing to system tray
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


def _find_window_hwnd(window_title: str, attempts: int = 25) -> int:
    """Resolve the native Win32 HWND matching ``window_title``."""
    if sys.platform != "win32":
        return 0
    try:
        user32 = ctypes.windll.user32
        for _ in range(max(1, attempts)):
            hwnd = user32.FindWindowW(None, window_title)
            if hwnd:
                return int(hwnd)
            time.sleep(0.1)
    except Exception:
        pass
    return 0


def _enable_windows_dark_titlebar(hwnd: int) -> None:
    """Apply DWM immersive dark titlebar attribute on Windows 10/11."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi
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


def _load_tray_image():
    """Load Clean Sync PNG icon for pystray, with crisp Studio Black fallback."""
    from PIL import Image, ImageDraw

    try:
        from app_paths import get_assets_dir

        png_path = os.path.join(get_assets_dir(), "clean_sync.png")
        if os.path.isfile(png_path):
            return Image.open(png_path).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
    except Exception:
        pass

    img = Image.new("RGBA", (64, 64), (11, 11, 12, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([2, 2, 61, 61], outline=(39, 39, 42, 255), width=2)
    draw.ellipse([20, 20, 44, 44], fill=(237, 237, 237, 255))
    draw.ellipse([27, 27, 37, 37], fill=(76, 195, 138, 255))
    return img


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
        if resp.status != 200 or "busy" not in payload or "has_active_transfers" not in payload:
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
    use_tray = ("--no-tray" not in sys.argv) and (not smoke_test)

    try:
        port = _pick_free_port(8000 if not smoke_test else 0)
        app_token = os.environ.get("CFX_APP_TOKEN") or secrets.token_urlsafe(32)

        os.environ["CLEANSYNC_PORT"] = str(port)
        os.environ["CFX_APP_TOKEN"] = app_token

        _ensure_backend_on_path()

        import uvicorn
        from main import app, job_manager  # noqa: E402
        from taskbar_progress import TBPF_NOPROGRESS, TaskbarProgress  # noqa: E402

        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            log_config=None,
            access_log=False,
        )
        server = uvicorn.Server(config)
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

                quitting_event = threading.Event()
                stop_monitor = threading.Event()
                hwnd_holder = {"hwnd": 0}
                tray_holder: dict = {"icon": None}

                win = webview.create_window(
                    title=window_title,
                    url=url,
                    width=1360,
                    height=880,
                    min_size=(1024, 680),
                    background_color="#000000",
                    text_select=True,
                )

                def _show_window(*_args) -> None:
                    try:
                        win.show()
                        win.restore()
                    except Exception:
                        pass

                def _open_browser(*_args) -> None:
                    webbrowser.open(url)

                def _quit_app(*_args) -> None:
                    quitting_event.set()
                    stop_monitor.set()
                    tray = tray_holder.get("icon")
                    if tray is not None:
                        try:
                            tray.stop()
                        except Exception:
                            pass
                        tray_holder["icon"] = None
                    try:
                        win.destroy()
                    except Exception:
                        pass

                if use_tray:
                    try:
                        import pystray

                        menu = pystray.Menu(
                            pystray.MenuItem("Show Clean Sync", _show_window, default=True),
                            pystray.MenuItem("Open in Browser", _open_browser),
                            pystray.Menu.SEPARATOR,
                            pystray.MenuItem("Quit Clean Sync", _quit_app),
                        )
                        tray_icon = pystray.Icon("CleanSync", _load_tray_image(), "Clean Sync — Ready", menu)
                        tray_icon.run_detached()
                        tray_holder["icon"] = tray_icon
                    except Exception:
                        tray_holder["icon"] = None

                def _on_loaded() -> None:
                    hwnd = _find_window_hwnd(window_title)
                    hwnd_holder["hwnd"] = hwnd
                    _enable_windows_dark_titlebar(hwnd)

                def _on_closing() -> bool:
                    if quitting_event.is_set() or tray_holder.get("icon") is None:
                        stop_monitor.set()
                        return True
                    try:
                        win.hide()
                    except Exception:
                        pass
                    return False

                def _progress_monitor_loop() -> None:
                    taskbar = TaskbarProgress()
                    was_active = False
                    while not stop_monitor.wait(0.5):
                        try:
                            active_jobs = job_manager.get_active_jobs()
                            pcts = []
                            for aj in active_jobs:
                                lp = aj.get("last_progress")
                                if isinstance(lp, dict) and lp.get("percent") is not None:
                                    try:
                                        pcts.append(min(100.0, max(0.0, float(lp["percent"]))))
                                    except (TypeError, ValueError):
                                        pass
                            hwnd = hwnd_holder.get("hwnd") or _find_window_hwnd(window_title, attempts=1)
                            if hwnd:
                                hwnd_holder["hwnd"] = hwnd

                            tray = tray_holder.get("icon")
                            if active_jobs and pcts:
                                avg_pct = int(round(sum(pcts) / len(pcts)))
                                was_active = True
                                if hwnd:
                                    taskbar.set_progress(hwnd, avg_pct, 100)
                                if tray is not None:
                                    n = len(active_jobs)
                                    tray.title = f"Clean Sync — {avg_pct}% ({n} active job{'s' if n != 1 else ''})"
                            elif active_jobs:
                                was_active = True
                                if tray is not None:
                                    tray.title = f"Clean Sync — Working ({len(active_jobs)})"
                            else:
                                if was_active and hwnd:
                                    taskbar.set_state(hwnd, TBPF_NOPROGRESS)
                                    was_active = False
                                if tray is not None:
                                    tray.title = "Clean Sync — Ready"
                        except Exception:
                            pass

                win.events.loaded += _on_loaded
                win.events.closing += _on_closing
                monitor_thread = threading.Thread(
                    target=_progress_monitor_loop, name="CleanSyncTaskbarMonitor", daemon=True
                )
                monitor_thread.start()

                webview.start(debug=False)
                stop_monitor.set()
                tray = tray_holder.get("icon")
                if tray is not None:
                    try:
                        tray.stop()
                    except Exception:
                        pass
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
