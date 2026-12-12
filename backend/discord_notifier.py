"""
Non-blocking Discord Webhook progress notifier for Clean Sync.

Posts one Studio-styled embed when a transfer starts and edits that same Discord
message live (`PATCH .../messages/{id}`) every ~12 seconds until completion or failure,
optionally mentioning a configured Discord User ID when finished.
"""

from __future__ import annotations

import os
import queue
import re
import socket
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlparse

import requests

ALLOWED_WEBHOOK_HOSTS = frozenset({
    "discord.com",
    "discordapp.com",
    "ptb.discord.com",
    "canary.discord.com",
})

_DISCORD_USER_ID_RE = re.compile(r"^\d{15,22}$")


def validate_discord_webhook_url(url: str) -> str:
    """Validate and normalize a Discord webhook URL (empty string clears it)."""
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https":
        raise ValueError("Discord Webhook URL must use https://.")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_WEBHOOK_HOSTS:
        raise ValueError("Discord Webhook URL host must be discord.com or discordapp.com.")
    parts = [p for p in (parsed.path or "").split("/") if p]
    # Expect /api/webhooks/{id}/{token} or /api/v10/webhooks/{id}/{token}
    has_webhooks = "webhooks" in parts
    if not has_webhooks or parts[0] != "api":
        raise ValueError("Discord Webhook URL must point to /api/webhooks/<id>/<token>.")
    wh_idx = parts.index("webhooks")
    if len(parts) < wh_idx + 3 or not parts[wh_idx + 1] or not parts[wh_idx + 2]:
        raise ValueError("Discord Webhook URL is missing webhook ID or token.")
    return f"https://{host}{parsed.path}".rstrip("/")


def validate_discord_user_id(user_id: str) -> str:
    """Validate an optional Discord numeric snowflake ID for completion pings."""
    cleaned = (user_id or "").strip()
    if not cleaned:
        return ""
    if not _DISCORD_USER_ID_RE.match(cleaned):
        raise ValueError("Discord User ID must be a 15-22 digit numeric ID.")
    return cleaned


def _progress_bar(percent: float, width: int = 16) -> str:
    pct = max(0.0, min(100.0, float(percent)))
    filled = int(round((pct / 100.0) * width))
    return ("█" * filled) + ("░" * (width - filled))


def _format_bytes(num_bytes: int) -> str:
    val = float(max(0, int(num_bytes or 0)))
    if val <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    idx = 0
    while val >= 1024.0 and idx < len(units) - 1:
        val /= 1024.0
        idx += 1
    if idx == 0 or val >= 100.0:
        return f"{val:.0f} {units[idx]}"
    return f"{val:.1f} {units[idx]}"


def _format_eta(seconds: Optional[float]) -> str:
    if seconds is None:
        return "—"
    try:
        s = int(round(float(seconds)))
    except (TypeError, ValueError):
        return "—"
    if s <= 0:
        return "—"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m}m"
    if m > 0:
        return f"{m}m {sec}s"
    return f"{sec}s"


def _job_display_title(job_type: str) -> str:
    titles = {
        "smart_sync": "Clean Sync · Smart Upload",
        "upload_drive": "Clean Sync · Google Drive Upload",
        "copy": "Clean Sync · Copy to Local",
        "delete": "Clean Sync · Card Cleanup",
    }
    return titles.get(job_type, f"Clean Sync · {job_type or 'Transfer'}")


def _embed_color(job_type: str, state: str) -> int:
    if state == "completed":
        return 0x4CC38A
    if state == "cancelled":
        return 0xD9A036
    if state == "error":
        return 0xE05A47
    if job_type == "upload_drive":
        return 0x8B5CF6
    if job_type == "smart_sync":
        return 0x4CC38A
    return 0x3B82F6


def _safe_basename(val: Optional[str]) -> str:
    if not val:
        return ""
    cleaned = str(val).replace("\\", "/").strip("/")
    return os.path.basename(cleaned) or cleaned


