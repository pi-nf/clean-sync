"""
Strictly read-only Tailscale remote monitoring HTTP server and mobile Studio Black dashboard.

Only GET/HEAD routes are served (`/` or `/remote` for HTML, `/api/remote/status` for sanitized JSON).
Every mutating or destructive endpoint remains strictly confined to the 127.0.0.1 desktop FastAPI app.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import socket
import subprocess
import sys
import threading
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qs, urlparse

import psutil

_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _is_tailscale_ipv4(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str.strip())
        return addr.version == 4 and addr in _TAILSCALE_CGNAT
    except ValueError:
        return False


def detect_tailscale_ipv4() -> Optional[str]:
    """Detect the active Tailscale IPv4 address (100.64.0.0/10) if present."""
    preferred_match: Optional[str] = None
    fallback_match: Optional[str] = None

    try:
        addrs_by_iface = psutil.net_if_addrs()
        stats_by_iface = psutil.net_if_stats()
    except Exception:
        addrs_by_iface = {}
        stats_by_iface = {}

    for iface_name, addrs in addrs_by_iface.items():
        st = stats_by_iface.get(iface_name)
        if st is not None and not st.isup:
            continue
        is_ts_iface = "tailscale" in iface_name.lower()
        for addr in addrs:
            if getattr(addr, "family", None) != socket.AF_INET:
                continue
            ip_val = getattr(addr, "address", "") or ""
            if _is_tailscale_ipv4(ip_val):
                if is_ts_iface:
                    preferred_match = ip_val
                    break
                if fallback_match is None:
                    fallback_match = ip_val
        if preferred_match:
            return preferred_match

    if fallback_match:
        return fallback_match

    # CLI fallback when adapter name isn't clearly labeled
    try:
        kwargs: Dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "timeout": 2.0,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(["tailscale", "ip", "-4"], **kwargs)
        if res.returncode == 0 and res.stdout:
            for line in res.stdout.splitlines():
                candidate = line.strip()
                if _is_tailscale_ipv4(candidate):
                    return candidate
    except Exception:
        pass

    return None


def sanitize_filename(val: Optional[str]) -> str:
    """Return only the leaf filename so raw local directory paths never leave localhost."""
    if not val:
        return ""
    cleaned = str(val).replace("\\", "/").strip("/")
    if not cleaned:
        return ""
    return os.path.basename(cleaned) or cleaned


MOBILE_DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <meta name="theme-color" content="#000000" />
  <title>Clean Sync · Remote Monitor</title>
  <style>
    :root {
      --bg: #000000;
      --surface: #0b0b0c;
      --card: #121214;
      --border: #27272a;
      --text: #ededed;
      --muted: #8e8e98;
      --dim: #71717a;
      --green: #4cc38a;
      --blue: #60a5fa;
      --purple: #a78bfa;
      --amber: #d9a036;
      --red: #e05a47;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      -webkit-font-smoothing: antialiased;
    }
    .wrap {
      max-width: 680px;
      margin: 0 auto;
      padding: 16px 14px 40px;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }
    .header {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 14px 16px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }
    .brand {
      display: flex;
      flex-direction: column;
      gap: 2px;
    }
    .brand-title {
      font-size: 14px;
      font-weight: 700;
      letter-spacing: 0.04em;
      text-transform: uppercase;
    }
    .brand-sub {
      font-size: 11px;
      color: var(--muted);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }
    .badge {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 10px;
      border-radius: 4px;
      border: 1px solid var(--border);
      background: var(--card);
      font-size: 11px;
      font-weight: 600;
      white-space: nowrap;
    }
    .dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--dim);
    }
    .dot.live { background: var(--green); }
    .dot.busy { background: var(--blue); }
    .dot.err { background: var(--red); }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 14px 16px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    .section-label {
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--muted);
      display: flex;
      align-items: center;
      justify-content: space-between;
    }
    .job-top {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 8px;
    }
    .job-title {
      font-size: 13px;
      font-weight: 600;
      color: var(--text);
    }
    .job-source {
      font-size: 11px;
      color: var(--muted);
      margin-top: 2px;
    }
    .pill {
      font-size: 10px;
      font-weight: 600;
      padding: 2px 7px;
      border-radius: 4px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--muted);
      white-space: nowrap;
      text-transform: uppercase;
    }
    .pill.green { color: var(--green); border-color: rgba(76, 195, 138, 0.35); }
    .pill.blue { color: var(--blue); border-color: rgba(96, 165, 250, 0.35); }
    .pill.purple { color: var(--purple); border-color: rgba(167, 139, 250, 0.35); }
    .pill.amber { color: var(--amber); border-color: rgba(217, 160, 54, 0.35); }
    .pill.red { color: var(--red); border-color: rgba(224, 90, 71, 0.35); }
    .bar-track {
      width: 100%;
      height: 7px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 4px;
      overflow: hidden;
    }
    .bar-fill {
      height: 100%;
      background: var(--blue);
      transition: width 0.35s ease;
    }
    .bar-fill.upload { background: var(--purple); }
    .bar-fill.green { background: var(--green); }
    .stats-grid {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 8px;
    }
    .stat-box {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 8px 10px;
    }
    .stat-k {
      font-size: 10px;
      color: var(--dim);
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }
    .stat-v {
      font-size: 13px;
      font-weight: 600;
      margin-top: 2px;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }
    .file-line {
      font-size: 11px;
      color: var(--muted);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .row-item {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 8px 10px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 4px;
      font-size: 12px;
      gap: 8px;
    }
    .token-row {
      display: flex;
      gap: 8px;
    }
    input {
      flex: 1;
      min-width: 0;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 9px 11px;
      color: var(--text);
      font-size: 13px;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      outline: none;
    }
    button {
      background: var(--text);
      color: var(--surface);
      border: 1px solid var(--text);
      border-radius: 4px;
      padding: 9px 14px;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
    }
    .btn-ghost {
      background: var(--surface);
      color: var(--muted);
      border-color: var(--border);
      padding: 5px 10px;
      font-size: 11px;
    }
    .empty {
      text-align: center;
      color: var(--muted);
      font-size: 12px;
      padding: 12px 4px;
    }
    .error-banner {
      background: rgba(224, 90, 71, 0.12);
      border: 1px solid rgba(224, 90, 71, 0.45);
      color: #fca5a5;
      border-radius: 4px;
      padding: 10px 12px;
      font-size: 12px;
    }
    .footer-note {
      text-align: center;
      font-size: 10px;
      color: var(--dim);
      padding-top: 4px;
    }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="header">
      <div class="brand">
        <div class="brand-title">Clean Sync · Remote</div>
        <div class="brand-sub" id="host-line">Connecting...</div>
      </div>
      <div class="badge" id="conn-badge">
        <span class="dot" id="conn-dot"></span>
        <span id="conn-text">Waiting</span>
      </div>
    </div>

    <div id="token-card" class="card" style="display:none;">
      <div class="section-label"><span>Remote Status Token Required</span></div>
      <div style="font-size:12px;color:var(--muted);">
        Paste the read-only Remote Status Token from Clean Sync &gt; Settings, or open the full bookmark URL.
      </div>
      <div class="token-row">
        <input id="token-input" type="password" placeholder="Paste remote_status_token" autocomplete="off" />
        <button id="token-save" type="button">Connect</button>
      </div>
    </div>

    <div id="err-box" class="error-banner" style="display:none;"></div>
    <div id="jobs-container"></div>
    <div id="queue-container"></div>
    <div id="storage-container"></div>
    <div id="last-container"></div>

    <div class="footer-note">
      Read-only Tailscale telemetry · Destructive controls remain localhost-only
      <span id="token-reset-wrap" style="display:none;"> · <button type="button" class="btn-ghost" id="change-token-btn">Token</button></span>
    </div>
  </div>

  <script>
    (function () {
      const STORAGE_KEY = 'cleansync_remote_token';
      const params = new URLSearchParams(window.location.search);
      const urlToken = (params.get('token') || '').trim();
      if (urlToken) {
        try { localStorage.setItem(STORAGE_KEY, urlToken); } catch (_) {}
      }

      function getToken() {
        if (urlToken) return urlToken;
        try { return (localStorage.getItem(STORAGE_KEY) || '').trim(); } catch (_) { return ''; }
      }

      function esc(v) {
        const s = String(v == null ? '' : v);
        return s.replace(/[&<>"']/g, function (c) {
          return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
      }

      function fmtBytes(n) {
        const b = Number(n) || 0;
        if (b <= 0) return '0 B';
        const units = ['B', 'KB', 'MB', 'GB', 'TB'];
        const idx = Math.min(units.length - 1, Math.floor(Math.log(b) / Math.log(1024)));
        const val = b / Math.pow(1024, idx);
        return (val >= 100 || idx === 0 ? val.toFixed(0) : val.toFixed(1)) + ' ' + units[idx];
      }

      function fmtEta(sec) {
        const s = Math.round(Number(sec) || 0);
        if (s <= 0) return '—';
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        const r = s % 60;
        if (h > 0) return h + 'h ' + m + 'm';
        if (m > 0) return m + 'm ' + r + 's';
        return r + 's';
      }

      const tokenCard = document.getElementById('token-card');
      const tokenInput = document.getElementById('token-input');
      const tokenSave = document.getElementById('token-save');
      const changeBtn = document.getElementById('change-token-btn');
      const tokenResetWrap = document.getElementById('token-reset-wrap');
      const errBox = document.getElementById('err-box');
      const hostLine = document.getElementById('host-line');
      const connDot = document.getElementById('conn-dot');
      const connText = document.getElementById('conn-text');
      const jobsEl = document.getElementById('jobs-container');
      const queueEl = document.getElementById('queue-container');
      const storageEl = document.getElementById('storage-container');
      const lastEl = document.getElementById('last-container');

      tokenSave.addEventListener('click', function () {
        const val = (tokenInput.value || '').trim();
        if (!val) return;
        try { localStorage.setItem(STORAGE_KEY, val); } catch (_) {}
        tokenCard.style.display = 'none';
        errBox.style.display = 'none';
        void poll();
      });

      changeBtn.addEventListener('click', function () {
        tokenCard.style.display = tokenCard.style.display === 'none' ? 'flex' : 'none';
      });

      function setConn(kind, label) {
        connDot.className = 'dot ' + kind;
        connText.textContent = label;
      }

      function render(data) {
        errBox.style.display = 'none';
        tokenCard.style.display = 'none';
        tokenResetWrap.style.display = 'inline';

        const host = data.host || 'Clean Sync PC';
        const ts = data.timestamp ? new Date(data.timestamp).toLocaleTimeString() : 'just now';
        hostLine.textContent = host + ' · Updated ' + ts;

        const jobs = Array.isArray(data.active_jobs) ? data.active_jobs : [];
        if (jobs.length > 0) {
          const pctStr = data.aggregate_percent != null ? ' · ' + data.aggregate_percent + '%' : '';
          setConn('busy', jobs.length + ' Active' + pctStr);
          jobsEl.innerHTML = jobs.map(function (j) {
            const pct = Math.max(0, Math.min(100, Number(j.percent) || 0));
            const isUpload = j.type === 'upload_drive';
            const pillClass = isUpload ? 'purple' : (j.type === 'smart_sync' ? 'green' : 'blue');
            const fillClass = isUpload ? 'upload' : (j.type === 'smart_sync' ? 'green' : '');
            const speed = Number(j.speed_mb_s) > 0 ? Number(j.speed_mb_s).toFixed(1) + ' MB/s' : '—';
            const filesStr = (j.total > 0) ? (j.current + ' / ' + j.total) : 'Scanning';
            const bytesStr = (j.total_bytes > 0) ? (fmtBytes(j.transferred_bytes) + ' / ' + fmtBytes(j.total_bytes)) : '—';
            return (
              '<div class="card">' +
                '<div class="section-label"><span>' + esc(j.title || j.type || 'Transfer') + '</span><span>' + pct.toFixed(1) + '%</span></div>' +
                '<div class="job-top">' +
                  '<div><div class="job-title">' + esc(j.source_label || 'Active Source') + '</div>' +
                  '<div class="job-source">' + esc(j.phase || 'Running') + (j.detail ? ' · ' + esc(j.detail) : '') + '</div></div>' +
                  '<span class="pill ' + pillClass + '">' + esc(j.type || 'job') + '</span>' +
                '</div>' +
                '<div class="bar-track"><div class="bar-fill ' + fillClass + '" style="width:' + pct + '%"></div></div>' +
                '<div class="stats-grid">' +
                  '<div class="stat-box"><div class="stat-k">Speed</div><div class="stat-v">' + esc(speed) + '</div></div>' +
                  '<div class="stat-box"><div class="stat-k">ETA</div><div class="stat-v">' + esc(fmtEta(j.eta_seconds)) + '</div></div>' +
                  '<div class="stat-box"><div class="stat-k">Files</div><div class="stat-v">' + esc(filesStr) + '</div></div>' +
                '</div>' +
                '<div class="file-line">' + esc(bytesStr) + (j.current_file ? ' · ' + esc(j.current_file) : '') + '</div>' +
              '</div>'
            );
          }).join('');
        } else {
          setConn('live', 'Idle');
          jobsEl.innerHTML = '<div class="card"><div class="section-label"><span>Status</span><span class="pill green">Idle</span></div><div class="empty">No active downloads or Google Drive uploads right now.</div></div>';
        }

        const queue = Array.isArray(data.upload_queue) ? data.upload_queue : [];
        if (queue.length > 0) {
          queueEl.innerHTML =
            '<div class="card"><div class="section-label"><span>Upload Queue</span><span>' + queue.length + ' waiting</span></div>' +
            queue.map(function (q, idx) {
              return '<div class="row-item"><span>#' + (idx + 1) + ' ' + esc(q.label || 'Source') + '</span><span class="pill">' + esc(q.file_count || 0) + ' files</span></div>';
            }).join('') +
            '</div>';
        } else {
          queueEl.innerHTML = '';
        }

        const st = data.local_save_storage;
        if (st && st.total_bytes > 0) {
          const usedPct = Math.max(0, Math.min(100, ((st.total_bytes - st.free_bytes) / st.total_bytes) * 100));
          storageEl.innerHTML =
            '<div class="card">' +
              '<div class="section-label"><span>Local Cache Disk Free</span><span>' + fmtBytes(st.free_bytes) + ' free / ' + fmtBytes(st.total_bytes) + '</span></div>' +
              '<div class="bar-track"><div class="bar-fill ' + (usedPct > 88 ? 'amber' : 'green') + '" style="width:' + usedPct.toFixed(1) + '%"></div></div>' +
            '</div>';
        } else {
          storageEl.innerHTML = '';
        }

        const last = data.last_completed_job;
        if (last) {
          const stClass = last.status === 'completed' ? 'green' : (last.status === 'cancelled' ? 'amber' : 'red');
          lastEl.innerHTML =
            '<div class="card">' +
              '<div class="section-label"><span>Last Job</span><span class="pill ' + stClass + '">' + esc(last.status || 'done') + '</span></div>' +
              '<div class="job-title">' + esc(last.source_label || last.type || 'Job') + '</div>' +
              '<div class="job-source">' + esc(last.summary || last.error || '') + '</div>' +
            '</div>';
        } else {
          lastEl.innerHTML = '';
        }
      }

      async function poll() {
        const tok = getToken();
        if (!tok) {
          setConn('err', 'No Token');
          tokenCard.style.display = 'flex';
          return;
        }
        try {
          const res = await fetch('/api/remote/status', {
            headers: { 'Authorization': 'Bearer ' + tok },
            cache: 'no-store'
          });
          if (res.status === 401) {
            setConn('err', 'Unauthorized');
            tokenCard.style.display = 'flex';
            errBox.textContent = 'Invalid Remote Status Token. Paste the current token from Clean Sync Settings.';
            errBox.style.display = 'block';
            return;
          }
          if (!res.ok) {
            throw new Error('HTTP ' + res.status);
          }
          const payload = await res.json();
          render(payload);
        } catch (err) {
          setConn('err', 'Offline');
          errBox.textContent = 'Could not reach Clean Sync (' + (err && err.message ? err.message : 'network error') + '). Ensure your PC and Tailscale are online.';
          errBox.style.display = 'block';
        }
      }

      void poll();
      setInterval(function () {
        if (!document.hidden) void poll();
      }, 2500);
      document.addEventListener('visibilitychange', function () {
        if (!document.hidden) void poll();
      });
    })();
  </script>
</body>
</html>
"""


