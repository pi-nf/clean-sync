import os
import io
import re
import json
import time
import uuid
import random
import hashlib
import threading
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlparse
from typing import Dict, Any, List, Optional, Callable, Tuple
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from requests.adapters import HTTPAdapter

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

try:
    from .database import (
        batch_upsert_gdrive_files,
        finalize_gdrive_crawl,
        upsert_gdrive_file,
        update_card_file_status,
        record_gdrive_upload_match,
        get_verified_local_copy_path,
        get_card_file_md5,
        get_card_files_list,
        set_gdrive_folder_ids,
        add_log,
        get_setting,
        get_gdrive_folder_ids,
        get_gdrive_save_folder_id,
        clean_path,
        is_path_within,
        normalize_abs_key,
        normalize_rel_path,
    )
except ImportError:
    from database import (
        batch_upsert_gdrive_files,
        finalize_gdrive_crawl,
        upsert_gdrive_file,
        update_card_file_status,
        record_gdrive_upload_match,
        get_verified_local_copy_path,
        get_card_file_md5,
        get_card_files_list,
        set_gdrive_folder_ids,
        add_log,
        get_setting,
        get_gdrive_folder_ids,
        get_gdrive_save_folder_id,
        clean_path,
        is_path_within,
        normalize_abs_key,
        normalize_rel_path,
    )

try:
    from .app_paths import get_data_dir
    from .camera_routing import (
        is_per_camera_routing_enabled,
        resolve_camera_route_name,
        sanitize_route_segment,
    )
    from .receipts import write_verification_receipt
except ImportError:
    from app_paths import get_data_dir
    from camera_routing import (
        is_per_camera_routing_enabled,
        resolve_camera_route_name,
        sanitize_route_segment,
    )
    from receipts import write_verification_receipt

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_DATA_DIR = get_data_dir()
CREDENTIALS_PATH = os.path.join(_DATA_DIR, "credentials.json")
TOKEN_PATH = os.path.join(_DATA_DIR, "token.json")
_token_file_lock = threading.Lock()

# SAFE SCOPES: Metadata read and per-file creation (NON-DESTRUCTIVE - No delete or trash)
SCOPES = [
    "https://www.googleapis.com/auth/drive.metadata.readonly",
    "https://www.googleapis.com/auth/drive.file",
]

CAMERA_EXTENSIONS = {
    ".CR3", ".CR2", ".CRW", ".ARW", ".SR2", ".NEF", ".NRW", ".RAF", ".DNG",
    ".ORF", ".RW2", ".PEF", ".SRW",
    ".MP4", ".MOV", ".MTS", ".M2TS", ".MXF", ".M4V", ".MKV", ".AVI",
    ".INSV", ".360", ".BRAW", ".CRM",
    ".WAV", ".MP3", ".M4A", ".AAC", ".FLAC",
    ".JPG", ".JPEG", ".HIF", ".HEIF", ".HEIC", ".PNG", ".TIF", ".TIFF", ".WEBP",
}

RETRYABLE_STATUS_CODES = {403, 429, 500, 502, 503, 504}

UPLOAD_SOCKET_BLOCKSIZE = 256 * 1024
UPLOAD_PROGRESS_NOTIFY_BYTES = 128 * 1024
UPLOAD_FILE_BUFFER_BYTES = 4 * 1024 * 1024
SPEED_WINDOW_SECONDS = 8.0
SPEED_STALL_TIMEOUT_SECONDS = 12.0
MULTIPART_MAX_BYTES = 5 * 1024 * 1024
CHUNKED_RESUMABLE_THRESHOLD = 32 * 1024 * 1024
UPLOAD_CONNECT_TIMEOUT_SECONDS = 30
UPLOAD_MULTIPART_READ_TIMEOUT_SECONDS = 120
UPLOAD_MEDIUM_READ_TIMEOUT_SECONDS = 180
UPLOAD_CHUNK_READ_TIMEOUT_SECONDS = 180
RESUMABLE_CHUNK_SIZE = 32 * 1024 * 1024
TARGETED_DUP_QUERY_MAX_FILES = 25


class _UploadCancelledError(Exception):
    pass