def build_job_embed(
    job_type: str,
    source_label: str,
    state: str,
    progress_data: Optional[Dict[str, Any]] = None,
    summary: Optional[str] = None,
    error: Optional[str] = None,
    host_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a Studio Black styled Discord embed dictionary for a Clean Sync job."""
    p = progress_data or {}
    pct = 100.0 if state == "completed" else max(0.0, min(100.0, float(p.get("percent") or 0.0)))
    bar = _progress_bar(pct)

    fields = []
    status_label = {
        "started": "Starting...",
        "running": p.get("phase") or "In Progress",
        "completed": "Completed",
        "cancelled": "Stopped",
        "error": "Failed",
    }.get(state, state.title())

    fields.append({
        "name": f"Progress ({status_label})",
        "value": f"`{bar}` **{pct:.1f}%**",
        "inline": False,
    })

    if state in ("started", "running"):
        speed = float(p.get("speed_mb_s") or 0.0)
        speed_txt = f"{speed:.1f} MB/s" if speed > 0 else "—"
        eta_txt = _format_eta(p.get("eta_seconds"))
        current = int(p.get("current") or 0)
        total = int(p.get("total") or 0)
        files_txt = f"{current} / {total}" if total > 0 else "Preparing"

        xferred = int(p.get("uploaded_bytes") or p.get("copied_bytes") or 0)
        total_b = int(p.get("total_bytes") or 0)
        vol_txt = f"{_format_bytes(xferred)} / {_format_bytes(total_b)}" if total_b > 0 else "—"

        fields.append({"name": "Speed & ETA", "value": f"{speed_txt} · {eta_txt}", "inline": True})
        fields.append({"name": "Files", "value": files_txt, "inline": True})
        fields.append({"name": "Volume", "value": vol_txt, "inline": True})

        curr_file = _safe_basename(p.get("current_file"))
        if curr_file:
            fields.append({"name": "Current File", "value": f"`{curr_file[:90]}`", "inline": False})

    if summary:
        fields.append({"name": "Summary", "value": summary[:1000], "inline": False})
    if error:
        fields.append({"name": "Error", "value": str(error)[:1000], "inline": False})

    machine = host_name or socket.gethostname()
    return {
        "title": _job_display_title(job_type),
        "description": f"**Source:** {source_label or 'Active Source'}",
        "color": _embed_color(job_type, state),
        "fields": fields,
        "footer": {"text": f"Clean Sync · {machine}"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def send_test_discord_notification(
    webhook_url: str,
    mention_user_id: str = "",
    http_post: Optional[Callable[..., Any]] = None,
) -> Tuple[bool, str]:
    """Send a one-off test embed to verify Discord webhook connectivity."""
    clean_url = validate_discord_webhook_url(webhook_url)
    if not clean_url:
        raise ValueError("Please enter a Discord Webhook URL first.")
    clean_uid = validate_discord_user_id(mention_user_id)

    poster = http_post or requests.post
    embed = build_job_embed(
        job_type="smart_sync",
        source_label="Clean Sync Test",
        state="completed",
        summary="Discord live progress embeds and completion alerts are connected.",
    )
    payload: Dict[str, Any] = {"embeds": [embed]}
    if clean_uid:
        payload["content"] = f"<@{clean_uid}> Clean Sync test notification connected."

    try:
        resp = poster(f"{clean_url}?wait=true", json=payload, timeout=8.0)
    except Exception as exc:
        return False, f"Failed to reach Discord: {exc}"

    status_code = getattr(resp, "status_code", 0)
    if 200 <= status_code < 300:
        return True, "Test notification sent to Discord."
    body_preview = (getattr(resp, "text", "") or "")[:200]
    return False, f"Discord returned HTTP {status_code}: {body_preview}"


class DiscordNotifier:
    """Thread-safe async worker posting and live-editing Discord embeds per job."""

    def __init__(
        self,
        settings_provider: Callable[[], Tuple[bool, str, str]],
        min_update_interval_s: float = 12.0,
        http_post: Optional[Callable[..., Any]] = None,
        http_patch: Optional[Callable[..., Any]] = None,
    ):
        self._settings_provider = settings_provider
        self._min_update_interval_s = max(1.0, float(min_update_interval_s))
        self._http_post = http_post or requests.post
        self._http_patch = http_patch or requests.patch
        self._queue: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue(maxsize=256)
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="CleanSyncDiscordNotifier",
        )
        self._thread.start()

    def _enqueue(self, item: Dict[str, Any], important: bool = False) -> None:
        if self._stop_event.is_set():
            return
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            if not important:
                return
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                pass

    def notify_job_started(
        self,
        job_id: str,
        job_type: str,
        source_label: str,
        detail: str = "",
    ) -> None:
        self._enqueue(
            {
                "kind": "start",
                "job_id": job_id,
                "job_type": job_type,
                "source_label": source_label,
                "detail": detail,
            },
            important=True,
        )

    def notify_job_progress(
        self,
        job_id: str,
        job_type: str,
        source_label: str,
        progress_data: Dict[str, Any],
    ) -> None:
        self._enqueue(
            {
                "kind": "progress",
                "job_id": job_id,
                "job_type": job_type,
                "source_label": source_label,
                "progress_data": dict(progress_data),
            },
            important=False,
        )

    def notify_job_finished(
        self,
        job_id: str,
        job_type: str,
        source_label: str,
        status: str,
        summary: str = "",
        error: Optional[str] = None,
    ) -> None:
        self._enqueue(
            {
                "kind": "finish",
                "job_id": job_id,
                "job_type": job_type,
                "source_label": source_label,
                "status": status,
                "summary": summary,
                "error": error,
            },
            important=True,
        )

    def stop(self) -> None:
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _get_active_config(self) -> Tuple[bool, str, str]:
        try:
            enabled, raw_url, raw_uid = self._settings_provider()
        except Exception:
            return False, "", ""
        if not enabled or not raw_url:
            return False, "", ""
        try:
            clean_url = validate_discord_webhook_url(raw_url)
            clean_uid = validate_discord_user_id(raw_uid or "")
        except ValueError:
            return False, "", ""
        if not clean_url:
            return False, "", ""
        return True, clean_url, clean_uid

    def _send_webhook(
        self,
        method: str,
        url: str,
        payload: Dict[str, Any],
        job_state: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        try:
            if method == "PATCH":
                resp = self._http_patch(url, json=payload, timeout=8.0)
            else:
                resp = self._http_post(url, json=payload, timeout=8.0)
        except Exception:
            return None

        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code == 429:
            retry_after = 5.0
            try:
                body = resp.json()
                retry_after = max(1.0, float(body.get("retry_after", 5.0)))
            except Exception:
                pass
            if job_state is not None:
                job_state["retry_after_until"] = time.monotonic() + retry_after
            return None

        if 200 <= status_code < 300:
            try:
                data = resp.json()
                if isinstance(data, dict) and data.get("id"):
                    return str(data["id"])
            except Exception:
                pass
        return None

    def _handle_event(self, ev: Dict[str, Any]) -> None:
        enabled, webhook_url, mention_uid = self._get_active_config()
        kind = ev.get("kind")
        job_id = str(ev.get("job_id") or "")
        if not job_id:
            return

        if not enabled:
            if kind == "finish":
                self._jobs.pop(job_id, None)
            return

        now = time.monotonic()
        job_type = str(ev.get("job_type") or "")
        source_label = str(ev.get("source_label") or "")

        if kind == "start":
            state: Dict[str, Any] = {
                "message_id": None,
                "webhook_url": webhook_url,
                "last_sent_mono": 0.0,
                "retry_after_until": 0.0,
                "last_progress": None,
            }
            self._jobs[job_id] = state
            embed = build_job_embed(
                job_type=job_type,
                source_label=source_label,
                state="started",
                summary=str(ev.get("detail") or "") or None,
            )
            msg_id = self._send_webhook("POST", f"{webhook_url}?wait=true", {"embeds": [embed]}, state)
            if msg_id:
                state["message_id"] = msg_id
            state["last_sent_mono"] = time.monotonic()
            return

        if kind == "progress":
            state = self._jobs.setdefault(
                job_id,
                {
                    "message_id": None,
                    "webhook_url": webhook_url,
                    "last_sent_mono": 0.0,
                    "retry_after_until": 0.0,
                    "last_progress": None,
                },
            )
            p_data = ev.get("progress_data") or {}
            state["last_progress"] = p_data

            if now < float(state.get("retry_after_until") or 0.0):
                return
            if (now - float(state.get("last_sent_mono") or 0.0)) < self._min_update_interval_s:
                return

            embed = build_job_embed(
                job_type=job_type,
                source_label=source_label,
                state="running",
                progress_data=p_data,
            )
            msg_id = state.get("message_id")
            if msg_id and state.get("webhook_url") == webhook_url:
                self._send_webhook(
                    "PATCH",
                    f"{webhook_url}/messages/{msg_id}",
                    {"embeds": [embed]},
                    state,
                )
            else:
                new_id = self._send_webhook(
                    "POST",
                    f"{webhook_url}?wait=true",
                    {"embeds": [embed]},
                    state,
                )
                if new_id:
                    state["message_id"] = new_id
                    state["webhook_url"] = webhook_url
            state["last_sent_mono"] = time.monotonic()
            return

        if kind == "finish":
            state = self._jobs.pop(job_id, None) or {}
            status = str(ev.get("status") or "completed")
            summary = str(ev.get("summary") or "")
            error = ev.get("error")
            embed = build_job_embed(
                job_type=job_type,
                source_label=source_label,
                state=status,
                progress_data=state.get("last_progress"),
                summary=summary or None,
                error=error,
            )
            msg_id = state.get("message_id")
            if msg_id and state.get("webhook_url") == webhook_url:
                self._send_webhook("PATCH", f"{webhook_url}/messages/{msg_id}", {"embeds": [embed]})
            else:
                self._send_webhook("POST", f"{webhook_url}?wait=true", {"embeds": [embed]})

            if mention_uid and status in ("completed", "error"):
                verb = "finished" if status == "completed" else "failed"
                note = f"<@{mention_uid}> Clean Sync ({source_label or job_type}) {verb}"
                if summary:
                    note += f": {summary[:180]}"
                elif error:
                    note += f": {str(error)[:180]}"
                self._send_webhook("POST", webhook_url, {"content": note})

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                ev = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if ev is None:
                break
            try:
                self._handle_event(ev)
            except Exception:
                pass