class _ReadOnlyMonitorHandler(BaseHTTPRequestHandler):
    """HTTP handler serving strictly read-only GET/HEAD status JSON and mobile HTML."""

    server_version = "CleanSyncRemoteMonitor/1.0"

    def __init__(
        self,
        *args: Any,
        status_provider: Callable[[], Dict[str, Any]],
        token_provider: Callable[[], str],
        **kwargs: Any,
    ):
        self._status_provider = status_provider
        self._token_provider = token_provider
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, code: int, payload: Dict[str, Any], head_only: bool = False) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not head_only:
            self.wfile.write(raw)

    def _send_html(self, code: int, html: str, head_only: bool = False) -> None:
        raw = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if not head_only:
            self.wfile.write(raw)

    def _extract_token(self, parsed_query: str) -> str:
        auth_header = (self.headers.get("Authorization") or "").strip()
        if auth_header.lower().startswith("bearer "):
            return auth_header[7:].strip()
        qs = parse_qs(parsed_query)
        vals = qs.get("token")
        return vals[0].strip() if vals else ""

    def _handle_read(self, head_only: bool = False) -> None:
        parsed = urlparse(self.path)
        path = parsed.path or "/"

        if path in ("/", "/remote"):
            self._send_html(200, MOBILE_DASHBOARD_HTML, head_only=head_only)
            return

        if path == "/api/remote/status":
            expected = (self._token_provider() or "").strip()
            candidate = self._extract_token(parsed.query)
            if not expected or not candidate or not hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8")):
                self._send_json(401, {"detail": "Missing or invalid remote status token."}, head_only=head_only)
                return
            try:
                payload = self._status_provider()
            except Exception as exc:
                self._send_json(500, {"detail": f"Status unavailable: {exc}"}, head_only=head_only)
                return
            self._send_json(200, payload, head_only=head_only)
            return

        self._send_json(404, {"detail": "Not found"}, head_only=head_only)

    def do_GET(self) -> None:  # noqa: N802
        self._handle_read(head_only=False)

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle_read(head_only=True)

    def _reject_mutating(self) -> None:
        self._send_json(405, {"detail": "Method not allowed: remote monitor is strictly read-only."})

    def do_POST(self) -> None:  # noqa: N802
        self._reject_mutating()

    def do_PUT(self) -> None:  # noqa: N802
        self._reject_mutating()

    def do_PATCH(self) -> None:  # noqa: N802
        self._reject_mutating()

    def do_DELETE(self) -> None:  # noqa: N802
        self._reject_mutating()


