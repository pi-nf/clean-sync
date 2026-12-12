"""
Clean Sync - Unified Server Launcher
Starts the FastAPI backend (which serves the compiled React dashboard) and opens your browser.

Usage:
    python run.py         (Standard production launcher on http://127.0.0.1:8000)
    python run.py --dev   (Development mode: backend on :8000 and Vite dev server on :5173)
"""

import os
import sys
import time
import socket
import secrets
import subprocess
import webbrowser
import signal

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
FRONTEND_DIR = os.path.join(ROOT_DIR, "frontend")
FRONTEND_DIST = os.path.join(FRONTEND_DIR, "dist")


def is_port_in_use(port: int) -> bool:
    for family, addr in ((socket.AF_INET, ("127.0.0.1", port)), (socket.AF_INET6, ("::1", port))):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                if s.connect_ex(addr) == 0:
                    return True
        except OSError:
            continue
    return False


def _is_cfx_process(pid: int, allow_vite: bool = False) -> bool:
    """Confirm that `pid` is a previous CFexpress Sync Checker instance before terminating it."""
    markers = ("main:app", "run.py", "cfexpress", BACKEND_DIR.lower(), ROOT_DIR.lower())
    try:
        import psutil
        proc = psutil.Process(pid)
        cmdline = " ".join(proc.cmdline()).lower()
        if any(m in cmdline for m in markers):
            return True
        if allow_vite and "vite" in cmdline:
            try:
                cwd = (proc.cwd() or "").lower()
                if FRONTEND_DIR.lower() in cwd or ROOT_DIR.lower() in cwd:
                    return True
            except Exception:
                pass
        return False
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            ps_cmd = [
                "powershell", "-NoProfile", "-Command",
                f"(Get-CimInstance Win32_Process -Filter 'ProcessId = {pid}').CommandLine",
            ]
            cmdline = subprocess.check_output(ps_cmd, text=True, stderr=subprocess.DEVNULL).strip().lower()
            if any(m in cmdline for m in markers):
                return True
            if allow_vite and "vite" in cmdline:
                return True
            return False
        except Exception:
            return False
    return False


def _resolve_kill_root_pid(pid: int) -> int:
    """Resolve uvicorn/vite parent wrapper PID so taskkill /T terminates reloader trees cleanly."""
    try:
        import psutil
        proc = psutil.Process(pid)
        parent = proc.parent()
        if parent and parent.pid not in (0, 4, os.getpid()):
            p_cmd = " ".join(parent.cmdline()).lower()
            if any(m in p_cmd for m in ("uvicorn", "main:app", "run.py", "vite")) and (
                BACKEND_DIR.lower() in p_cmd
                or FRONTEND_DIR.lower() in p_cmd
                or ROOT_DIR.lower() in p_cmd
                or "main:app" in p_cmd
            ):
                return parent.pid
    except Exception:
        pass
    return pid