class _HighThroughputHTTPAdapter(HTTPAdapter):
    """HTTPAdapter configuring a larger urllib3 socket blocksize for high-throughput streaming."""

    def __init__(self, *args, blocksize: int = UPLOAD_SOCKET_BLOCKSIZE, **kwargs):
        self._blocksize = blocksize
        super().__init__(*args, **kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        pool_kwargs.setdefault("blocksize", self._blocksize)
        return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        proxy_kwargs.setdefault("blocksize", self._blocksize)
        return super().proxy_manager_for(proxy, **proxy_kwargs)


def _persist_credentials(creds: Credentials):
    """Thread-safely and atomically persists refreshed OAuth credentials to TOKEN_PATH."""
    with _token_file_lock:
        tmp_path = f"{TOKEN_PATH}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as tf:
                tf.write(creds.to_json())
            os.replace(tmp_path, TOKEN_PATH)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass


def _compute_file_md5(
    filepath: str,
    chunk_size: int = 4 * 1024 * 1024,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    hasher = hashlib.md5()
    with open(filepath, "rb", buffering=UPLOAD_FILE_BUFFER_BYTES) as f:
        while chunk := f.read(chunk_size):
            if cancel_event and cancel_event.is_set():
                raise _UploadCancelledError("Upload cancelled by user.")
            hasher.update(chunk)
    return hasher.hexdigest()


def _is_retryable_response(resp: requests.Response) -> bool:
    status = getattr(resp, "status_code", None)
    if status in {429, 500, 502, 503, 504}:
        return True
    if status == 403:
        body_text = (getattr(resp, "text", None) or "").lower()
        if "storagequotaexceeded" in body_text or "insufficientpermissions" in body_text:
            return False
        if any(r in body_text for r in ("ratelimitexceeded", "userratelimitexceeded", "quotaexceeded", "backenderror")):
            return True
    return False


def _parse_retry_after(resp: Optional[requests.Response]) -> Optional[float]:
    if resp is None:
        return None
    raw = resp.headers.get("Retry-After")
    if not raw:
        return None
    raw = str(raw).strip()
    try:
        secs = float(raw)
        return max(0.5, min(60.0, secs))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        return max(0.5, min(60.0, delta))
    except Exception:
        return None


def _choose_worker_count(files_to_stream: List[Dict[str, Any]]) -> int:
    if not files_to_stream:
        return 1
    n = len(files_to_stream)
    configured = get_setting("gdrive_upload_workers", None)
    if configured is not None:
        try:
            w = int(configured)
            if w > 0:
                return max(1, min(8, w, n))
        except (TypeError, ValueError):
            pass
    avg_size = sum(item.get("actual_size", 0) for item in files_to_stream) / n
    if avg_size <= 10 * 1024 * 1024:
        target = 6
    elif avg_size <= 100 * 1024 * 1024:
        target = 5
    else:
        target = 4
    return max(1, min(target, n))


def _is_retryable_http_error(err: HttpError) -> bool:
    status = getattr(err.resp, "status", None)
    if status in {429, 500, 502, 503, 504}:
        return True
    if status == 403:
        body_text = ""
        try:
            body_text = (err.content or b"").decode("utf-8", errors="ignore").lower()
        except Exception:
            pass
        if any(r in body_text for r in ("ratelimitexceeded", "userratelimitexceeded", "quotaexceeded", "backenderror")):
            return True
    return False


def _execute_drive_request_with_backoff(request_builder: Callable[[], Any], max_retries: int = 5) -> Any:
    """Executes a Google Drive API request with exponential backoff on 403-rate-limit/429/5xx/transient errors."""
    attempt = 0
    while True:
        try:
            return request_builder().execute()
        except HttpError as err:
            if attempt < max_retries and _is_retryable_http_error(err):
                delay = min(30.0, (2 ** attempt) * 0.8 + random.uniform(0.0, 0.4))
                attempt += 1
                time.sleep(delay)
                continue
            raise
        except (OSError, ConnectionError, TimeoutError) as err:
            if attempt < max_retries:
                delay = min(30.0, (2 ** attempt) * 0.8 + random.uniform(0.0, 0.4))
                attempt += 1
                time.sleep(delay)
                continue
            raise err


def _get_or_create_child_folder(service: Any, parent_id: str, folder_name: str) -> str:
    """Find or create a non-trashed subfolder named ``folder_name`` under ``parent_id``."""
    safe_name = sanitize_route_segment(folder_name)
    if not safe_name or not parent_id:
        return parent_id
    escaped_name = _escape_drive_query_literal(safe_name)
    escaped_parent = _escape_drive_query_literal(parent_id)
    q = (
        f"'{escaped_parent}' in parents "
        f"and name = '{escaped_name}' "
        "and mimeType = 'application/vnd.google-apps.folder' "
        "and trashed = false"
    )
    res = _execute_drive_request_with_backoff(
        lambda: service.files().list(
            q=q,
            fields="files(id, name)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
    )
    existing = res.get("files", [])
    if existing:
        return existing[0]["id"]
    meta = {
        "name": safe_name,
        "mimeType": "application/vnd.google-apps.folder",
        "parents": [parent_id],
    }
    created = _execute_drive_request_with_backoff(
        lambda: service.files().create(body=meta, fields="id", supportsAllDrives=True)
    )
    cid = created.get("id")
    return cid or parent_id


def get_media_mimetype(filename: str) -> str:
    _, ext = os.path.splitext(filename)
    ext_u = ext.upper()
    if ext_u in [".JPG", ".JPEG"]:
        return "image/jpeg"
    elif ext_u == ".PNG":
        return "image/png"
    elif ext_u in [".HIF", ".HEIF"]:
        return "image/heif"
    elif ext_u == ".HEIC":
        return "image/heic"
    elif ext_u in [".TIF", ".TIFF"]:
        return "image/tiff"
    elif ext_u == ".WEBP":
        return "image/webp"
    elif ext_u == ".MP4":
        return "video/mp4"
    elif ext_u == ".MOV":
        return "video/quicktime"
    elif ext_u == ".MKV":
        return "video/x-matroska"
    elif ext_u == ".AVI":
        return "video/x-msvideo"
    elif ext_u == ".M4V":
        return "video/x-m4v"
    elif ext_u == ".WAV":
        return "audio/wav"
    elif ext_u == ".MP3":
        return "audio/mpeg"
    elif ext_u == ".M4A":
        return "audio/mp4"
    elif ext_u == ".AAC":
        return "audio/aac"
    elif ext_u == ".FLAC":
        return "audio/flac"
    return "application/octet-stream"


def is_media_filename(filename: str, size: Optional[int] = None) -> bool:
    if not filename:
        return False
    fname = filename.strip()
    fname_lower = fname.lower()

    if fname.startswith(".$") or fname.startswith("._") or fname.startswith("."):
        return False
    if fname_lower.startswith("$i") or fname_lower.startswith("$r"):
        return False

    if size is not None and size < 1024:
        return False

    _, ext = os.path.splitext(fname)
    return ext.upper() in CAMERA_EXTENSIONS


def _is_valid_drive_media_item(item: Dict[str, Any]) -> bool:
    """
    Validates a Google Drive API file object for camera media indexing:
    - Excludes trashed items, Drive shortcuts, and Google Workspace virtual docs.
    - Excludes explicitly non-owned/shared items (`ownedByMe is False`).
    - Requires a real positive byte size >= 1024 and non-empty `md5Checksum`.
    """
    if not isinstance(item, dict):
        return False
    if item.get("trashed") is True:
        return False
    mime = (item.get("mimeType") or "").strip().lower()
    if mime.startswith("application/vnd.google-apps."):
        return False
    if item.get("ownedByMe") is False:
        return False

    raw_size = item.get("size")
    if raw_size is None:
        return False
    try:
        fsize = int(raw_size)
    except (TypeError, ValueError):
        return False
    if fsize < 1024:
        return False

    if not (item.get("md5Checksum") or "").strip():
        return False

    return is_media_filename(item.get("name", ""), fsize)


def _escape_drive_query_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def parse_gdrive_folder_id(input_str: str) -> str:
    """Extracts clean Google Drive folder ID from a URL or raw ID string."""
    if not input_str:
        return ""
    val = input_str.strip()
    match = re.search(r"folders/([a-zA-Z0-9_-]+)", val)
    if match:
        return match.group(1)
    match_id = re.search(r"[?&]id=([a-zA-Z0-9_-]+)", val)
    if match_id:
        return match_id.group(1)
    if re.fullmatch(r"[a-zA-Z0-9_-]+", val):
        return val
    return ""


def clean_and_verify_token() -> Optional[Credentials]:
    """
    Checks token.json under _token_file_lock. If it exists but does not contain the exact
    required non-destructive scopes, deletes token.json so the user can re-authenticate.
    """
    with _token_file_lock:
        if not os.path.exists(TOKEN_PATH):
            return None

        should_remove = False
        stored_scopes: Any = []
        try:
            with open(TOKEN_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            stored_scopes = data.get("scopes", [])
            if not isinstance(stored_scopes, list) or set(stored_scopes) != set(SCOPES):
                should_remove = True
        except Exception as e:
            add_log("WARNING", f"Error checking token scopes: {e}")
            should_remove = True

        if should_remove:
            if stored_scopes:
                add_log("WARNING", f"Purging cached token with unexpected/outdated scopes: {stored_scopes}")
            try:
                os.remove(TOKEN_PATH)
            except OSError:
                pass
    return None


def get_drive_credentials() -> Optional[Credentials]:
    """Load or refresh stored user credentials with strict exact-scope check."""
    clean_and_verify_token()

    with _token_file_lock:
        if not os.path.exists(TOKEN_PATH):
            return None

        try:
            creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
        except Exception as e:
            add_log("WARNING", f"Failed loading token.json: {e}")
            return None

    if set(creds.scopes or []) != set(SCOPES):
        add_log("WARNING", f"Refusing credentials with unexpected scopes: {creds.scopes}")
        return None

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _persist_credentials(creds)
        except Exception as e:
            add_log("WARNING", f"Failed refreshing token: {e}")
            return None

    if creds and creds.valid:
        return creds
    return None


def _format_drive_request_error(exc: Exception) -> str:
    """Convert raw urllib3/requests network exceptions into concise user-facing error text."""
    msg_lower = str(exc).lower()
    if isinstance(exc, requests.Timeout) or "timed out" in msg_lower:
        return "Connection to Google Drive timed out. Check your internet connection and try again."
    if (
        isinstance(exc, requests.ConnectionError)
        or "nameresolutionerror" in msg_lower
        or "failed to resolve" in msg_lower
        or "name or service not known" in msg_lower
        or "getaddrinfo failed" in msg_lower
    ):
        return "Cannot reach Google Drive (DNS/network connection failed). Check your internet connection and try again."
    return f"Google Drive connection error: {exc}"


class GDriveLiveVerifier:
    """
    Thread-safe, keep-alive Google Drive API verifier for batch live metadata/checksum checks.
    Reuses a single OAuth token and persistent HTTPS connection pool across worker threads.
    """

    def __init__(self, pool_size: int = 16, max_retries: int = 5):
        self._pool_size = pool_size
        self._max_retries = max_retries
        self._token_lock = threading.Lock()
        self._rate_lock = threading.Lock()
        self._creds: Optional[Credentials] = None
        self._auth_checked = False
        self._rate_limit_until = 0.0
        self._fatal_error: Optional[str] = None
        self._session = requests.Session()
        adapter = HTTPAdapter(
            pool_connections=pool_size,
            pool_maxsize=pool_size,
            max_retries=0,
        )
        self._session.mount("https://", adapter)

    def __enter__(self) -> "GDriveLiveVerifier":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass

    def _ensure_creds(self) -> Optional[Credentials]:
        with self._token_lock:
            if not self._auth_checked:
                self._creds = get_drive_credentials()
                self._auth_checked = True
            return self._creds

    def _get_valid_token(self) -> Optional[str]:
        creds = self._ensure_creds()
        if not creds:
            return None
        with self._token_lock:
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                _persist_credentials(creds)
            return creds.token if creds.valid else None

    def _refresh_token_locked(self, failed_token: Optional[str]) -> Optional[str]:
        creds = self._ensure_creds()
        if not creds or not creds.refresh_token:
            return None
        with self._token_lock:
            if creds.token and creds.token != failed_token and creds.valid:
                return creds.token
            creds.refresh(Request())
            _persist_credentials(creds)
            return creds.token if creds.valid else None

    def _wait_for_rate_limit(self) -> None:
        with self._rate_lock:
            remaining = self._rate_limit_until - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)

    def _note_rate_limit(self, delay: float) -> None:
        with self._rate_lock:
            self._rate_limit_until = max(self._rate_limit_until, time.monotonic() + delay)

    def get_fatal_error(self) -> Optional[str]:
        with self._rate_lock:
            return self._fatal_error

    def _set_fatal_error(self, message: str) -> None:
        with self._rate_lock:
            if self._fatal_error is None:
                self._fatal_error = message

    def fetch_metadata(self, file_id: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        if not file_id:
            return None, "Missing Google Drive file ID or card MD5 checksum."

        fatal = self.get_fatal_error()
        if fatal:
            return None, fatal

        try:
            token = self._get_valid_token()
        except Exception as e:
            err_lower = str(e).lower()
            if isinstance(e, requests.RequestException) or any(
                kw in err_lower
                for kw in ("nameresolutionerror", "failed to resolve", "name or service not known", "getaddrinfo failed", "connection", "timed out")
            ):
                msg = _format_drive_request_error(e)
            else:
                msg = f"Google Drive authentication failed: {e}"
            self._set_fatal_error(msg)
            return None, msg

        if not token:
            msg = "Google Drive is not authenticated — please connect in Settings and try again."
            self._set_fatal_error(msg)
            return None, msg

        url = f"https://www.googleapis.com/drive/v3/files/{quote(file_id, safe='')}"
        params = {
            "fields": "id,name,size,md5Checksum,trashed,mimeType,ownedByMe",
            "supportsAllDrives": "true",
        }

        attempt = 0
        refreshed_401 = False
        max_net_retries = min(2, self._max_retries)
        while True:
            fatal = self.get_fatal_error()
            if fatal:
                return None, fatal
            self._wait_for_rate_limit()
            try:
                resp = self._session.get(
                    url,
                    params=params,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=(10, 30),
                )
            except requests.RequestException as e:
                if attempt < max_net_retries:
                    delay = min(10.0, (2 ** attempt) * 0.8 + random.uniform(0.0, 0.3))
                    attempt += 1
                    time.sleep(delay)
                    fatal = self.get_fatal_error()
                    if fatal:
                        return None, fatal
                    continue
                clean_msg = _format_drive_request_error(e)
                self._set_fatal_error(clean_msg)
                return None, clean_msg

            if resp.status_code == 200:
                try:
                    return resp.json(), None
                except ValueError as e:
                    return None, f"Google Drive live verification failed for {file_id}: {e}"

            if resp.status_code == 401 and not refreshed_401:
                refreshed_401 = True
                try:
                    new_token = self._refresh_token_locked(token)
                except Exception as e:
                    err_lower = str(e).lower()
                    if isinstance(e, requests.RequestException) or any(
                        kw in err_lower
                        for kw in ("nameresolutionerror", "failed to resolve", "name or service not known", "getaddrinfo failed", "connection", "timed out")
                    ):
                        msg = _format_drive_request_error(e)
                    else:
                        msg = f"Google Drive authentication expired ({e}). Reconnect in Settings and try again."
                    self._set_fatal_error(msg)
                    return None, msg
                if new_token:
                    token = new_token
                    continue
                msg = "Google Drive authentication expired — please reconnect in Settings and try again."
                self._set_fatal_error(msg)
                return None, msg

            if resp.status_code == 404:
                return None, f"Google Drive file {file_id} was not found (404)."

            if attempt < self._max_retries and _is_retryable_response(resp):
                ra = _parse_retry_after(resp)
                delay = ra if ra is not None else min(30.0, (2 ** attempt) * 0.8 + random.uniform(0.0, 0.3))
                attempt += 1
                self._note_rate_limit(delay)
                time.sleep(delay)
                continue

            return None, f"Google Drive live verification failed for {file_id}: HTTP {resp.status_code}"

    def check_metadata_before_hash(self, file_id: str, expected_size: int) -> Tuple[Optional[str], Optional[str]]:
        """
        Fetches Drive metadata and validates existence, trashed status, byte size, and md5Checksum presence.
        Returns (remote_md5_lower, None) on pass so callers can fail fast before hashing local files.
        """
        if not file_id:
            return None, "Missing Google Drive file ID or card MD5 checksum."
        if expected_size is None or int(expected_size) <= 0:
            return None, "Invalid card file size for cloud verification."

        meta, err = self.fetch_metadata(file_id)
        if err is not None or meta is None:
            return None, err or f"Google Drive live verification failed for {file_id}."

        if meta.get("trashed"):
            return None, f"Google Drive file {file_id} is in Trash."

        mime = (meta.get("mimeType") or "").strip().lower()
        if mime.startswith("application/vnd.google-apps."):
            return None, f"Google Drive item {file_id} is not a downloadable binary file ({mime})."

        if meta.get("ownedByMe") is False:
            return None, f"Google Drive file {file_id} is not owned by this account (shared file)."

        remote_size_raw = meta.get("size")
        remote_md5 = (meta.get("md5Checksum") or "").strip().lower()
        if remote_size_raw is None:
            return None, f"Google Drive file {file_id} has no reported byte size."

        try:
            remote_size = int(remote_size_raw)
        except (TypeError, ValueError):
            return None, f"Google Drive file {file_id} reported invalid byte size."
        if remote_size <= 0 or remote_size != int(expected_size):
            return None, f"Google Drive size mismatch ({remote_size} != {expected_size})."

        if not remote_md5:
            return None, f"Google Drive MD5 mismatch (none != expected)."

        return remote_md5, None

    def verify_file(
        self,
        file_id: str,
        expected_size: int,
        expected_md5: str,
    ) -> Tuple[bool, Optional[str]]:
        if not file_id or not expected_md5:
            return False, "Missing Google Drive file ID or card MD5 checksum."

        remote_md5, err = self.check_metadata_before_hash(file_id, expected_size)
        if err is not None or not remote_md5:
            return False, err

        if remote_md5 != expected_md5.strip().lower():
            return False, f"Google Drive MD5 mismatch ({remote_md5} != {expected_md5})."

        return True, None


def verify_gdrive_file_live(
    file_id: str,
    expected_size: int,
    expected_md5: str,
) -> Tuple[bool, Optional[str]]:
    """
    Live-verifies a Google Drive file via Drive API before allowing cloud-only card deletion.
    Confirms the file exists, is not trashed, and matches exact byte size + md5Checksum.
    """
    with GDriveLiveVerifier() as verifier:
        return verifier.verify_file(file_id, expected_size, expected_md5)


def get_auth_status() -> Dict[str, Any]:
    """Check credentials file and OAuth token status."""
    has_credentials_file = os.path.exists(CREDENTIALS_PATH)
    creds = get_drive_credentials()
    is_authenticated = creds is not None and creds.valid
    user_email = ""

    if is_authenticated:
        service = None
        try:
            service = build("drive", "v3", credentials=creds)
            about = service.about().get(fields="user(emailAddress,displayName)").execute()
            user = about.get("user", {})
            user_email = user.get("emailAddress", "")
        except Exception:
            user_email = "Connected"
        finally:
            if service is not None and hasattr(service, "close"):
                try:
                    service.close()
                except Exception:
                    pass

    return {
        "credentials_configured": has_credentials_file,
        "credentials_path": CREDENTIALS_PATH,
        "authenticated": is_authenticated,
        "user_email": user_email,
        "can_upload": is_authenticated,
        "scopes": SCOPES,
    }


def run_oauth_flow() -> Dict[str, Any]:
    """Run interactive local server OAuth flow with metadata read and file upload scopes."""
    if not os.path.exists(CREDENTIALS_PATH):
        return {
            "success": False,
            "error": (
                f"credentials.json not found at {CREDENTIALS_PATH}. Please download OAuth client "
                "credentials from Google Cloud Console and place it in the backend folder."
            ),
        }

    try:
        flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_PATH, SCOPES)
        creds = flow.run_local_server(port=0, open_browser=True)
        if set(creds.scopes or []) != set(SCOPES):
            add_log("ERROR", f"OAuth returned unexpected scopes: {creds.scopes}")
            return {"success": False, "error": "OAuth returned unexpected scopes."}
        _persist_credentials(creds)
        add_log("INFO", "Google Drive OAuth authentication successful (Metadata read + safe upload).")
        return {"success": True, "message": "Authentication successful (Safe read + file upload mode)."}
    except Exception as e:
        add_log("ERROR", f"Google Drive OAuth failed: {e}")
        return {"success": False, "error": str(e)}


def revoke_auth():
    """Revoke and delete saved token."""
    with _token_file_lock:
        if os.path.exists(TOKEN_PATH):
            try:
                os.remove(TOKEN_PATH)
                add_log("INFO", "Google Drive authentication token removed.")
            except Exception as e:
                add_log("WARNING", f"Failed removing token.json: {e}")


def index_gdrive(
    folder_ids: Optional[List[str]] = None,
    search_entire_drive: bool = False,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """
    Crawls Google Drive to index camera media files (.CR3, .ARW, .RAF, .JPG, .MP4, etc.).
    - Uses crawl_id staging so existing cache is NOT wiped before crawling and is only
      swapped/pruned after the entire crawl succeeds cleanly.
    - Uses `elif cleaned_folder_ids:` so enabling `search_entire_drive` never crawls twice.
    - Retries transient 403/429/5xx errors with exponential backoff and propagates fatal errors.
    """
    creds = get_drive_credentials()
    if not creds:
        raise RuntimeError("Google Drive is not authenticated. Please authenticate in Settings.")

    service = build("drive", "v3", credentials=creds)
    try:
        if folder_ids is None:
            folder_ids = get_gdrive_folder_ids()

        cleaned_folder_ids = [parse_gdrive_folder_id(fid) for fid in folder_ids if parse_gdrive_folder_id(fid)]

        crawl_id = uuid.uuid4().hex
        total_files_indexed = 0
        batch_files: List[Dict[str, Any]] = []

        # 1. Search Entire Drive Mode (mutually exclusive with folder-only crawl)
        if search_entire_drive or len(cleaned_folder_ids) == 0:
            if progress_callback:
                progress_callback({
                    "type": "cloud_index_status",
                    "message": "Scanning entire Google Drive for camera media files...",
                })

            folder_id_set = set(cleaned_folder_ids)
            page_token: Optional[str] = None
            query = (
                "trashed = false and mimeType != 'application/vnd.google-apps.folder' "
                "and mimeType != 'application/vnd.google-apps.shortcut'"
            )

            while True:
                try:
                    tok = page_token
                    response = _execute_drive_request_with_backoff(
                        lambda: service.files().list(
                            q=query,
                            pageSize=1000,
                            fields=(
                                "nextPageToken, files(id, name, size, md5Checksum, mimeType, "
                                "parents, webViewLink, modifiedTime, ownedByMe, trashed)"
                            ),
                            pageToken=tok,
                            supportsAllDrives=True,
                            includeItemsFromAllDrives=True,
                        )
                    )
                except Exception as error:
                    add_log("ERROR", f"Google Drive API error scanning entire drive: {error}")
                    raise RuntimeError(f"Google Drive crawl aborted due to API error: {error}") from error

                items = response.get("files", [])
                for item in items:
                    if _is_valid_drive_media_item(item):
                        parents = item.get("parents") or []
                        matched_parent = next((p for p in parents if p in folder_id_set), None)
                        item["parentId"] = matched_parent or (parents[0] if parents else "entire_drive")
                        batch_files.append(item)
                        total_files_indexed += 1

                if len(batch_files) >= 500:
                    batch_upsert_gdrive_files(batch_files, crawl_id=crawl_id)
                    batch_files = []

                if progress_callback:
                    progress_callback({
                        "type": "cloud_index_progress",
                        "folders_visited": 1,
                        "folders_queued": 0,
                        "files_indexed": total_files_indexed,
                        "message": f"Discovered {total_files_indexed} camera files across Google Drive",
                    })

                page_token = response.get("nextPageToken")
                if not page_token:
                    break

        # 2. Specific Folders Recursive Traversal Mode
        elif cleaned_folder_ids:
            folders_to_visit: deque[str] = deque()
            folder_to_root_map: Dict[str, str] = {}
            visited_folders: set[str] = set()

            for fid in cleaned_folder_ids:
                try:
                    root_meta = _execute_drive_request_with_backoff(
                        lambda fid=fid: service.files().get(
                            fileId=fid,
                            fields="id,name,mimeType,trashed",
                            supportsAllDrives=True,
                        )
                    )
                except HttpError as error:
                    if getattr(error.resp, "status", None) == 404:
                        add_log("WARNING", f"Configured Google Drive folder '{fid}' was not found (404); skipping.")
                        continue
                    add_log("ERROR", f"Google Drive API error checking folder {fid}: {error}")
                    raise RuntimeError(f"Google Drive crawl aborted while checking folder '{fid}': {error}") from error
                except Exception as error:
                    add_log("ERROR", f"Google Drive API error checking folder {fid}: {error}")
                    raise RuntimeError(f"Google Drive crawl aborted while checking folder '{fid}': {error}") from error

                if isinstance(root_meta, dict):
                    if root_meta.get("trashed") is True:
                        add_log("WARNING", f"Configured Google Drive folder '{fid}' is in Trash; skipping.")
                        continue
                    root_mime = (root_meta.get("mimeType") or "").strip().lower()
                    if root_mime == "application/vnd.google-apps.shortcut":
                        add_log("WARNING", f"Configured Google Drive folder '{fid}' is a shortcut; skipping.")
                        continue

                folders_to_visit.append(fid)
                folder_to_root_map[fid] = fid

            if progress_callback:
                progress_callback({
                    "type": "cloud_index_status",
                    "message": f"Crawling {len(cleaned_folder_ids)} designated Google Drive folders...",
                })

            while folders_to_visit:
                current_folder = folders_to_visit.popleft()
                if current_folder in visited_folders:
                    continue
                visited_folders.add(current_folder)

                top_root_id = folder_to_root_map.get(current_folder, current_folder)
                page_token = None

                while True:
                    try:
                        query = f"'{_escape_drive_query_literal(current_folder)}' in parents and trashed = false"
                        tok = page_token
                        response = _execute_drive_request_with_backoff(
                            lambda: service.files().list(
                                q=query,
                                pageSize=1000,
                                fields=(
                                    "nextPageToken, files(id, name, size, md5Checksum, mimeType, "
                                    "parents, webViewLink, modifiedTime, ownedByMe, trashed)"
                                ),
                                pageToken=tok,
                                supportsAllDrives=True,
                                includeItemsFromAllDrives=True,
                            )
                        )
                    except Exception as error:
                        add_log("ERROR", f"Google Drive API error indexing folder {current_folder}: {error}")
                        raise RuntimeError(
                            f"Google Drive crawl aborted while indexing folder '{current_folder}': {error}"
                        ) from error

                    items = response.get("files", [])
                    for item in items:
                        if item.get("trashed") is True:
                            continue
                        mime = (item.get("mimeType") or "").strip().lower()
                        if mime == "application/vnd.google-apps.folder":
                            sub_id = item["id"]
                            if sub_id not in visited_folders:
                                folder_to_root_map[sub_id] = top_root_id
                                folders_to_visit.append(sub_id)
                        elif _is_valid_drive_media_item(item):
                            item["parentId"] = top_root_id
                            batch_files.append(item)
                            total_files_indexed += 1

                    if len(batch_files) >= 500:
                        batch_upsert_gdrive_files(batch_files, crawl_id=crawl_id)
                        batch_files = []

                    if progress_callback:
                        progress_callback({
                            "type": "cloud_index_progress",
                            "folders_visited": len(visited_folders),
                            "folders_queued": len(folders_to_visit),
                            "files_indexed": total_files_indexed,
                            "message": f"Crawling: {total_files_indexed} media files indexed ({len(visited_folders)} folders crawled)",
                        })

                    page_token = response.get("nextPageToken")
                    if not page_token:
                        break

        if batch_files:
            batch_upsert_gdrive_files(batch_files, crawl_id=crawl_id)

        # Crawl succeeded cleanly: prune stale cached entries from earlier crawls
        pruned_count = finalize_gdrive_crawl(crawl_id)
        add_log("INFO", f"Google Drive index completed: {total_files_indexed} camera files cached ({pruned_count} stale pruned).")
        return {
            "success": True,
            "total_files": total_files_indexed,
            "pruned_count": pruned_count,
        }
    finally:
        if hasattr(service, "close"):
            try:
                service.close()
            except Exception:
                pass


class ProgressHashingFileReader(io.RawIOBase):
    """
    A file-like reader that reads in 512 KB chunks, computes streaming MD5 on the fly,
    and reports byte progress via callback in 512 KB batches. Provides __len__ so
    requests sets Content-Length. Checks `cancel_event` cooperatively on each read.
    """

    def __init__(
        self,
        file_obj,
        total_size: int,
        on_read_callback: Callable[[int], None],
        cancel_event: Optional[threading.Event] = None,
    ):
        self.file_obj = file_obj
        self.total_size = total_size
        self.on_read_callback = on_read_callback
        self.cancel_event = cancel_event
        self.bytes_read = 0
        self._pending_notify = 0
        self.hasher = hashlib.md5()

    def _flush_notify(self, force: bool = False):
        if self._pending_notify >= UPLOAD_PROGRESS_NOTIFY_BYTES or (force and self._pending_notify > 0):
            pending = self._pending_notify
            self._pending_notify = 0
            self.on_read_callback(pending)

    def read(self, size=-1):
        if self.cancel_event and self.cancel_event.is_set():
            raise _UploadCancelledError("Upload cancelled by user.")
        chunk_size = UPLOAD_SOCKET_BLOCKSIZE if (size is None or size < 0) else min(size, UPLOAD_SOCKET_BLOCKSIZE)
        data = self.file_obj.read(chunk_size)
        if data:
            n = len(data)
            self.bytes_read += n
            self._pending_notify += n
            self.hasher.update(data)
            self._flush_notify(force=(self.bytes_read >= self.total_size))
        else:
            self._flush_notify(force=True)
        return data

    def readinto(self, b):
        if self.cancel_event and self.cancel_event.is_set():
            raise _UploadCancelledError("Upload cancelled by user.")
        chunk_size = min(len(b), UPLOAD_SOCKET_BLOCKSIZE)
        data = self.file_obj.read(chunk_size)
        if not data:
            self._flush_notify(force=True)
            return 0
        n = len(data)
        b[:n] = data
        self.bytes_read += n
        self._pending_notify += n
        self.hasher.update(data)
        self._flush_notify(force=(self.bytes_read >= self.total_size))
        return n

    def hexdigest(self) -> str:
        return self.hasher.hexdigest()

    def __len__(self):
        return self.total_size


class _MultipartUploadReader(io.RawIOBase):
    """
    Zero-copy streaming reader for multipart/related uploads: streams prefix_bytes,
    exact file_size bytes from file_obj (hashing & reporting progress on file bytes only),
    and suffix_bytes. Provides __len__ for Content-Length.
    """

    def __init__(
        self,
        prefix_bytes: bytes,
        file_obj,
        file_size: int,
        suffix_bytes: bytes,
        on_read_callback: Callable[[int], None],
        cancel_event: Optional[threading.Event] = None,
    ):
        self._prefix = prefix_bytes
        self.file_obj = file_obj
        self._file_size = file_size
        self._suffix = suffix_bytes
        self.on_read_callback = on_read_callback
        self.cancel_event = cancel_event
        self._prefix_len = len(prefix_bytes)
        self._suffix_len = len(suffix_bytes)
        self._total_len = self._prefix_len + file_size + self._suffix_len
        self._pos = 0
        self.bytes_read = 0
        self._pending_notify = 0
        self.hasher = hashlib.md5()

    def _flush_notify(self, force: bool = False):
        if self._pending_notify >= UPLOAD_PROGRESS_NOTIFY_BYTES or (force and self._pending_notify > 0):
            pending = self._pending_notify
            self._pending_notify = 0
            self.on_read_callback(pending)

    def read(self, size=-1):
        if self.cancel_event and self.cancel_event.is_set():
            raise _UploadCancelledError("Upload cancelled by user.")
        if size == 0:
            return b""
        limit = UPLOAD_SOCKET_BLOCKSIZE if (size is None or size < 0) else min(size, UPLOAD_SOCKET_BLOCKSIZE)
        if self._pos >= self._total_len:
            self._flush_notify(force=True)
            return b""

        if self._pos < self._prefix_len:
            end = min(self._prefix_len, self._pos + limit)
            data = self._prefix[self._pos:end]
            self._pos = end
            return data

        file_end = self._prefix_len + self._file_size
        if self._pos < file_end:
            to_read = min(limit, file_end - self._pos)
            data = self.file_obj.read(to_read)
            if not data:
                self._flush_notify(force=True)
                return b""
            n = len(data)
            self._pos += n
            self.bytes_read += n
            self._pending_notify += n
            self.hasher.update(data)
            self._flush_notify(force=(self.bytes_read >= self._file_size))
            return data

        suffix_offset = self._pos - file_end
        end = min(self._suffix_len, suffix_offset + limit)
        data = self._suffix[suffix_offset:end]
        self._pos += len(data)
        self._flush_notify(force=True)
        return data

    def readinto(self, b):
        data = self.read(len(b))
        if not data:
            return 0
        n = len(data)
        b[:n] = data
        return n

    def hexdigest(self) -> str:
        return self.hasher.hexdigest()

    def __len__(self):
        return self._total_len


class _ChunkHashingReader(io.RawIOBase):
    """
    Streams up to `chunk_size` bytes from the current file_obj position, updating an
    isolated MD5 hasher snapshot and reporting byte progress in 512 KB batches.
    """

    def __init__(
        self,
        file_obj,
        chunk_size: int,
        hasher,
        on_read_callback: Callable[[int], None],
        cancel_event: Optional[threading.Event] = None,
    ):
        self.file_obj = file_obj
        self.chunk_size = chunk_size
        self.hasher = hasher
        self.on_read_callback = on_read_callback
        self.cancel_event = cancel_event
        self.bytes_read = 0
        self._pending_notify = 0

    def _flush_notify(self, force: bool = False):
        if self._pending_notify >= UPLOAD_PROGRESS_NOTIFY_BYTES or (force and self._pending_notify > 0):
            pending = self._pending_notify
            self._pending_notify = 0
            self.on_read_callback(pending)

    def read(self, size=-1):
        if self.cancel_event and self.cancel_event.is_set():
            raise _UploadCancelledError("Upload cancelled by user.")
        remaining = self.chunk_size - self.bytes_read
        if remaining <= 0 or size == 0:
            self._flush_notify(force=True)
            return b""
        limit = UPLOAD_SOCKET_BLOCKSIZE if (size is None or size < 0) else min(size, UPLOAD_SOCKET_BLOCKSIZE)
        to_read = min(limit, remaining)
        data = self.file_obj.read(to_read)
        if data:
            n = len(data)
            self.bytes_read += n
            self._pending_notify += n
            self.hasher.update(data)
            self._flush_notify(force=(self.bytes_read >= self.chunk_size))
        else:
            self._flush_notify(force=True)
        return data

    def readinto(self, b):
        data = self.read(len(b))
        if not data:
            return 0
        n = len(data)
        b[:n] = data
        return n

    def __len__(self):
        return self.chunk_size


def _parse_range_end(range_header: Optional[str]) -> Optional[int]:
    if not range_header:
        return None
    match = re.match(r"^bytes=0-(\d+)$", range_header.strip())
    if not match:
        return None
    return int(match.group(1)) + 1


def _advance_hasher_from_file(
    fp,
    hasher,
    start_offset: int,
    end_offset: int,
    cancel_event: Optional[threading.Event] = None,
):
    if end_offset <= start_offset:
        return
    fp.seek(start_offset)
    remaining = end_offset - start_offset
    while remaining > 0:
        if cancel_event and cancel_event.is_set():
            raise _UploadCancelledError("Upload cancelled by user.")
        chunk = fp.read(min(UPLOAD_FILE_BUFFER_BYTES, remaining))
        if not chunk:
            raise ValueError(f"Unexpected EOF while advancing MD5 hasher ({start_offset}..{end_offset}).")
        hasher.update(chunk)
        remaining -= len(chunk)


def _is_verified_cloud_match(cf: Dict[str, Any]) -> bool:
    """True only when cached cloud match has non-empty matching card MD5 and Drive md5Checksum."""
    if cf.get("gdrive_status") != "MATCHED":
        return False
    card_md5 = (cf.get("md5") or "").strip().lower()
    drive_md5 = (cf.get("gdrive_md5") or "").strip().lower()
    return bool(card_md5 and drive_md5 and card_md5 == drive_md5)


def upload_files_to_gdrive(
    files_to_upload: Optional[List[str]] = None,
    card_path: Optional[str] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    graceful_stop_event: Optional[threading.Event] = None,
    camera_subfolder: Optional[str] = None,
) -> Dict[str, Any]:
    """
    High-Speed Concurrent Google Drive Uploader.
    - Distinguishes `files_to_upload is None` (all missing cloud files on active card) from
      `files_to_upload == []` (0 items) and never widens a non-matching explicit list.
    - Matches strictly by row id or normalized rel_path (no bare-filename fallback).
    - Reads from the physical source file by default; dynamically switches to a verified
      local copy when available without double-hashing up front.
    - Uses targeted duplicate queries for small batches and defers unhashed collision checks
      to the worker pool.
    - Uses single-request multipart uploads for small files (<= 5 MB), single-shot resumable
      for medium files, and true 32 MB chunked resumable with 308 offset recovery for large files.
    - Schedules largest files first (LPT) across adaptive worker concurrency with shared
      Retry-After backoff, 512 KB socket blocks, 4 MB file buffering, and atomic SQLite commits.
    """
    if files_to_upload is not None and len(files_to_upload) == 0:
        return {"uploaded_count": 0, "total_files": 0, "uploaded_bytes": 0, "errors": [], "cancelled": False}

    if not card_path:
        card_path = get_setting("cfx_path", "")
    card_path = clean_path(card_path)
    if not card_path or not os.path.isdir(card_path):
        raise ValueError("CFexpress card path is invalid or card is not mounted.")

    creds = get_drive_credentials()
    if not creds:
        raise RuntimeError("Google Drive is not authenticated. Please authenticate in Settings.")

    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _persist_credentials(creds)
        except Exception as e:
            add_log("WARNING", f"Failed refreshing OAuth token before upload: {e}")

    service = build("drive", "v3", credentials=creds)
    try:
        # 1. Target Folder Determination
        target_folder_id = get_gdrive_save_folder_id()
        if not target_folder_id:
            folder_ids = get_gdrive_folder_ids()
            cleaned_folder_ids = [parse_gdrive_folder_id(fid) for fid in folder_ids if parse_gdrive_folder_id(fid)]
            target_folder_id = cleaned_folder_ids[0] if cleaned_folder_ids else None

        if not target_folder_id:
            try:
                q = (
                    "mimeType = 'application/vnd.google-apps.folder' "
                    "and (name = 'Clean Sync Backups' or name = 'CFX Sync Backups') "
                    "and trashed = false"
                )
                res = _execute_drive_request_with_backoff(
                    lambda: service.files().list(q=q, fields="files(id, name)", spaces="drive")
                )
                existing = res.get("files", [])
                if existing:
                    preferred = [f for f in existing if f.get("name") == "Clean Sync Backups"]
                    chosen = preferred[0] if preferred else existing[0]
                    target_folder_id = chosen["id"]
                    chosen_name = chosen.get("name", "Clean Sync Backups")
                else:
                    chosen_name = "Clean Sync Backups"
                    meta = {
                        "name": chosen_name,
                        "mimeType": "application/vnd.google-apps.folder",
                    }
                    new_folder = _execute_drive_request_with_backoff(
                        lambda: service.files().create(body=meta, fields="id")
                    )
                    target_folder_id = new_folder.get("id")

                if target_folder_id:
                    set_gdrive_folder_ids([target_folder_id])
                    add_log("INFO", f"Created/Selected Google Drive destination folder '{chosen_name}' ({target_folder_id}).")
            except Exception as e:
                raise RuntimeError(f"No Google Drive folder configured and failed to auto-create 'Clean Sync Backups': {e}")

        if not target_folder_id:
            raise RuntimeError("No Google Drive destination folder configured. Please select one in Settings.")

        if camera_subfolder is not None:
            route_sub = sanitize_route_segment(camera_subfolder)
        elif is_per_camera_routing_enabled():
            route_sub = resolve_camera_route_name(card_path)
        else:
            route_sub = ""
        if route_sub:
            try:
                target_folder_id = _get_or_create_child_folder(service, target_folder_id, route_sub)
                add_log("INFO", f"Routing Google Drive upload to camera subfolder '{route_sub}' ({target_folder_id}).")
            except Exception as route_exc:
                add_log("WARNING", f"Could not create/select Drive camera subfolder '{route_sub}': {route_exc}")
        receipt_label = route_sub or resolve_camera_route_name(card_path)
        receipt_records: List[Dict[str, Any]] = []

        # 2. Candidate Files Selection (strictly scoped to active card_path, no bare-filename or widen fallback)
        card_files = get_card_files_list(card_path=card_path)
        target_files: List[Dict[str, Any]] = []

        if files_to_upload is not None:
            req_rels = {normalize_rel_path(p).lower() for p in files_to_upload if normalize_rel_path(p)}
            req_ids = {str(p).strip() for p in files_to_upload if str(p).strip().isdigit()}
            for cf in card_files:
                rp = normalize_rel_path(cf.get("rel_path", "")).lower()
                rid = str(cf.get("id", ""))
                if (rp in req_rels or (rid and rid in req_ids)) and not _is_verified_cloud_match(cf):
                    target_files.append(cf)
            if not target_files:
                return {
                    "uploaded_count": 0,
                    "total_files": 0,
                    "uploaded_bytes": 0,
                    "errors": ["No matching un-uploaded files found on the active card for the requested selection."],
                    "cancelled": False,
                }
        else:
            target_files = [cf for cf in card_files if not _is_verified_cloud_match(cf)]

        total_target_files = len(target_files)
        if total_target_files == 0:
            return {"uploaded_count": 0, "total_files": 0, "uploaded_bytes": 0, "errors": [], "cancelled": False}

        # 3. Source Path Resolution (fast non-blocking check; never double-hash multi-GB files up front)
        resolved_candidates: List[Dict[str, Any]] = []
        errors: List[str] = []
        card_root = card_path.rstrip("\\/") + os.sep

        def _should_stop_new_work() -> bool:
            return bool(
                (cancel_event and cancel_event.is_set())
                or (graceful_stop_event and graceful_stop_event.is_set())
            )

        for item in target_files:
            if _should_stop_new_work():
                break
            fname = item["filename"]
            rel_path = normalize_rel_path(item.get("rel_path", ""))
            if not rel_path:
                errors.append(f"Invalid empty relative path for {fname}")
                continue

            card_candidate = os.path.normpath(os.path.join(card_root, rel_path.replace("/", os.sep)))
            if not is_path_within(card_candidate, card_path):
                err_msg = f"Blocked unsafe relative path outside card root: {rel_path}"
                errors.append(err_msg)
                add_log("ERROR", err_msg)
                continue

            if os.path.isfile(card_candidate):
                card_size = os.path.getsize(card_candidate)
                source_path = card_candidate
                known_card_md5 = item.get("md5")

                # Prefer a distinct local_path ONLY if already cached & verified by size + MD5
                local_path = item.get("local_path")
                if local_path and os.path.isfile(local_path):
                    if normalize_abs_key(local_path) != normalize_abs_key(card_candidate):
                        local_md5 = (item.get("local_md5") or "").strip().lower()
                        if known_card_md5 and local_md5 and local_md5 == known_card_md5.strip().lower():
                            try:
                                if os.path.getsize(local_path) == card_size:
                                    source_path = local_path
                            except OSError:
                                source_path = card_candidate
            else:
                # Source file may have already been freed from external card after verified local copy
                local_path = item.get("local_path")
                known_card_md5 = (item.get("md5") or "").strip().lower()
                local_md5 = (item.get("local_md5") or "").strip().lower()
                expected_size = int(item.get("file_size") or 0)
                if (
                    local_path
                    and os.path.isfile(local_path)
                    and item.get("local_status") == "MATCHED"
                    and known_card_md5
                    and local_md5
                    and known_card_md5 == local_md5
                    and expected_size > 0
                    and os.path.getsize(local_path) == expected_size
                ):
                    card_size = expected_size
                    source_path = local_path
                else:
                    err_msg = f"Physical card file not found at {card_candidate}"
                    errors.append(err_msg)
                    add_log("WARNING", err_msg)
                    continue

            item["card_candidate"] = card_candidate
            item["source_path"] = source_path
            item["actual_size"] = card_size
            resolved_candidates.append(item)

        if not resolved_candidates or _should_stop_new_work():
            return {
                "uploaded_count": 0,
                "total_files": total_target_files,
                "uploaded_bytes": 0,
                "errors": errors,
                "cancelled": _should_stop_new_work(),
            }

        # 4. Pre-Upload Duplicate Query (targeted by filename for small batches, folder-wide for large batches)
        existing_map: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
        unique_names = sorted({item["filename"] for item in resolved_candidates})
        escaped_folder_id = _escape_drive_query_literal(target_folder_id)
        if 0 < len(unique_names) <= TARGETED_DUP_QUERY_MAX_FILES:
            escaped_names = [_escape_drive_query_literal(n) for n in unique_names]
            name_clauses = " or ".join(f"name = '{esc}'" for esc in escaped_names)
            dup_query = f"'{escaped_folder_id}' in parents and trashed = false and ({name_clauses})"
        else:
            dup_query = f"'{escaped_folder_id}' in parents and trashed = false"

        try:
            page_token = None
            while True:
                tok = page_token
                res = _execute_drive_request_with_backoff(
                    lambda: service.files().list(
                        q=dup_query,
                        fields="nextPageToken, files(id, name, size, md5Checksum, mimeType, ownedByMe, webViewLink, modifiedTime)",
                        pageSize=1000,
                        pageToken=tok,
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True,
                    )
                )
                for ef in res.get("files", []):
                    ef_mime = (ef.get("mimeType") or "").strip().lower()
                    if ef_mime.startswith("application/vnd.google-apps.") or ef.get("ownedByMe") is False:
                        continue
                    ef_name = ef.get("name", "").strip().lower()
                    ef_size = int(ef.get("size", -1)) if ef.get("size") else -1
                    existing_map.setdefault((ef_name, ef_size), []).append(ef)
                page_token = res.get("nextPageToken")
                if not page_token:
                    break
        except Exception as e:
            add_log("WARNING", f"Batch duplicate check query error for folder {target_folder_id}: {e}")
    finally:
        if hasattr(service, "close"):
            try:
                service.close()
            except Exception:
                pass

    files_to_stream: List[Dict[str, Any]] = []
    already_matched_count = 0
    already_matched_bytes = 0

    for item in resolved_candidates:
        if _should_stop_new_work():
            break
        fname = item["filename"]
        actual_size = item["actual_size"]
        key = (fname.lower(), actual_size)
        has_remote_candidate = key in existing_map

        matched_existing: Optional[Dict[str, Any]] = None
        src_md5 = item.get("md5")
        if has_remote_candidate and src_md5:
            for ef in existing_map[key]:
                ef_md5 = (ef.get("md5Checksum") or "").strip().lower()
                if ef_md5 and ef_md5 == src_md5.strip().lower():
                    matched_existing = ef
                    break

        if matched_existing is not None:
            drive_id = matched_existing["id"]
            drive_link = matched_existing.get("webViewLink")
            drive_md5 = matched_existing.get("md5Checksum")
            mime = get_media_mimetype(fname)

            updated_row = record_gdrive_upload_match(
                drive_id=drive_id,
                name=fname,
                size=actual_size,
                md5_checksum=drive_md5 or "",
                mime_type=mime,
                parent_id=target_folder_id,
                web_view_link=drive_link,
                modified_time=matched_existing.get("modifiedTime"),
                rel_path=item["rel_path"],
                card_path=card_path,
                row_id=item.get("id"),
                card_md5=src_md5,
            )
            if updated_row and progress_callback:
                progress_callback({"type": "file_status_updated", "file": updated_row})
            already_matched_count += 1
            already_matched_bytes += actual_size
        else:
            item["_has_remote_candidate"] = has_remote_candidate
            files_to_stream.append(item)

    # Largest Processing Time first (LPT): start huge videos early so tail workers aren't idle
    files_to_stream.sort(key=lambda x: x["actual_size"], reverse=True)
    has_dup_names = len({item["filename"] for item in files_to_stream}) < len(files_to_stream)
    for item in files_to_stream:
        item["_progress_key"] = item["rel_path"] if has_dup_names else item["filename"]

    total_stream_files = len(files_to_stream)
    total_bytes = sum(f["actual_size"] for f in files_to_stream) + already_matched_bytes
    total_files = len(resolved_candidates)

    if _should_stop_new_work():
        return {
            "uploaded_count": already_matched_count,
            "total_files": total_files,
            "uploaded_bytes": already_matched_bytes,
            "total_bytes": total_bytes,
            "errors": errors,
            "cancelled": True,
        }

    if total_stream_files == 0:
        add_log("INFO", f"All {total_files} files were already backed up in Google Drive (MD5 verified).")
        return {
            "uploaded_count": already_matched_count,
            "total_files": total_files,
            "uploaded_bytes": already_matched_bytes,
            "total_bytes": total_bytes,
            "errors": errors,
            "cancelled": False,
        }

    # 5. Thread-Safe Progress Tracker & Rolling 8-Second Speed Window + Heartbeat
    lock = threading.Lock()
    token_lock = threading.Lock()
    transferred_bytes = 0
    completed_stream_count = 0
    start_time = time.time()
    last_transfer_time = start_time
    last_broadcast_time = 0.0
    rate_limit_until = 0.0
    active_files: Dict[int, str] = {}
    file_uploaded_bytes: Dict[str, int] = {}
    file_total_bytes: Dict[str, int] = {}
    completed_files_set: set[str] = set()
    all_file_names = [item["_progress_key"] for item in files_to_stream]
    speed_records: deque[Tuple[float, int]] = deque([(start_time, 0)])

    def emit_progress(force: bool = False):
        nonlocal last_broadcast_time
        if not progress_callback:
            return
        now = time.time()
        payload: Optional[Dict[str, Any]] = None
        with lock:
            if not force and (now - last_broadcast_time < 0.25):
                return
            last_broadcast_time = now

            while len(speed_records) > 2 and (now - speed_records[1][0]) > SPEED_WINDOW_SECONDS:
                speed_records.popleft()

            if (
                transferred_bytes > 0
                and (now - last_transfer_time) <= SPEED_STALL_TIMEOUT_SECONDS
                and len(speed_records) >= 1
            ):
                anchor_t, anchor_b = speed_records[0]
                dt = max(0.25, now - anchor_t)
                db = max(0, transferred_bytes - anchor_b)
                speed_mb_s = round((db / (1024 * 1024)) / dt, 2)
            else:
                speed_mb_s = 0.0

            current_uploaded = already_matched_bytes + transferred_bytes
            active_list = list(active_files.values())
            is_graceful_stopping = bool(
                graceful_stop_event
                and graceful_stop_event.is_set()
                and not (cancel_event and cancel_event.is_set())
            )

            if is_graceful_stopping:
                active_unique = set(active_list)
                remaining = sum(
                    max(0, file_total_bytes.get(fn, 0) - file_uploaded_bytes.get(fn, 0))
                    for fn in active_unique
                )
                effective_total_bytes = current_uploaded + remaining
                effective_total_files = already_matched_count + completed_stream_count + len(active_list)
                effective_file_index = already_matched_count + completed_stream_count
                effective_file_list = [
                    fn for fn in all_file_names if fn in completed_files_set or fn in active_unique
                ]
            else:
                remaining = max(0, total_bytes - current_uploaded)
                effective_total_bytes = total_bytes
                effective_total_files = total_files
                effective_file_index = already_matched_count + completed_stream_count + len(active_list)
                effective_file_list = all_file_names

            eta = round(remaining / (speed_mb_s * 1024 * 1024)) if speed_mb_s > 0 else 0
            pct = round((current_uploaded / effective_total_bytes) * 100, 1) if effective_total_bytes > 0 else 100
            has_inflight = bool(active_list) or (
                completed_stream_count < total_stream_files and not is_graceful_stopping
            )
            if has_inflight and pct >= 99.5:
                pct = 99.4

            if active_list and remaining == 0:
                if len(active_list) == 1:
                    current_display = f"Finalizing {active_list[0]} with Google Drive..."
                else:
                    current_display = f"Finalizing {active_list[0]} (+{len(active_list) - 1} more)..."
            elif len(active_list) == 1:
                current_display = active_list[0]
            elif len(active_list) > 1:
                current_display = f"{active_list[0]} (+{len(active_list) - 1} more)"
            else:
                current_display = "Uploading..."

            file_percents = {}
            for fn in active_list:
                raw_fp = round(
                    (
                        min(max(1, file_total_bytes.get(fn, 1)), max(0, file_uploaded_bytes.get(fn, 0)))
                        / max(1, file_total_bytes.get(fn, 1))
                    )
                    * 100,
                    1,
                )
                if fn not in completed_files_set and raw_fp >= 99.5:
                    raw_fp = 99.4
                file_percents[fn] = raw_fp

            payload = {
                "type": "gdrive_upload_progress",
                "current_file": current_display,
                "file_list": effective_file_list,
                "active_files": active_list,
                "completed_files": list(completed_files_set),
                "file_percents": file_percents,
                "file_index": effective_file_index,
                "total_files": effective_total_files,
                "uploaded_bytes": current_uploaded,
                "total_bytes": effective_total_bytes,
                "speed_mb_s": speed_mb_s,
                "eta_seconds": eta,
                "percent": pct,
                "destination": "Google Drive",
            }
        if payload is not None:
            progress_callback(payload)

    def record_transfer_delta(fname: str, delta: int):
        nonlocal transferred_bytes, last_transfer_time
        if delta == 0:
            return
        now = time.time()
        should_emit = False
        with lock:
            file_uploaded_bytes[fname] = max(0, file_uploaded_bytes.get(fname, 0) + delta)
            transferred_bytes = max(0, transferred_bytes + delta)
            if delta > 0:
                last_transfer_time = now
                if not speed_records or (now - speed_records[-1][0] >= 0.1):
                    speed_records.append((now, transferred_bytes))
                    while len(speed_records) > 2 and (now - speed_records[1][0]) > SPEED_WINDOW_SECONDS:
                        speed_records.popleft()
            else:
                if speed_records:
                    adjusted = deque(
                        (t, min(transferred_bytes, max(0, b + delta)))
                        for t, b in speed_records
                    )
                    speed_records.clear()
                    speed_records.extend(adjusted)
                speed_records.append((now, transferred_bytes))
            if progress_callback and (now - last_broadcast_time >= 0.25):
                should_emit = True
        if should_emit:
            emit_progress(force=False)

    worker_count = _choose_worker_count(files_to_stream)

    if progress_callback:
        progress_callback({
            "type": "gdrive_upload_progress",
            "current_file": f"Starting {worker_count}-stream upload of {total_stream_files} files...",
            "file_list": all_file_names,
            "active_files": [],
            "completed_files": [],
            "file_percents": {},
            "file_index": already_matched_count,
            "total_files": total_files,
            "uploaded_bytes": already_matched_bytes,
            "total_bytes": total_bytes,
            "speed_mb_s": 0.0,
            "eta_seconds": 0,
            "percent": round((already_matched_bytes / total_bytes) * 100, 1) if total_bytes > 0 else 0,
            "destination": "Google Drive",
        })

    # 6. Persistent High-Throughput Requests Session managed via context manager.
    # Automatic urllib3 retries are disabled so non-rewindable streams never corrupt or hang;
    # retries are handled explicitly below by rewinding or querying 308 session offsets.
    with requests.Session() as session:
        adapter = _HighThroughputHTTPAdapter(
            pool_connections=12,
            pool_maxsize=12,
            max_retries=0,
            blocksize=UPLOAD_SOCKET_BLOCKSIZE,
        )
        session.mount("https://", adapter)

        def refresh_token_locked(failed_token: Optional[str] = None) -> str:
            with token_lock:
                if (
                    failed_token is not None
                    and creds.token
                    and creds.token != failed_token
                    and not creds.expired
                ):
                    return creds.token
                creds.refresh(Request())
                _persist_credentials(creds)
                return creds.token

        def get_valid_token() -> str:
            with token_lock:
                if creds.expired and creds.refresh_token:
                    creds.refresh(Request())
                    _persist_credentials(creds)
                return creds.token

        def _sleep_or_cancel(delay: float):
            if cancel_event:
                if cancel_event.wait(delay):
                    raise _UploadCancelledError("Upload cancelled by user.")
            else:
                time.sleep(delay)

        def _wait_for_rate_limit():
            with lock:
                remaining = rate_limit_until - time.monotonic()
            if remaining > 0:
                _sleep_or_cancel(remaining)

        def _note_rate_limit(delay: float):
            nonlocal rate_limit_until
            with lock:
                rate_limit_until = max(rate_limit_until, time.monotonic() + delay)

        def _compute_retry_delay(attempt_idx: int, resp: Optional[requests.Response] = None) -> float:
            ra = _parse_retry_after(resp)
            if ra is not None:
                return ra
            return min(30.0, (2 ** attempt_idx) * 0.8 + random.uniform(0.0, 0.3))

        def upload_worker(item_data: Dict[str, Any], worker_id: int):
            nonlocal completed_stream_count, already_matched_count, already_matched_bytes
            if _should_stop_new_work():
                return
            fname = item_data["filename"]
            pkey = item_data["_progress_key"]
            source_path = item_data["source_path"]
            card_candidate = item_data["card_candidate"]
            actual_size = item_data["actual_size"]
            expected_md5 = item_data.get("md5")
            mime = get_media_mimetype(fname)

            # Re-check verified local copy when worker starts (helps concurrent copy + upload).
            # If local copy exists outside card_path with matching size, verify/compare MD5 once
            # so slow network uploads stream from fast local disk and immediately release external card handles.
            if source_path == card_candidate:
                if item_data.get("id") is not None:
                    better_local = get_verified_local_copy_path(item_data["id"], card_candidate, actual_size)
                    if better_local:
                        source_path = better_local
                        if not expected_md5:
                            verified_card_md5 = get_card_file_md5(item_data["id"])
                            if verified_card_md5:
                                expected_md5 = verified_card_md5
                                item_data["md5"] = verified_card_md5
                if source_path == card_candidate:
                    cand_local = item_data.get("local_path")
                    if (
                        cand_local
                        and os.path.isfile(cand_local)
                        and normalize_abs_key(cand_local) != normalize_abs_key(card_candidate)
                    ):
                        try:
                            if os.path.getsize(cand_local) == actual_size:
                                loc_md5 = (item_data.get("local_md5") or "").strip().lower()
                                card_md5_val = (expected_md5 or "").strip().lower()
                                if not loc_md5:
                                    loc_md5 = _compute_file_md5(cand_local, cancel_event=cancel_event).lower()
                                if not card_md5_val and os.path.isfile(card_candidate):
                                    card_md5_val = _compute_file_md5(card_candidate, cancel_event=cancel_event).lower()
                                if loc_md5 and card_md5_val and loc_md5 == card_md5_val:
                                    source_path = cand_local
                                    expected_md5 = card_md5_val
                                    item_data["md5"] = card_md5_val
                        except OSError:
                            pass

            with lock:
                active_files[worker_id] = pkey
                file_total_bytes[pkey] = actual_size
                file_uploaded_bytes[pkey] = 0

            try:
                # Deferred parallel duplicate check for unhashed remote candidates
                if item_data.get("_has_remote_candidate") and not expected_md5:
                    src_md5 = _compute_file_md5(source_path, cancel_event=cancel_event)
                    expected_md5 = src_md5
                    item_data["md5"] = src_md5
                    key = (fname.lower(), actual_size)
                    matched_existing: Optional[Dict[str, Any]] = None
                    for ef in existing_map.get(key, []):
                        ef_md5 = (ef.get("md5Checksum") or "").strip().lower()
                        if ef_md5 and ef_md5 == src_md5.lower():
                            matched_existing = ef
                            break
                    if matched_existing is not None:
                        drive_id = matched_existing["id"]
                        drive_link = matched_existing.get("webViewLink")
                        drive_md5 = matched_existing.get("md5Checksum")
                        updated_row = record_gdrive_upload_match(
                            drive_id=drive_id,
                            name=fname,
                            size=actual_size,
                            md5_checksum=drive_md5 or "",
                            mime_type=mime,
                            parent_id=target_folder_id,
                            web_view_link=drive_link,
                            modified_time=matched_existing.get("modifiedTime"),
                            rel_path=item_data["rel_path"],
                            card_path=card_path,
                            row_id=item_data.get("id"),
                            card_md5=src_md5,
                        )
                        if updated_row and progress_callback:
                            progress_callback({"type": "file_status_updated", "file": updated_row})
                        with lock:
                            already_matched_count += 1
                            already_matched_bytes += actual_size
                            completed_files_set.add(pkey)
                            file_uploaded_bytes[pkey] = actual_size
                            receipt_records.append({
                                "filename": fname,
                                "rel_path": item_data["rel_path"],
                                "file_size": actual_size,
                                "local_path": item_data.get("local_path") or "",
                                "local_md5": item_data.get("local_md5") or src_md5 or "",
                                "gdrive_id": drive_id or "",
                                "gdrive_md5": drive_md5 or "",
                                "status": "verified_existing_cloud",
                                "notes": "md5_matched_before_upload",
                            })
                        emit_progress(force=True)
                        return

                def _verify_and_finalize(resp_data: Dict[str, Any], streamed_md5: str, streamed_bytes: int):
                    nonlocal completed_stream_count
                    if streamed_bytes != actual_size:
                        raise ValueError(f"Streamed byte count mismatch! Expected {actual_size}, read {streamed_bytes}")

                    resp_size = int(resp_data.get("size", -1))
                    if resp_size != actual_size:
                        raise ValueError(f"Uploaded size mismatch! Expected {actual_size}, got {resp_size}")

                    resp_md5 = (resp_data.get("md5Checksum") or "").strip()
                    if not resp_md5:
                        raise ValueError("Google Drive response did not include md5Checksum for verification.")
                    if resp_md5.lower() != streamed_md5.lower():
                        raise ValueError(f"MD5 checksum mismatch! Streamed {streamed_md5}, Drive reported {resp_md5}")
                    if expected_md5 and resp_md5.lower() != expected_md5.lower():
                        raise ValueError(f"MD5 checksum mismatch vs card! Expected {expected_md5}, Drive reported {resp_md5}")

                    drive_id = resp_data.get("id")
                    drive_link = resp_data.get("webViewLink")
                    updated_row = record_gdrive_upload_match(
                        drive_id=drive_id,
                        name=fname,
                        size=actual_size,
                        md5_checksum=resp_md5,
                        mime_type=mime,
                        parent_id=target_folder_id,
                        web_view_link=drive_link,
                        modified_time=resp_data.get("modifiedTime"),
                        rel_path=item_data["rel_path"],
                        card_path=card_path,
                        row_id=item_data.get("id"),
                        card_md5=streamed_md5,
                    )
                    if updated_row and progress_callback:
                        progress_callback({"type": "file_status_updated", "file": updated_row})
                    with lock:
                        completed_stream_count += 1
                        completed_files_set.add(pkey)
                        file_uploaded_bytes[pkey] = actual_size
                        receipt_records.append({
                            "filename": fname,
                            "rel_path": item_data["rel_path"],
                            "file_size": actual_size,
                            "local_path": item_data.get("local_path") or (source_path if source_path != card_candidate else ""),
                            "local_md5": item_data.get("local_md5") or streamed_md5,
                            "gdrive_id": drive_id or "",
                            "gdrive_md5": resp_md5,
                            "status": "uploaded_to_drive",
                            "notes": f"routed:{route_sub}" if route_sub else "",
                        })

                def _initiate_resumable_session(max_init_attempts: int = 4) -> str:
                    init_url = (
                        "https://www.googleapis.com/upload/drive/v3/files"
                        "?uploadType=resumable&supportsAllDrives=true"
                        "&fields=id,name,size,md5Checksum,mimeType,parents,webViewLink,modifiedTime"
                    )
                    init_body = json.dumps({
                        "name": fname,
                        "parents": [target_folder_id],
                    })
                    for attempt in range(max_init_attempts):
                        if cancel_event and cancel_event.is_set():
                            raise _UploadCancelledError("Upload cancelled by user.")
                        _wait_for_rate_limit()
                        token = get_valid_token()
                        init_headers = {
                            "Authorization": f"Bearer {token}",
                            "X-Upload-Content-Type": mime,
                            "X-Upload-Content-Length": str(actual_size),
                            "Content-Type": "application/json; charset=UTF-8",
                        }
                        try:
                            init_resp = session.post(init_url, headers=init_headers, data=init_body, timeout=30)
                        except requests.RequestException:
                            if attempt < max_init_attempts - 1:
                                _sleep_or_cancel(_compute_retry_delay(attempt))
                                continue
                            raise

                        if init_resp.status_code == 401 and creds.refresh_token:
                            token = refresh_token_locked(token)
                            init_headers["Authorization"] = f"Bearer {token}"
                            init_resp = session.post(init_url, headers=init_headers, data=init_body, timeout=30)

                        if _is_retryable_response(init_resp) and attempt < max_init_attempts - 1:
                            delay = _compute_retry_delay(attempt, init_resp)
                            if init_resp.status_code in (403, 429):
                                _note_rate_limit(delay)
                            _sleep_or_cancel(delay)
                            continue

                        if init_resp.status_code not in (200, 201):
                            raise RuntimeError(f"Session init failed ({init_resp.status_code}): {init_resp.text}")

                        location_url = init_resp.headers.get("Location")
                        if not location_url:
                            raise RuntimeError("Location header missing from Drive session init response.")
                        parsed_loc = urlparse(location_url)
                        if parsed_loc.scheme.lower() != "https" or not parsed_loc.netloc:
                            raise RuntimeError(f"Refusing non-HTTPS resumable upload Location URL: {location_url}")
                        return location_url
                    raise RuntimeError(f"Session init exhausted retries for {fname}")

                # Path A: Small files (<= 5 MB) via single-request multipart/related upload
                if actual_size <= min(MULTIPART_MAX_BYTES, CHUNKED_RESUMABLE_THRESHOLD):
                    multipart_url = (
                        "https://www.googleapis.com/upload/drive/v3/files"
                        "?uploadType=multipart&supportsAllDrives=true"
                        "&fields=id,name,size,md5Checksum,mimeType,parents,webViewLink,modifiedTime"
                    )
                    boundary = f"cfx_sync_{uuid.uuid4().hex}"
                    meta_json = json.dumps({"name": fname, "parents": [target_folder_id]})
                    prefix_bytes = (
                        f"--{boundary}\r\n"
                        "Content-Type: application/json; charset=UTF-8\r\n\r\n"
                        f"{meta_json}\r\n"
                        f"--{boundary}\r\n"
                        f"Content-Type: {mime}\r\n\r\n"
                    ).encode("utf-8")
                    suffix_bytes = f"\r\n--{boundary}--\r\n".encode("utf-8")

                    max_attempts = 4
                    for attempt in range(max_attempts):
                        if cancel_event and cancel_event.is_set():
                            break
                        bytes_sent_this_attempt = 0

                        def rollback_multipart():
                            nonlocal bytes_sent_this_attempt
                            if bytes_sent_this_attempt > 0:
                                record_transfer_delta(pkey, -bytes_sent_this_attempt)
                                bytes_sent_this_attempt = 0

                        def on_multipart_chunk(bytes_count: int):
                            nonlocal bytes_sent_this_attempt
                            bytes_sent_this_attempt += bytes_count
                            record_transfer_delta(pkey, bytes_count)

                        try:
                            _wait_for_rate_limit()
                            token = get_valid_token()
                            mp_headers = {
                                "Authorization": f"Bearer {token}",
                                "Content-Type": f"multipart/related; boundary={boundary}",
                            }
                            with open(source_path, "rb", buffering=UPLOAD_FILE_BUFFER_BYTES) as fp:
                                reader = _MultipartUploadReader(
                                    prefix_bytes, fp, actual_size, suffix_bytes,
                                    on_multipart_chunk, cancel_event=cancel_event,
                                )
                                mp_headers["Content-Length"] = str(len(reader))
                                post_resp = session.post(
                                    multipart_url,
                                    headers=mp_headers,
                                    data=reader,
                                    timeout=(UPLOAD_CONNECT_TIMEOUT_SECONDS, UPLOAD_MULTIPART_READ_TIMEOUT_SECONDS),
                                )
                                streamed_md5 = reader.hexdigest()
                                streamed_bytes = reader.bytes_read

                            if post_resp.status_code == 401 and creds.refresh_token:
                                rollback_multipart()
                                token = refresh_token_locked(token)
                                mp_headers["Authorization"] = f"Bearer {token}"
                                with open(source_path, "rb", buffering=UPLOAD_FILE_BUFFER_BYTES) as fp:
                                    reader = _MultipartUploadReader(
                                        prefix_bytes, fp, actual_size, suffix_bytes,
                                        on_multipart_chunk, cancel_event=cancel_event,
                                    )
                                    mp_headers["Content-Length"] = str(len(reader))
                                    post_resp = session.post(
                                        multipart_url,
                                        headers=mp_headers,
                                        data=reader,
                                        timeout=(UPLOAD_CONNECT_TIMEOUT_SECONDS, UPLOAD_MULTIPART_READ_TIMEOUT_SECONDS),
                                    )
                                    streamed_md5 = reader.hexdigest()
                                    streamed_bytes = reader.bytes_read

                            if _is_retryable_response(post_resp) and attempt < max_attempts - 1:
                                rollback_multipart()
                                delay = _compute_retry_delay(attempt, post_resp)
                                if post_resp.status_code in (403, 429):
                                    _note_rate_limit(delay)
                                _sleep_or_cancel(delay)
                                continue

                            if post_resp.status_code not in (200, 201):
                                rollback_multipart()
                                raise RuntimeError(f"Upload failed ({post_resp.status_code}): {post_resp.text}")

                            _verify_and_finalize(post_resp.json(), streamed_md5, streamed_bytes)
                            break

                        except _UploadCancelledError:
                            rollback_multipart()
                            raise
                        except requests.RequestException as req_err:
                            rollback_multipart()
                            if attempt < max_attempts - 1:
                                _sleep_or_cancel(_compute_retry_delay(attempt))
                                continue
                            raise req_err
                        except Exception:
                            rollback_multipart()
                            raise

                # Path B: Medium files (5 MB < size <= 32 MB) via single-shot resumable upload
                elif actual_size <= CHUNKED_RESUMABLE_THRESHOLD:
                    max_attempts = 3
                    for attempt in range(max_attempts):
                        if cancel_event and cancel_event.is_set():
                            break
                        bytes_sent_this_attempt = 0

                        def rollback_medium():
                            nonlocal bytes_sent_this_attempt
                            if bytes_sent_this_attempt > 0:
                                record_transfer_delta(pkey, -bytes_sent_this_attempt)
                                bytes_sent_this_attempt = 0

                        def on_medium_chunk(bytes_count: int):
                            nonlocal bytes_sent_this_attempt
                            bytes_sent_this_attempt += bytes_count
                            record_transfer_delta(pkey, bytes_count)

                        try:
                            location_url = _initiate_resumable_session()
                            token = get_valid_token()
                            put_headers = {
                                "Authorization": f"Bearer {token}",
                                "Content-Length": str(actual_size),
                                "Content-Type": mime,
                            }
                            with open(source_path, "rb", buffering=UPLOAD_FILE_BUFFER_BYTES) as fp:
                                fp.seek(0)
                                progress_reader = ProgressHashingFileReader(
                                    fp, actual_size, on_medium_chunk, cancel_event=cancel_event
                                )
                                put_resp = session.put(
                                    location_url,
                                    headers=put_headers,
                                    data=progress_reader,
                                    timeout=(UPLOAD_CONNECT_TIMEOUT_SECONDS, UPLOAD_MEDIUM_READ_TIMEOUT_SECONDS),
                                )
                                streamed_md5 = progress_reader.hexdigest()
                                streamed_bytes = progress_reader.bytes_read

                            if put_resp.status_code == 401 and creds.refresh_token:
                                rollback_medium()
                                token = refresh_token_locked(token)
                                put_headers["Authorization"] = f"Bearer {token}"
                                with open(source_path, "rb", buffering=UPLOAD_FILE_BUFFER_BYTES) as fp:
                                    fp.seek(0)
                                    progress_reader = ProgressHashingFileReader(
                                        fp, actual_size, on_medium_chunk, cancel_event=cancel_event
                                    )
                                    put_resp = session.put(
                                        location_url,
                                        headers=put_headers,
                                        data=progress_reader,
                                        timeout=(UPLOAD_CONNECT_TIMEOUT_SECONDS, UPLOAD_MEDIUM_READ_TIMEOUT_SECONDS),
                                    )
                                    streamed_md5 = progress_reader.hexdigest()
                                    streamed_bytes = progress_reader.bytes_read

                            if _is_retryable_response(put_resp) and attempt < max_attempts - 1:
                                rollback_medium()
                                delay = _compute_retry_delay(attempt, put_resp)
                                if put_resp.status_code in (403, 429):
                                    _note_rate_limit(delay)
                                _sleep_or_cancel(delay)
                                continue

                            if put_resp.status_code not in (200, 201):
                                rollback_medium()
                                raise RuntimeError(f"Upload failed ({put_resp.status_code}): {put_resp.text}")

                            _verify_and_finalize(put_resp.json(), streamed_md5, streamed_bytes)
                            break

                        except _UploadCancelledError:
                            rollback_medium()
                            raise
                        except requests.RequestException as req_err:
                            rollback_medium()
                            if attempt < max_attempts - 1:
                                _sleep_or_cancel(_compute_retry_delay(attempt))
                                continue
                            raise req_err
                        except Exception:
                            rollback_medium()
                            raise

                # Path C: Large files (> 32 MB) via chunked resumable upload with 308 offset recovery
                else:
                    max_session_attempts = 3
                    max_chunk_retries = 6
                    for session_attempt in range(max_session_attempts):
                        if cancel_event and cancel_event.is_set():
                            break

                        location_url = _initiate_resumable_session()
                        offset = 0
                        committed_hasher = hashlib.md5()
                        consecutive_errors = 0
                        final_resp_data: Optional[Dict[str, Any]] = None
                        session_expired = False

                        with open(source_path, "rb", buffering=UPLOAD_FILE_BUFFER_BYTES) as fp:
                            def _query_session_offset() -> Tuple[str, Any]:
                                probe_token = get_valid_token()
                                probe_headers = {
                                    "Authorization": f"Bearer {probe_token}",
                                    "Content-Length": "0",
                                    "Content-Range": f"bytes */{actual_size}",
                                }
                                probe_resp = session.put(
                                    location_url,
                                    headers=probe_headers,
                                    timeout=30,
                                    allow_redirects=False,
                                )
                                if probe_resp.status_code == 401 and creds.refresh_token:
                                    probe_token = refresh_token_locked(probe_token)
                                    probe_headers["Authorization"] = f"Bearer {probe_token}"
                                    probe_resp = session.put(
                                        location_url,
                                        headers=probe_headers,
                                        timeout=30,
                                        allow_redirects=False,
                                    )
                                if probe_resp.status_code in (200, 201):
                                    return ("done", probe_resp.json())
                                if probe_resp.status_code == 308:
                                    parsed = _parse_range_end(probe_resp.headers.get("Range"))
                                    return ("resume", parsed if parsed is not None else 0)
                                if probe_resp.status_code in (404, 410):
                                    return ("expired", 0)
                                return ("error", probe_resp.status_code)

                            def _sync_to_offset(
                                new_offset: int,
                                prev_offset: int,
                                chunk_bytes_sent: int,
                                chunk_end: int,
                                chunk_hasher,
                            ) -> int:
                                nonlocal committed_hasher
                                new_offset = max(0, min(actual_size, new_offset))
                                reported_end = prev_offset + chunk_bytes_sent
                                if reported_end != new_offset:
                                    record_transfer_delta(pkey, new_offset - reported_end)
                                if new_offset == chunk_end and chunk_hasher is not None:
                                    committed_hasher = chunk_hasher
                                elif new_offset > prev_offset:
                                    _advance_hasher_from_file(
                                        fp, committed_hasher, prev_offset, new_offset, cancel_event=cancel_event
                                    )
                                elif new_offset < prev_offset:
                                    committed_hasher = hashlib.md5()
                                    _advance_hasher_from_file(
                                        fp, committed_hasher, 0, new_offset, cancel_event=cancel_event
                                    )
                                return new_offset

                            while offset < actual_size:
                                if cancel_event and cancel_event.is_set():
                                    if offset > 0:
                                        record_transfer_delta(pkey, -offset)
                                    raise _UploadCancelledError("Upload cancelled by user.")

                                _wait_for_rate_limit()
                                token = get_valid_token()
                                chunk_end = min(actual_size, offset + RESUMABLE_CHUNK_SIZE)
                                chunk_len = chunk_end - offset
                                chunk_hasher = committed_hasher.copy()
                                chunk_sent = 0

                                def on_chunk_read(bytes_count: int):
                                    nonlocal chunk_sent
                                    chunk_sent += bytes_count
                                    record_transfer_delta(pkey, bytes_count)

                                def rollback_entire_file():
                                    nonlocal offset, chunk_sent
                                    reported = offset + chunk_sent
                                    if reported > 0:
                                        record_transfer_delta(pkey, -reported)
                                    offset = 0
                                    chunk_sent = 0

                                def _handle_recovery(retry_resp: Optional[requests.Response] = None, err: Optional[Exception] = None):
                                    nonlocal offset, chunk_sent, consecutive_errors, final_resp_data, session_expired
                                    consecutive_errors += 1
                                    if consecutive_errors > max_chunk_retries:
                                        rollback_entire_file()
                                        if err is not None:
                                            raise err
                                        status_code = getattr(retry_resp, "status_code", "unknown")
                                        resp_text = getattr(retry_resp, "text", "")
                                        raise RuntimeError(f"Chunk upload failed ({status_code}): {resp_text}")

                                    delay = _compute_retry_delay(consecutive_errors - 1, retry_resp)
                                    if retry_resp is not None and retry_resp.status_code in (403, 429):
                                        _note_rate_limit(delay)
                                    _sleep_or_cancel(delay)

                                    try:
                                        status_kind, payload = _query_session_offset()
                                    except requests.RequestException:
                                        if chunk_sent > 0:
                                            record_transfer_delta(pkey, -chunk_sent)
                                            chunk_sent = 0
                                        return "retry"

                                    if status_kind == "done":
                                        full_hasher = chunk_hasher if (chunk_end == actual_size and chunk_sent == chunk_len) else None
                                        offset = _sync_to_offset(actual_size, offset, chunk_sent, actual_size, full_hasher)
                                        final_resp_data = payload
                                        return "done"
                                    if status_kind == "resume":
                                        prev_off = offset
                                        completed_full_chunk = chunk_hasher if (payload == chunk_end and chunk_sent == chunk_len) else None
                                        offset = _sync_to_offset(payload, prev_off, chunk_sent, chunk_end, completed_full_chunk)
                                        if offset > prev_off:
                                            consecutive_errors = 0
                                        return "retry"
                                    if status_kind == "expired":
                                        rollback_entire_file()
                                        session_expired = True
                                        return "expired"
                                    if chunk_sent > 0:
                                        record_transfer_delta(pkey, -chunk_sent)
                                        chunk_sent = 0
                                    return "retry"

                                fp.seek(offset)
                                reader = _ChunkHashingReader(
                                    fp, chunk_len, chunk_hasher, on_chunk_read, cancel_event=cancel_event
                                )
                                put_headers = {
                                    "Authorization": f"Bearer {token}",
                                    "Content-Length": str(chunk_len),
                                    "Content-Range": f"bytes {offset}-{chunk_end - 1}/{actual_size}",
                                    "Content-Type": mime,
                                }
                                try:
                                    put_resp = session.put(
                                        location_url,
                                        headers=put_headers,
                                        data=reader,
                                        timeout=(UPLOAD_CONNECT_TIMEOUT_SECONDS, UPLOAD_CHUNK_READ_TIMEOUT_SECONDS),
                                        allow_redirects=False,
                                    )
                                except _UploadCancelledError:
                                    rollback_entire_file()
                                    raise
                                except requests.RequestException as req_err:
                                    try:
                                        outcome = _handle_recovery(err=req_err)
                                    except _UploadCancelledError:
                                        rollback_entire_file()
                                        raise
                                    if outcome == "done":
                                        break
                                    if outcome == "expired":
                                        break
                                    continue

                                if put_resp.status_code in (200, 201):
                                    if reader.bytes_read != chunk_len:
                                        rollback_entire_file()
                                        raise ValueError(
                                            f"Streamed chunk byte count mismatch! Expected {chunk_len}, read {reader.bytes_read}"
                                        )
                                    try:
                                        final_resp_data = put_resp.json()
                                    except ValueError:
                                        rollback_entire_file()
                                        raise
                                    committed_hasher = chunk_hasher
                                    offset = chunk_end
                                    break

                                if put_resp.status_code == 308:
                                    parsed = _parse_range_end(put_resp.headers.get("Range"))
                                    new_offset = parsed if parsed is not None else 0
                                    if new_offset > offset:
                                        completed_full_chunk = chunk_hasher if (new_offset == chunk_end and reader.bytes_read == chunk_len) else None
                                        offset = _sync_to_offset(new_offset, offset, chunk_sent, chunk_end, completed_full_chunk)
                                        consecutive_errors = 0
                                        continue
                                    try:
                                        outcome = _handle_recovery(retry_resp=put_resp)
                                    except _UploadCancelledError:
                                        rollback_entire_file()
                                        raise
                                    if outcome in ("done", "expired"):
                                        break
                                    continue

                                if put_resp.status_code == 401 and creds.refresh_token:
                                    try:
                                        refresh_token_locked(token)
                                        status_kind, payload = _query_session_offset()
                                    except _UploadCancelledError:
                                        rollback_entire_file()
                                        raise
                                    except requests.RequestException as req_err:
                                        try:
                                            outcome = _handle_recovery(err=req_err)
                                        except _UploadCancelledError:
                                            rollback_entire_file()
                                            raise
                                        if outcome in ("done", "expired"):
                                            break
                                        continue
                                    except Exception:
                                        rollback_entire_file()
                                        raise
                                    if status_kind == "done":
                                        full_hasher = chunk_hasher if (chunk_end == actual_size and reader.bytes_read == chunk_len) else None
                                        offset = _sync_to_offset(actual_size, offset, chunk_sent, actual_size, full_hasher)
                                        final_resp_data = payload
                                        break
                                    if status_kind == "resume":
                                        completed_full_chunk = chunk_hasher if (payload == chunk_end and reader.bytes_read == chunk_len) else None
                                        offset = _sync_to_offset(payload, offset, chunk_sent, chunk_end, completed_full_chunk)
                                        continue
                                    if status_kind == "expired":
                                        rollback_entire_file()
                                        session_expired = True
                                        break
                                    try:
                                        outcome = _handle_recovery(retry_resp=put_resp)
                                    except _UploadCancelledError:
                                        rollback_entire_file()
                                        raise
                                    if outcome in ("done", "expired"):
                                        break
                                    continue

                                if put_resp.status_code in (404, 410):
                                    rollback_entire_file()
                                    session_expired = True
                                    break

                                if _is_retryable_response(put_resp):
                                    try:
                                        outcome = _handle_recovery(retry_resp=put_resp)
                                    except _UploadCancelledError:
                                        rollback_entire_file()
                                        raise
                                    if outcome == "done":
                                        break
                                    if outcome == "expired":
                                        break
                                    continue

                                rollback_entire_file()
                                raise RuntimeError(f"Upload failed ({put_resp.status_code}): {put_resp.text}")

                            if (
                                final_resp_data is None
                                and not session_expired
                                and not (cancel_event and cancel_event.is_set())
                            ):
                                try:
                                    status_kind, payload = _query_session_offset()
                                except Exception:
                                    if offset > 0:
                                        record_transfer_delta(pkey, -offset)
                                    raise
                                if status_kind == "done":
                                    offset = _sync_to_offset(actual_size, offset, 0, actual_size, None)
                                    final_resp_data = payload
                                elif status_kind == "expired":
                                    if offset > 0:
                                        record_transfer_delta(pkey, -offset)
                                    session_expired = True
                                else:
                                    if offset > 0:
                                        record_transfer_delta(pkey, -offset)
                                    raise RuntimeError(f"Resumable upload ended without server confirmation for {fname}")

                        if final_resp_data is not None:
                            try:
                                _verify_and_finalize(final_resp_data, committed_hasher.hexdigest(), offset)
                            except Exception:
                                if offset > 0:
                                    record_transfer_delta(pkey, -offset)
                                raise
                            break

                        if cancel_event and cancel_event.is_set():
                            break

                        if session_expired:
                            if session_attempt < max_session_attempts - 1:
                                _sleep_or_cancel(_compute_retry_delay(session_attempt))
                                continue
                            raise RuntimeError(f"Resumable upload session expired for {fname}")

            except _UploadCancelledError:
                pass
            except Exception as e:
                err_msg = f"Failed to upload {fname} to Google Drive: {e}"
                with lock:
                    errors.append(err_msg)
                    add_log("ERROR", err_msg)
            finally:
                with lock:
                    active_files.pop(worker_id, None)

        stop_ticker = threading.Event()

        def _ticker_loop():
            while not stop_ticker.wait(0.4):
                try:
                    emit_progress(force=True)
                except Exception:
                    pass

        ticker_thread = threading.Thread(target=_ticker_loop, daemon=True)
        ticker_thread.start()
        try:
            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                futures = [executor.submit(upload_worker, item, idx) for idx, item in enumerate(files_to_stream)]
                for f in as_completed(futures):
                    try:
                        f.result()
                    except Exception as e:
                        add_log("ERROR", f"Thread pool worker error: {e}")
        finally:
            stop_ticker.set()
            ticker_thread.join(timeout=1.0)

    was_cancelled = _should_stop_new_work()
    uploaded_count = already_matched_count + completed_stream_count
    with lock:
        final_transferred_bytes = transferred_bytes
        uploaded_bytes = already_matched_bytes + final_transferred_bytes
    final_dt = max(0.1, time.time() - start_time)
    final_speed = round((final_transferred_bytes / (1024 * 1024)) / final_dt, 2)
    has_errors = bool(errors)
    if was_cancelled:
        final_pct = round((uploaded_bytes / total_bytes) * 100, 1) if total_bytes > 0 else 0.0
    elif has_errors and total_bytes > 0:
        final_pct = min(99.9, round((uploaded_bytes / total_bytes) * 100, 1))
    else:
        final_pct = 100.0

    current_msg = (
        f"Upload stopped by user ({uploaded_count}/{total_files} files)"
        if was_cancelled
        else (
            f"Upload finished with {len(errors)} error(s) ({uploaded_count}/{total_files} files)"
            if has_errors
            else f"Upload completed ({uploaded_count}/{total_files} files)"
        )
    )

    if progress_callback:
        progress_callback({
            "type": "gdrive_upload_progress",
            "current_file": current_msg,
            "file_index": uploaded_count,
            "total_files": total_files,
            "uploaded_bytes": uploaded_bytes,
            "total_bytes": total_bytes,
            "speed_mb_s": 0.0 if was_cancelled else final_speed,
            "eta_seconds": 0,
            "percent": final_pct,
            "destination": "Google Drive",
        })

    if was_cancelled:
        add_log("INFO", f"Google Drive upload stopped by user: {uploaded_count}/{total_files} files completed.")
    else:
        add_log("INFO", f"Google Drive high-speed upload finished: {uploaded_count}/{total_files} files completed at avg {final_speed} MB/s.")

    receipt_meta = None
    if receipt_records:
        try:
            receipt_meta = write_verification_receipt(
                action="gdrive_upload",
                source_path=card_path,
                source_label=receipt_label,
                records=receipt_records,
            )
        except Exception as rec_exc:
            add_log("WARNING", f"Could not write Google Drive upload receipt: {rec_exc}")

    return {
        "uploaded_count": uploaded_count,
        "total_files": total_files,
        "uploaded_bytes": uploaded_bytes,
        "total_bytes": total_bytes,
        "errors": errors,
        "cancelled": was_cancelled,
        "receipt": receipt_meta,
    }