class _ReuseAddrThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class RemoteMonitorServer:
    """Lifecycle-managed read-only HTTP status server for Tailscale / mobile monitoring."""

    def __init__(
        self,
        status_provider: Callable[[], Dict[str, Any]],
        token_provider: Callable[[], str],
    ):
        self._status_provider = status_provider
        self._token_provider = token_provider
        self._lock = threading.Lock()
        self._server: Optional[_ReuseAddrThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._enabled: bool = False
        self._port: int = 8765
        self._bound_host: Optional[str] = None
        self._tailscale_ip: Optional[str] = None
        self._last_error: Optional[str] = None

    def _stop_locked(self) -> None:
        srv = self._server
        thr = self._thread
        self._server = None
        self._thread = None
        self._bound_host = None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        if thr is not None and thr.is_alive():
            thr.join(timeout=2.0)

    def start(self, port: int = 8765, bind_host: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            self._stop_locked()
            self._enabled = True
            ts_ip = detect_tailscale_ipv4()
            self._tailscale_ip = ts_ip
            target_host = (bind_host or "").strip() or ts_ip or "127.0.0.1"
            self._last_error = (
                "Tailscale interface not detected; bound to 127.0.0.1 only."
                if (not bind_host and not ts_ip)
                else None
            )

            handler_cls = partial(
                _ReadOnlyMonitorHandler,
                status_provider=self._status_provider,
                token_provider=self._token_provider,
            )
            try:
                srv = _ReuseAddrThreadingHTTPServer((target_host, int(port)), handler_cls)
            except OSError as exc:
                self._port = int(port)
                self._last_error = f"Could not bind {target_host}:{port} ({exc})"
                return self._info_locked()

            actual_port = int(srv.server_address[1])
            self._server = srv
            self._port = actual_port
            self._bound_host = target_host
            self._thread = threading.Thread(
                target=srv.serve_forever,
                kwargs={"poll_interval": 0.25},
                daemon=True,
                name="CleanSyncRemoteMonitor",
            )
            self._thread.start()
            return self._info_locked()

    def stop(self) -> None:
        with self._lock:
            self._enabled = False
            self._last_error = None
            self._stop_locked()

    def sync(self, enabled: bool, port: int = 8765, bind_host: Optional[str] = None) -> Dict[str, Any]:
        if not enabled:
            self.stop()
            with self._lock:
                self._port = int(port)
                return self._info_locked()

        with self._lock:
            ts_ip = detect_tailscale_ipv4()
            desired_host = (bind_host or "").strip() or ts_ip or "127.0.0.1"
            already_running = (
                self._server is not None
                and self._thread is not None
                and self._thread.is_alive()
                and self._port == int(port)
                and self._bound_host == desired_host
            )
            if already_running:
                self._enabled = True
                self._tailscale_ip = ts_ip
                return self._info_locked()

        return self.start(port=port, bind_host=bind_host)

    def _info_locked(self) -> Dict[str, Any]:
        running = bool(self._server is not None and self._thread is not None and self._thread.is_alive())
        ts_ip = self._tailscale_ip or detect_tailscale_ipv4()
        self._tailscale_ip = ts_ip
        tok = (self._token_provider() or "").strip()
        host_for_url = self._bound_host or ts_ip or "127.0.0.1"
        port_val = int(self._port or 8765)
        base_url = f"http://{host_for_url}:{port_val}"
        return {
            "enabled": self._enabled,
            "running": running,
            "port": port_val,
            "bound_host": self._bound_host or "",
            "tailscale_ip": ts_ip or "",
            "token": tok,
            "api_url": f"{base_url}/api/remote/status",
            "mobile_url": f"{base_url}/?token={tok}" if tok else f"{base_url}/",
            "last_error": self._last_error,
        }

    def get_info(self) -> Dict[str, Any]:
        with self._lock:
            return self._info_locked()