def release_port_if_in_use(port: int = 8000, allow_vite: bool = False) -> bool:
    """
    If `port` is occupied, checks whether the listening process is a previous CFexpress Sync Checker
    instance. Only terminates it if confirmed; otherwise prints an error and returns False.
    """
    if not is_port_in_use(port):
        return True

    if sys.platform != "win32":
        print(f"[ERROR] Port {port} is already in use. Please free port {port} and try again.")
        return False

    exact_addrs = {
        f"127.0.0.1:{port}",
        f"0.0.0.0:{port}",
        f"[::1]:{port}",
        f"[::]:{port}",
    }

    try:
        netstat_out = subprocess.check_output(["netstat", "-ano", "-p", "tcp"], text=True)
        for line in netstat_out.splitlines():
            parts = line.strip().split()
            if len(parts) < 5:
                continue
            proto, local_addr, _foreign_addr, state, pid_str = parts[0], parts[1], parts[2], parts[3], parts[4]
            if proto.upper() != "TCP" or state.upper() != "LISTENING":
                continue
            if local_addr not in exact_addrs:
                continue
            if not pid_str.isdigit():
                continue
            pid = int(pid_str)
            if pid == os.getpid():
                continue

            if not _is_cfx_process(pid, allow_vite=allow_vite):
                print(
                    f"[ERROR] Port {port} is currently occupied by an unrelated process (PID {pid}).\n"
                    f"        Refusing to terminate it automatically. Please close that process or free port {port}."
                )
                return False

            kill_pid = _resolve_kill_root_pid(pid)
            print(f"[*] Port {port} is occupied by a previous CFexpress Sync Checker instance (PID {kill_pid}). Stopping it...")
            subprocess.call(
                ["taskkill", "/F", "/T", "/PID", str(kill_pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for _ in range(10):
                time.sleep(0.25)
                if not is_port_in_use(port):
                    return True
            print(f"[ERROR] Timed out waiting for port {port} to be released (PID {kill_pid}).")
            return False
    except Exception as e:
        print(f"[ERROR] Could not inspect process on port {port}: {e}")
        return False

    if is_port_in_use(port):
        print(f"[ERROR] Port {port} is already in use by another process.")
        return False
    return True


def check_frontend_build():
    index_html = os.path.join(FRONTEND_DIST, "index.html")
    if not os.path.isfile(index_html):
        print("[!] Compiled frontend not found. Building with Vite...")
        if sys.platform == "win32":
            subprocess.run(["cmd.exe", "/c", "npm", "run", "build"], cwd=FRONTEND_DIR, check=True)
        else:
            subprocess.run(["npm", "run", "build"], cwd=FRONTEND_DIR, check=True)


def main():
    is_dev = "--dev" in sys.argv
    port = 8000

    # Generate a cryptographically random per-launch authentication token
    app_token = os.environ.get("CFX_APP_TOKEN") or secrets.token_hex(32)

    child_env = os.environ.copy()
    child_env["CFX_APP_TOKEN"] = app_token
    child_env["CFX_DEV_MODE"] = "1" if is_dev else "0"
    # Expose token cleanly to Vite dev server as VITE_APP_TOKEN (import.meta.env.VITE_APP_TOKEN)
    child_env["VITE_APP_TOKEN"] = app_token

    print("=" * 68)
    print("             Clean Sync - Camera Media Offload Engine               ")
    print("     Smart Upload | Local Copy | Drive Upload | Verified Delete     ")
    print("  OAuth: drive.metadata.readonly + non-destructive drive.file       ")
    print("=" * 68)
    print()

    if not release_port_if_in_use(port):
        sys.exit(1)
    if is_dev and not release_port_if_in_use(5173, allow_vite=True):
        sys.exit(1)

    processes = []

    def cleanup(sig=None, frame=None, exit_code: int = 0):
        print("\n[*] Shutting down Clean Sync...")
        for p in processes:
            try:
                if sys.platform == "win32":
                    subprocess.call(
                        ["taskkill", "/F", "/T", "/PID", str(p.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                else:
                    p.terminate()
            except Exception:
                pass
        sys.exit(exit_code)

    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    if is_dev:
        print("[*] Starting Backend in Development mode on http://127.0.0.1:8000...")
        backend_cmd = [
            sys.executable, "-m", "uvicorn", "main:app",
            "--host", "127.0.0.1", "--port", str(port), "--reload",
        ]
        p_backend = subprocess.Popen(backend_cmd, cwd=BACKEND_DIR, env=child_env)
        processes.append(p_backend)

        print("[*] Starting Vite Frontend dev server on http://localhost:5173...")
        npm_cmd = ["cmd.exe", "/c", "npm", "run", "dev"] if sys.platform == "win32" else ["npm", "run", "dev"]
        p_frontend = subprocess.Popen(npm_cmd, cwd=FRONTEND_DIR, env=child_env)
        processes.append(p_frontend)

        server_ready = False
        for _ in range(30):
            if p_backend.poll() is not None or p_frontend.poll() is not None:
                break
            if is_port_in_use(port) and is_port_in_use(5173):
                server_ready = True
                break
            time.sleep(0.4)

        if not server_ready:
            print("[ERROR] Failed to start backend (:8000) or Vite dev server (:5173). Check the logs above.")
            cleanup(exit_code=1)

        print("[*] Opening dev dashboard at http://localhost:5173 ...")
        webbrowser.open("http://localhost:5173")
    else:
        check_frontend_build()
        print(f"[*] Starting unified server on http://127.0.0.1:{port}...")
        backend_cmd = [
            sys.executable, "-m", "uvicorn", "main:app",
            "--host", "127.0.0.1", "--port", str(port),
        ]
        p_backend = subprocess.Popen(backend_cmd, cwd=BACKEND_DIR, env=child_env)
        processes.append(p_backend)

        server_ready = False
        for _ in range(30):
            if p_backend.poll() is not None:
                break
            if is_port_in_use(port):
                server_ready = True
                break
            time.sleep(0.4)

        if not server_ready:
            print(f"[ERROR] Backend server failed to start on http://127.0.0.1:{port}. Check the logs above.")
            cleanup(exit_code=1)

        url = f"http://127.0.0.1:{port}"
        print(f"[+] Server is running at {url}")
        print("[+] Opening your web browser...")
        webbrowser.open(url)

    print()
    print("=" * 68)
    print("   Application is active! Keep this window open while using.")
    print("   To stop the server, press Ctrl + C or close this window.")
    print("=" * 68)
    print()

    try:
        while True:
            time.sleep(1)
            for p in processes:
                if p.poll() is not None:
                    print(f"[!] Process {p.pid} exited.")
                    cleanup()
    except KeyboardInterrupt:
        cleanup()


if __name__ == "__main__":
    main()
