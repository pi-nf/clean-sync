import sqlite3
import os
import json
import secrets
import threading
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional, Tuple

try:
    from .app_paths import get_data_dir
except ImportError:
    from app_paths import get_data_dir

_DATA_DIR = get_data_dir()
DB_PATH = os.path.join(_DATA_DIR, "sync_checker.db")
SETTINGS_PATH = os.path.join(_DATA_DIR, "settings.json")

_UNSET = object()
_settings_file_lock = threading.Lock()


def _strip_win_long_prefix(path: str) -> str:
    if os.name == "nt" and path:
        if path.startswith("\\\\?\\UNC\\"):
            return "\\\\" + path[8:]
        if path.startswith("\\\\?\\"):
            return path[4:]
    return path


def normalize_abs_path(path: str) -> str:
    """Normalizes an absolute filesystem path consistently on Windows/POSIX."""
    if not path:
        return ""
    s = _strip_win_long_prefix(str(path).strip())
    if os.name == "nt" and len(s) == 2 and s[1] == ":" and s[0].isalpha():
        s += "\\"
    norm = os.path.normpath(os.path.abspath(s))
    if os.name == "nt":
        # Normalize drive letter casing while preserving path case or normcase for keys
        if len(norm) >= 2 and norm[1] == ":":
            norm = norm[0].upper() + norm[1:]
            if len(norm) == 2:
                norm += "\\"
    return norm


def resolve_real_path(path: str) -> str:
    """Resolves symlinks, Windows junctions, SUBST drives, and 8.3 names to a normalized path."""
    if not path:
        return ""
    norm = normalize_abs_path(path)
    try:
        real = os.path.realpath(norm)
    except OSError:
        real = norm
    return normalize_abs_path(_strip_win_long_prefix(real))


def normalize_abs_key(path: str) -> str:
    """Case-normalized absolute path key suitable for Windows/POSIX uniqueness."""
    norm = normalize_abs_path(path)
    return os.path.normcase(norm) if norm else ""


def normalize_rel_path(rel_path: str) -> str:
    """Normalizes a relative path to forward slashes without leading/trailing slashes."""
    if not rel_path:
        return ""
    return str(rel_path).replace("\\", "/").strip("/")


def is_path_within(child_path: str, parent_path: str) -> bool:
    """Returns True if child_path equals parent_path or is nested inside parent_path."""
    if not child_path or not parent_path:
        return False
    try:
        c_norm = os.path.normcase(normalize_abs_path(child_path))
        p_norm = os.path.normcase(normalize_abs_path(parent_path))
        common = os.path.commonpath([c_norm, p_norm])
        return common == p_norm
    except ValueError:
        # Different drives on Windows raise ValueError in commonpath
        return False


def _paths_overlap_normalized(path_a: str, path_b: str) -> bool:
    try:
        a_norm = os.path.normcase(normalize_abs_path(path_a))
        b_norm = os.path.normcase(normalize_abs_path(path_b))
        common = os.path.commonpath([a_norm, b_norm])
        return common == a_norm or common == b_norm
    except ValueError:
        return False


def paths_overlap(path_a: str, path_b: str) -> bool:
    """Returns True if path_a and path_b overlap logically OR physically (realpath/junction/SUBST)."""
    if not path_a or not path_b:
        return False
    if _paths_overlap_normalized(path_a, path_b):
        return True
    real_a = resolve_real_path(path_a)
    real_b = resolve_real_path(path_b)
    return _paths_overlap_normalized(real_a, real_b)


def is_system_drive_root(path: str) -> bool:
    """
    Returns True if `path` (logically or via realpath/junction/SUBST) is the Windows system
    drive root (e.g. C:\\), exact C:\\Users root, or equals/is inside a protected system directory
    (Windows, Program Files, Program Files (x86), ProgramData).
    Valid subfolders under C:\\Users\\<name>\\... return False.
    """
    cp = clean_path(path)
    if not cp:
        return False
    sys_drive = clean_path(os.environ.get("SystemDrive", "C:") + "\\")
    cp_key = normalize_abs_key(cp)
    sys_key = normalize_abs_key(sys_drive)
    cp_real = resolve_real_path(cp)
    cp_real_key = os.path.normcase(cp_real)
    sys_real_key = os.path.normcase(resolve_real_path(sys_drive))
    if cp_key == sys_key or cp_real_key == sys_real_key:
        return True
    if os.name == "nt":
        users_dir = os.path.join(sys_drive, "Users")
        users_key = normalize_abs_key(users_dir)
        users_real_key = os.path.normcase(resolve_real_path(users_dir))
        if cp_key == users_key or cp_real_key == users_real_key:
            return True
        protected_trees = (
            os.path.join(sys_drive, "Windows"),
            os.path.join(sys_drive, "Program Files"),
            os.path.join(sys_drive, "Program Files (x86)"),
            os.path.join(sys_drive, "ProgramData"),
        )
        for root in protected_trees:
            if is_path_within(cp, root) or is_path_within(cp_real, resolve_real_path(root)):
                return True
    return False


def clean_path(val: Any) -> str:
    """Strips wrapping quotes and outer whitespace without stripping valid internal apostrophes."""
    if val is None:
        return ""
    s = str(val).strip()
    while len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        s = s[1:-1].strip()
    # Double quotes are illegal in Windows paths and may remain if unbalanced
    s = s.strip('"').replace('"', "").strip()
    if not s:
        return ""
    norm = os.path.normpath(s)
    if os.name == "nt" and len(norm) == 2 and norm[1] == ":":
        norm += "\\"
    return norm


def _contains_mock_marker(val: Any) -> bool:
    s = str(val or "").lower()
    return "mock_data" in s or "mock_camera_backup_folder" in s


def save_settings_to_file(conn=None):
    """Atomically exports all current settings from SQLite to persistent settings.json."""
    try:
        with _settings_file_lock:
            close_conn = False
            local_conn = conn
            if local_conn is None:
                local_conn = get_connection()
                close_conn = True
            try:
                cursor = local_conn.cursor()
                cursor.execute("SELECT key, value FROM settings")
                rows = cursor.fetchall()
            finally:
                if close_conn:
                    local_conn.close()

            data = {row["key"]: row["value"] for row in rows}

            existing_persisted: Dict[str, Any] = {}
            if os.path.isfile(SETTINGS_PATH):
                try:
                    with open(SETTINGS_PATH, "r", encoding="utf-8") as ef:
                        loaded = json.load(ef)
                    if isinstance(loaded, dict):
                        existing_persisted = loaded
                except (json.JSONDecodeError, OSError):
                    existing_persisted = {}

            # Don't overwrite persisted settings with temporary mock paths
            cleaned_data: Dict[str, Any] = {}
            for k, v in data.items():
                if _contains_mock_marker(v):
                    if k in existing_persisted:
                        cleaned_data[k] = existing_persisted[k]
                    continue
                cleaned_data[k] = v

            tmp_path = f"{SETTINGS_PATH}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(cleaned_data, f, indent=2)
                os.replace(tmp_path, SETTINGS_PATH)
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
    except Exception as e:
        print(f"Warning: could not save settings to {SETTINGS_PATH}: {e}")


def load_settings_from_file(conn=None):
    """Loads settings from persistent settings.json into SQLite table on startup."""
    if not os.path.isfile(SETTINGS_PATH):
        return
    try:
        with _settings_file_lock:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        if not isinstance(data, dict):
            return

        close_conn = False
        local_conn = conn
        if local_conn is None:
            local_conn = get_connection()
            close_conn = True
        try:
            cursor = local_conn.cursor()
            for k, v in data.items():
                if k and v is not None:
                    cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, str(v)))
            if close_conn:
                local_conn.commit()
        finally:
            if close_conn:
                local_conn.close()
    except (json.JSONDecodeError, OSError) as e:
        print(f"Warning: could not load settings from {SETTINGS_PATH}: {e}")


def get_connection():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    return conn


def _table_sql(cursor: sqlite3.Cursor, table_name: str) -> str:
    cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table_name,))
    row = cursor.fetchone()
    return (row["sql"] or "") if row else ""


def _migrate_local_files_cache(cursor: sqlite3.Cursor):
    sql = _table_sql(cursor, "local_files_cache")
    cursor.execute("PRAGMA table_info(local_files_cache)")
    cols = {row["name"] for row in cursor.fetchall()}

    # Rebuild if rel_path is UNIQUE or abs_path_key column does not exist
    needs_rebuild = ("rel_path TEXT UNIQUE" in sql) or ("abs_path_key" not in cols)
    if needs_rebuild and sql:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS local_files_cache_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                abs_path_key TEXT UNIQUE NOT NULL,
                abs_path TEXT NOT NULL,
                rel_path TEXT,
                root_dir TEXT,
                filename TEXT,
                filename_lower TEXT,
                file_size INTEGER,
                mtime REAL,
                md5 TEXT,
                last_scanned TIMESTAMP
            )
        """)
        cursor.execute("SELECT * FROM local_files_cache")
        old_rows = cursor.fetchall()
        now = datetime.now(timezone.utc).isoformat()
        for r in old_rows:
            rk = dict(r)
            raw_abs = rk.get("abs_path") or ""
            if not raw_abs:
                continue
            norm_abs = normalize_abs_path(raw_abs)
            abs_key = normalize_abs_key(norm_abs)
            fname = rk.get("filename") or os.path.basename(norm_abs)
            fname_lower = (rk.get("filename_lower") or fname).strip().lower()
            root_d = clean_path(rk.get("root_dir")) if rk.get("root_dir") else None
            cursor.execute("""
                INSERT INTO local_files_cache_new (
                    abs_path_key, abs_path, rel_path, root_dir, filename, filename_lower,
                    file_size, mtime, md5, last_scanned
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(abs_path_key) DO UPDATE SET
                    abs_path=excluded.abs_path,
                    rel_path=COALESCE(excluded.rel_path, local_files_cache_new.rel_path),
                    root_dir=COALESCE(excluded.root_dir, local_files_cache_new.root_dir),
                    filename=excluded.filename,
                    filename_lower=excluded.filename_lower,
                    file_size=excluded.file_size,
                    mtime=excluded.mtime,
                    md5=COALESCE(excluded.md5, local_files_cache_new.md5),
                    last_scanned=excluded.last_scanned
            """, (
                abs_key,
                norm_abs,
                rk.get("rel_path"),
                root_d,
                fname,
                fname_lower,
                rk.get("file_size"),
                rk.get("mtime"),
                rk.get("md5"),
                rk.get("last_scanned") or now,
            ))
        cursor.execute("DROP TABLE local_files_cache")
        cursor.execute("ALTER TABLE local_files_cache_new RENAME TO local_files_cache")
    elif not sql:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS local_files_cache (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                abs_path_key TEXT UNIQUE NOT NULL,
                abs_path TEXT NOT NULL,
                rel_path TEXT,
                root_dir TEXT,
                filename TEXT,
                filename_lower TEXT,
                file_size INTEGER,
                mtime REAL,
                md5 TEXT,
                last_scanned TIMESTAMP
            )
        """)


def _migrate_card_files_cache(cursor: sqlite3.Cursor):
    sql = _table_sql(cursor, "card_files_cache")
    cursor.execute("PRAGMA table_info(card_files_cache)")
    cols = {row["name"] for row in cursor.fetchall()}

    needs_rebuild = ("rel_path TEXT UNIQUE" in sql) or ("UNIQUE(card_path, rel_path)" not in sql) or ("match_mode" not in cols)
    if needs_rebuild and sql:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS card_files_cache_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                card_path TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                filename TEXT,
                file_size INTEGER,
                extension TEXT,
                mtime REAL,
                capture_date TEXT,
                md5 TEXT,
                match_mode TEXT,
                local_status TEXT,
                local_path TEXT,
                local_md5 TEXT,
                gdrive_status TEXT,
                gdrive_id TEXT,
                gdrive_link TEXT,
                gdrive_md5 TEXT,
                overall_status TEXT,
                last_scanned TIMESTAMP,
                UNIQUE(card_path, rel_path)
            )
        """)
        cursor.execute("SELECT * FROM card_files_cache")
        old_rows = cursor.fetchall()
        for r in old_rows:
            rk = dict(r)
            c_path = normalize_abs_key(rk.get("card_path") or "")
            rel_p = normalize_rel_path(rk.get("rel_path") or "")
            if not c_path or not rel_p:
                continue
            cursor.execute("""
                INSERT OR REPLACE INTO card_files_cache_new (
                    card_path, rel_path, filename, file_size, extension, mtime,
                    capture_date, md5, match_mode, local_status, local_path, local_md5,
                    gdrive_status, gdrive_id, gdrive_link, gdrive_md5,
                    overall_status, last_scanned
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                c_path,
                rel_p,
                rk.get("filename"),
                rk.get("file_size"),
                rk.get("extension"),
                rk.get("mtime"),
                rk.get("capture_date"),
                rk.get("md5"),
                rk.get("match_mode"),
                rk.get("local_status"),
                rk.get("local_path"),
                rk.get("local_md5"),
                rk.get("gdrive_status"),
                rk.get("gdrive_id"),
                rk.get("gdrive_link"),
                rk.get("gdrive_md5"),
                rk.get("overall_status"),
                rk.get("last_scanned"),
            ))
        cursor.execute("DROP TABLE card_files_cache")
        cursor.execute("ALTER TABLE card_files_cache_new RENAME TO card_files_cache")
    elif not sql:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS card_files_cache (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                card_path TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                filename TEXT,
                file_size INTEGER,
                extension TEXT,
                mtime REAL,
                capture_date TEXT,
                md5 TEXT,
                match_mode TEXT,
                local_status TEXT,
                local_path TEXT,
                local_md5 TEXT,
                gdrive_status TEXT,
                gdrive_id TEXT,
                gdrive_link TEXT,
                gdrive_md5 TEXT,
                overall_status TEXT,
                last_scanned TIMESTAMP,
                UNIQUE(card_path, rel_path)
            )
        """)


def init_db():
    conn = get_connection()
    try:
        cursor = conn.cursor()
        # Configure WAL once during DB initialization
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")

        # Settings table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)

        # Local files cache (keyed by normalized abs_path_key UNIQUE)
        _migrate_local_files_cache(cursor)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_local_file_abs_path ON local_files_cache(abs_path)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_local_file_name_size ON local_files_cache(filename, file_size)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_local_file_name_lower ON local_files_cache(filename_lower)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_local_file_name_lower_size ON local_files_cache(filename_lower, file_size)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_local_file_root_dir ON local_files_cache(root_dir)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_local_file_md5 ON local_files_cache(md5)")

        # Google Drive files cache
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS gdrive_files_cache (
                id TEXT PRIMARY KEY,
                name TEXT,
                name_lower TEXT,
                size INTEGER,
                md5_checksum TEXT,
                mime_type TEXT,
                parent_id TEXT,
                web_view_link TEXT,
                modified_time TEXT,
                crawl_id TEXT,
                last_indexed TIMESTAMP
            )
        """)

        cursor.execute("PRAGMA table_info(gdrive_files_cache)")
        gdrive_cols = {row["name"] for row in cursor.fetchall()}
        if "name_lower" not in gdrive_cols:
            cursor.execute("ALTER TABLE gdrive_files_cache ADD COLUMN name_lower TEXT")
            cursor.execute("UPDATE gdrive_files_cache SET name_lower = LOWER(name)")
        if "crawl_id" not in gdrive_cols:
            cursor.execute("ALTER TABLE gdrive_files_cache ADD COLUMN crawl_id TEXT")

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_gdrive_name_size ON gdrive_files_cache(name, size)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_gdrive_name_lower ON gdrive_files_cache(name_lower)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_gdrive_name_lower_size ON gdrive_files_cache(name_lower, size)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_gdrive_parent_id ON gdrive_files_cache(parent_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_gdrive_md5 ON gdrive_files_cache(md5_checksum)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_gdrive_crawl_id ON gdrive_files_cache(crawl_id)")

        # Card files cache (UNIQUE(card_path, rel_path))
        _migrate_card_files_cache(cursor)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_card_overall_status ON card_files_cache(overall_status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_card_path_lower ON card_files_cache(card_path)")

        # Activity log
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                level TEXT,
                message TEXT,
                details TEXT
            )
        """)

        # 1. Load settings from persistent settings.json if present
        load_settings_from_file(conn)

        # 2. Default settings (never hard-code a drive letter like E:\)
        default_settings = {
            "cfx_path": "",
            "local_backup_paths": "[]",
            "local_backup_path": "",
            "local_save_path": "",
            "gdrive_folder_ids": "[]",
            "gdrive_folder_id": "",
            "gdrive_save_folder_id": "",
            "gdrive_search_entire_drive": "false",
            "matching_strictness": "filename_only",
            "stage2_integrity_enabled": "false",
            "auto_scan_on_mount": "true",
            "last_scan_time": "",
            "smart_delete_source_mode": "cloud_verified",
            "local_cache_mode": "false",
            "local_cache_min_free_gb": "15",
            "clean_lowres_previews": "true",
            "per_camera_routing": "false",
            "remote_monitor_enabled": "false",
            "remote_monitor_port": "8765",
            "remote_status_token": "",
            "discord_notify_enabled": "false",
            "discord_webhook_url": "",
            "discord_mention_user_id": "",
        }

        for k, v in default_settings.items():
            cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

        cursor.execute("SELECT value FROM settings WHERE key = 'remote_status_token'")
        tok_row = cursor.fetchone()
        if not tok_row or not (tok_row["value"] or "").strip():
            cursor.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('remote_status_token', ?)",
                (secrets.token_urlsafe(24),),
            )

        # 3. Auto-recover real local backup directories if currently empty
        cursor.execute("SELECT value FROM settings WHERE key = 'local_backup_paths'")
        row = cursor.fetchone()
        current_paths_raw = row["value"] if row else "[]"
        try:
            current_paths = json.loads(current_paths_raw)
            if not isinstance(current_paths, list):
                current_paths = []
        except (json.JSONDecodeError, TypeError):
            current_paths = []

        current_paths = [clean_path(p) for p in current_paths if p and not _contains_mock_marker(p)]
        current_paths = [p for p in current_paths if p]

        if not current_paths:
            cursor.execute("SELECT DISTINCT root_dir FROM local_files_cache WHERE root_dir IS NOT NULL AND root_dir != ''")
            roots = [clean_path(r["root_dir"]) for r in cursor.fetchall() if r["root_dir"] and not _contains_mock_marker(r["root_dir"])]
            valid_roots = [r for r in roots if r and os.path.isdir(r)]
            if valid_roots:
                current_paths = valid_roots
                cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('local_backup_paths', ?)", (json.dumps(valid_roots),))
                cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('local_backup_path', ?)", (valid_roots[0],))
                cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('local_save_path', ?)", (valid_roots[0],))

        # 4. Check if local_save_path is set
        cursor.execute("SELECT value FROM settings WHERE key = 'local_save_path'")
        save_row = cursor.fetchone()
        if not save_row or not save_row["value"]:
            cursor.execute("SELECT value FROM settings WHERE key = 'local_backup_path'")
            bk_row = cursor.fetchone()
            if bk_row and bk_row["value"]:
                cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('local_save_path', ?)", (clean_path(bk_row["value"]),))

        # 5. Sanitize cfx_path: clear mock paths or any path overlapping local_backup_paths or system drive root
        cursor.execute("SELECT value FROM settings WHERE key = 'cfx_path'")
        cfx_row = cursor.fetchone()
        cfx_val = clean_path(cfx_row["value"]) if cfx_row and cfx_row["value"] else ""
        if cfx_val:
            is_bad = (
                _contains_mock_marker(cfx_val)
                or is_system_drive_root(cfx_val)
                or any(paths_overlap(cfx_val, lp) for lp in current_paths)
            )
            if is_bad:
                cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('cfx_path', '')")

        conn.commit()
    finally:
        conn.close()
    save_settings_to_file()
    purge_invalid_card_cache()


def purge_invalid_card_cache():
    """
    Removes any card_files_cache entries whose card_path overlaps a local backup directory
    or system drive root, and repairs legacy self-referential local_path rows that point
    inside their own card_path.
    """
    local_paths = get_local_backup_paths()
    staging_keys = {normalize_abs_key(sp).lower() for sp in get_staging_paths() if sp}
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT DISTINCT card_path FROM card_files_cache")
        cached_cards = [r["card_path"] for r in cursor.fetchall() if r["card_path"]]
        for cp in cached_cards:
            if normalize_abs_key(cp).lower() in staging_keys and not is_system_drive_root(cp):
                continue
            if is_system_drive_root(cp) or any(paths_overlap(cp, lp) for lp in local_paths):
                cursor.execute("DELETE FROM card_files_cache WHERE LOWER(card_path) = ?", (cp.lower(),))

        # Repair legacy self-matched rows where local_path points inside card_path itself
        cursor.execute(
            """
            SELECT id, card_path, local_path, gdrive_status, gdrive_id
            FROM card_files_cache
            WHERE local_path IS NOT NULL AND local_path != ''
            """
        )
        for row in cursor.fetchall():
            cp = row["card_path"] or ""
            lp = row["local_path"] or ""
            if cp and lp and (is_path_within(lp, cp) or is_path_within(resolve_real_path(lp), resolve_real_path(cp))):
                new_overall = "CLOUD_ONLY" if (row["gdrive_status"] == "MATCHED" and row["gdrive_id"]) else "NEW"
                cursor.execute(
                    """
                    UPDATE card_files_cache
                    SET local_status = 'MISSING',
                        local_path = NULL,
                        local_md5 = NULL,
                        overall_status = ?
                    WHERE id = ?
                    """,
                    (new_overall, row["id"]),
                )

        conn.commit()
    finally:
        conn.close()


def purge_mock_data():
    """Removes mock generator files from SQLite so real photography drives are not polluted."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM local_files_cache WHERE LOWER(abs_path) LIKE '%mock_data%'")
        cursor.execute("DELETE FROM gdrive_files_cache WHERE id LIKE 'gdrive_mock_id_%'")
        cursor.execute("DELETE FROM card_files_cache WHERE LOWER(card_path) LIKE '%mock_data%'")

        # Restore real settings from settings.json if present
        load_settings_from_file(conn)

        # Verify local_backup_paths does not contain mock_data
        cursor.execute("SELECT value FROM settings WHERE key = 'local_backup_paths'")
        row = cursor.fetchone()
        current_paths_raw = row["value"] if row else "[]"
        try:
            paths = json.loads(current_paths_raw)
            if not isinstance(paths, list):
                paths = []
        except (json.JSONDecodeError, TypeError):
            paths = []
        cleaned_paths = [clean_path(p) for p in paths if p and not _contains_mock_marker(p)]
        cleaned_paths = [p for p in cleaned_paths if p]
        if not cleaned_paths:
            cursor.execute("SELECT DISTINCT root_dir FROM local_files_cache WHERE root_dir IS NOT NULL AND root_dir != '' AND LOWER(abs_path) NOT LIKE '%mock_data%'")
            cleaned_paths = [clean_path(r["root_dir"]) for r in cursor.fetchall() if r["root_dir"] and os.path.isdir(r["root_dir"])]

        if cleaned_paths:
            cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('local_backup_paths', ?)", (json.dumps(cleaned_paths),))
            cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('local_backup_path', ?)", (cleaned_paths[0],))
            cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('local_save_path', ?)", (cleaned_paths[0],))

        cursor.execute("SELECT value FROM settings WHERE key = 'cfx_path'")
        cfx_row = cursor.fetchone()
        if cfx_row and _contains_mock_marker(cfx_row["value"] or ""):
            cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('cfx_path', '')")

        conn.commit()
    finally:
        conn.close()
    save_settings_to_file()


def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = cursor.fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


def _set_settings_batch(items: Dict[str, str]):
    """Atomically writes multiple settings keys in one SQLite transaction and syncs settings.json."""
    if not items:
        return
    conn = get_connection()
    try:
        with conn:
            conn.executemany(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                [(k, str(v)) for k, v in items.items()],
            )
    finally:
        conn.close()
    if not any(_contains_mock_marker(v) for v in items.values()) and not _is_demo_mode_active():
        save_settings_to_file()


def set_setting(key: str, value: str):
    _set_settings_batch({key: str(value)})


def get_remote_status_token() -> str:
    """Returns the persistent remote read-only status token, creating one if absent."""
    tok = (get_setting("remote_status_token", "") or "").strip()
    if not tok:
        tok = secrets.token_urlsafe(24)
        set_setting("remote_status_token", tok)
    return tok


def regenerate_remote_status_token() -> str:
    """Generates and persists a fresh remote read-only status token."""
    tok = secrets.token_urlsafe(24)
    set_setting("remote_status_token", tok)
    return tok


def get_all_settings() -> Dict[str, Any]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT key, value FROM settings")
        rows = cursor.fetchall()
    finally:
        conn.close()
    data = {row["key"]: row["value"] for row in rows}

    try:
        raw_local = json.loads(data.get("local_backup_paths", "[]"))
        if not isinstance(raw_local, list):
            raw_local = []
        data["local_backup_paths_list"] = [clean_path(p) for p in raw_local if clean_path(p)]
    except (json.JSONDecodeError, TypeError):
        lp = clean_path(data.get("local_backup_path", ""))
        data["local_backup_paths_list"] = [lp] if lp else []

    try:
        raw_gdrive = json.loads(data.get("gdrive_folder_ids", "[]"))
        if not isinstance(raw_gdrive, list):
            raw_gdrive = []
        data["gdrive_folder_ids_list"] = [str(fid).replace('"', "").replace("'", "").strip() for fid in raw_gdrive if fid]
    except (json.JSONDecodeError, TypeError):
        gid = str(data.get("gdrive_folder_id", "")).replace('"', "").replace("'", "").strip()
        data["gdrive_folder_ids_list"] = [gid] if gid else []

    data["local_save_path"] = get_local_save_path()
    data["gdrive_save_folder_id"] = get_gdrive_save_folder_id()
    data["matching_strictness"] = get_matching_strictness()
    data["cfx_path"] = clean_path(data.get("cfx_path", ""))
    data["staging_path"] = get_staging_path()
    data["staging_paths_list"] = get_staging_paths()
    smart_mode = (data.get("smart_delete_source_mode") or "cloud_verified").strip().lower()
    if smart_mode not in ("cloud_verified", "after_local_copy", "never"):
        smart_mode = "cloud_verified"
    data["smart_delete_source_mode"] = smart_mode
    data["local_cache_mode"] = "true" if str(data.get("local_cache_mode", "false")).lower() == "true" else "false"
    data["local_cache_min_free_gb"] = str(data.get("local_cache_min_free_gb") or "15")
    data["clean_lowres_previews"] = "false" if str(data.get("clean_lowres_previews", "true")).lower() == "false" else "true"
    data["per_camera_routing"] = "true" if str(data.get("per_camera_routing", "false")).lower() == "true" else "false"
    data["remote_monitor_enabled"] = "true" if str(data.get("remote_monitor_enabled", "false")).lower() == "true" else "false"
    data["remote_monitor_port"] = str(data.get("remote_monitor_port") or "8765")
    data["remote_status_token"] = str(data.get("remote_status_token") or "")
    data["discord_notify_enabled"] = "true" if str(data.get("discord_notify_enabled", "false")).lower() == "true" else "false"
    data["discord_webhook_url"] = str(data.get("discord_webhook_url") or "").strip()
    data["discord_mention_user_id"] = str(data.get("discord_mention_user_id") or "").strip()
    return data


def _is_demo_mode_active() -> bool:
    cfx = get_setting("cfx_path", "") or ""
    return "mock_data" in cfx.lower()


# Multiple Local Backup Paths Helpers
def get_local_backup_paths() -> List[str]:
    allow_mock = _is_demo_mode_active()
    raw = get_setting("local_backup_paths", "[]") or "[]"
    paths: List[Any] = []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            paths = parsed
    except (json.JSONDecodeError, TypeError):
        pass
    if not paths:
        legacy = get_setting("local_backup_path", "")
        if legacy and legacy.strip() and (allow_mock or not _contains_mock_marker(legacy)):
            paths = [legacy.strip()]
    cleaned: List[str] = []
    seen_keys: set[str] = set()
    for p in paths:
        cp = clean_path(p)
        if cp and (allow_mock or not _contains_mock_marker(cp)):
            k = normalize_abs_key(cp)
            if k not in seen_keys:
                seen_keys.add(k)
                cleaned.append(cp)
    return cleaned


def set_local_backup_paths(paths: List[str]):
    cleaned: List[str] = []
    seen_keys: set[str] = set()
    for p in paths:
        cp = clean_path(p)
        if cp:
            k = normalize_abs_key(cp)
            if k not in seen_keys:
                seen_keys.add(k)
                cleaned.append(cp)
    batch: Dict[str, str] = {"local_backup_paths": json.dumps(cleaned)}
    if cleaned:
        batch["local_backup_path"] = cleaned[0]
        current_save = clean_path(get_setting("local_save_path", ""))
        if not current_save or normalize_abs_key(current_save) not in seen_keys:
            batch["local_save_path"] = cleaned[0]
    else:
        batch["local_backup_path"] = ""
        batch["local_save_path"] = ""
    _set_settings_batch(batch)


def get_local_save_path() -> str:
    """Returns the primary local folder where files copied from CFx card are saved."""
    allow_mock = _is_demo_mode_active()
    save_p = clean_path(get_setting("local_save_path", ""))
    if save_p and os.path.isdir(save_p) and (allow_mock or not _contains_mock_marker(save_p)):
        return save_p
    paths = get_local_backup_paths()
    for p in paths:
        if p and os.path.isdir(p):
            return p
    return paths[0] if paths else ""


def set_local_save_path(path: str):
    cp = clean_path(path)
    _set_settings_batch({"local_save_path": cp, "local_backup_path": cp})


def get_staging_paths() -> List[str]:
    """Returns all configured Quick Dump / staging folder paths (deduplicated)."""
    raw = get_setting("staging_paths", "[]") or "[]"
    paths: List[Any] = []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            paths = parsed
    except (json.JSONDecodeError, TypeError):
        pass

    legacy = clean_path(get_setting("staging_path", ""))
    if legacy:
        paths.append(legacy)

    cleaned: List[str] = []
    seen_keys: set[str] = set()
    for p in paths:
        cp = clean_path(p)
        if not cp:
            continue
        key = normalize_abs_key(cp).lower()
        if key not in seen_keys:
            seen_keys.add(key)
            cleaned.append(cp)
    return cleaned


def set_staging_paths(paths: List[str]):
    """Persists Quick Dump staging paths and keeps active staging_path consistent."""
    cleaned: List[str] = []
    seen_keys: set[str] = set()
    for p in paths:
        cp = clean_path(p)
        if not cp:
            continue
        key = normalize_abs_key(cp).lower()
        if key not in seen_keys:
            seen_keys.add(key)
            cleaned.append(cp)

    batch: Dict[str, str] = {"staging_paths": json.dumps(cleaned)}
    current = clean_path(get_setting("staging_path", ""))
    if cleaned:
        if not current or normalize_abs_key(current).lower() not in seen_keys:
            batch["staging_path"] = cleaned[0]
    else:
        batch["staging_path"] = ""
    _set_settings_batch(batch)


def get_staging_path() -> str:
    """Returns the active Quick Dump / staging folder path."""
    active = clean_path(get_setting("staging_path", ""))
    if active:
        return active
    all_paths = get_staging_paths()
    return all_paths[0] if all_paths else ""


def set_staging_path(path: str):
    cp = clean_path(path)
    batch: Dict[str, str] = {"staging_path": cp}
    if cp:
        existing = get_staging_paths()
        key = normalize_abs_key(cp).lower()
        if all(normalize_abs_key(p).lower() != key for p in existing):
            existing.append(cp)
            batch["staging_paths"] = json.dumps(existing)
    _set_settings_batch(batch)


def get_active_source_mode() -> str:
    """Returns 'staging' or 'card'."""
    val = (get_setting("active_source_mode", "card") or "card").strip().lower()
    return "staging" if val == "staging" else "card"


def set_active_source_mode(mode: str):
    norm = "staging" if str(mode).strip().lower() == "staging" else "card"
    set_setting("active_source_mode", norm)


# Multiple Google Drive Folder IDs Helpers
def get_gdrive_folder_ids() -> List[str]:
    raw = get_setting("gdrive_folder_ids", "[]") or "[]"
    fids: List[Any] = []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            fids = parsed
    except (json.JSONDecodeError, TypeError):
        pass
    if not fids:
        legacy = get_setting("gdrive_folder_id", "")
        if legacy and legacy.strip() and "mock" not in legacy.lower():
            fids = [legacy.strip()]
    cleaned = []
    for f in fids:
        cf = str(f).replace('"', "").replace("'", "").strip()
        if cf and "mock" not in cf.lower() and cf not in cleaned:
            cleaned.append(cf)
    return cleaned


def set_gdrive_folder_ids(folder_ids: List[str]):
    cleaned = []
    for f in folder_ids:
        cf = str(f).replace('"', "").replace("'", "").strip()
        if cf and cf not in cleaned:
            cleaned.append(cf)
    batch: Dict[str, str] = {"gdrive_folder_ids": json.dumps(cleaned)}
    if cleaned:
        batch["gdrive_folder_id"] = cleaned[0]
        current_save = str(get_setting("gdrive_save_folder_id", "")).replace('"', "").replace("'", "").strip()
        if not current_save or current_save not in cleaned:
            batch["gdrive_save_folder_id"] = cleaned[0]
    else:
        batch["gdrive_folder_id"] = ""
        batch["gdrive_save_folder_id"] = ""
    _set_settings_batch(batch)


def get_gdrive_save_folder_id() -> str:
    """Returns the primary Google Drive folder ID where uploaded files are saved."""
    save_id = str(get_setting("gdrive_save_folder_id", "")).replace('"', "").replace("'", "").strip()
    if save_id and "mock" not in save_id.lower():
        return save_id
    folder_ids = get_gdrive_folder_ids()
    return folder_ids[0] if folder_ids else ""


def set_gdrive_save_folder_id(folder_id: str):
    cf = str(folder_id).replace('"', "").replace("'", "").strip()
    _set_settings_batch({"gdrive_save_folder_id": cf, "gdrive_folder_id": cf})


def get_matching_strictness() -> str:
    mode = get_setting("matching_strictness", "filename_only")
    if mode not in ("filename_only", "filename_and_size", "md5"):
        return "filename_only"
    return mode


# Folder Counts Breakdown for Settings UI
def get_local_folder_counts() -> Dict[str, int]:
    """Returns mapping of root_dir -> indexed file count."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT root_dir, COUNT(*) as cnt FROM local_files_cache WHERE root_dir IS NOT NULL AND root_dir != '' GROUP BY root_dir")
        rows = cursor.fetchall()
        return {row["root_dir"]: row["cnt"] for row in rows}
    finally:
        conn.close()


def get_gdrive_folder_counts() -> Dict[str, int]:
    """Returns mapping of parent_id -> indexed file count."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT parent_id, COUNT(*) as cnt FROM gdrive_files_cache WHERE parent_id IS NOT NULL AND parent_id != '' GROUP BY parent_id")
        rows = cursor.fetchall()
        return {row["parent_id"]: row["cnt"] for row in rows}
    finally:
        conn.close()


# Local Cache Operations (keyed by abs_path_key UNIQUE)
def upsert_local_file(
    rel_path: str,
    abs_path: str,
    filename: str,
    file_size: int,
    mtime: float,
    md5: Optional[str] = None,
    root_dir: Optional[str] = None,
):
    norm_abs = normalize_abs_path(abs_path)
    abs_key = normalize_abs_key(norm_abs)
    clean_root = clean_path(root_dir) if root_dir else None
    now = datetime.now(timezone.utc).isoformat()
    fname_lower = filename.strip().lower()
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO local_files_cache (
                abs_path_key, abs_path, rel_path, root_dir, filename, filename_lower,
                file_size, mtime, md5, last_scanned
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(abs_path_key) DO UPDATE SET
                abs_path=excluded.abs_path,
                rel_path=excluded.rel_path,
                root_dir=COALESCE(excluded.root_dir, local_files_cache.root_dir),
                filename=excluded.filename,
                filename_lower=excluded.filename_lower,
                file_size=excluded.file_size,
                mtime=excluded.mtime,
                md5=COALESCE(excluded.md5, local_files_cache.md5),
                last_scanned=excluded.last_scanned
        """, (abs_key, norm_abs, normalize_rel_path(rel_path), clean_root, filename, fname_lower, file_size, mtime, md5, now))
        conn.commit()
    finally:
        conn.close()


def batch_upsert_local_files(items: List[Tuple[str, str, str, Optional[str], int, float, Optional[str]]]):
    """
    Batches local cache upserts inside a single transaction.
    Each item tuple: (abs_path, rel_path, filename, root_dir, file_size, mtime, md5)
    """
    if not items:
        return
    now = datetime.now(timezone.utc).isoformat()
    params = []
    for abs_p, rel_p, fname, root_d, size, mtime, md5_val in items:
        norm_abs = normalize_abs_path(abs_p)
        abs_key = normalize_abs_key(norm_abs)
        clean_root = clean_path(root_d) if root_d else None
        params.append((
            abs_key,
            norm_abs,
            normalize_rel_path(rel_p),
            clean_root,
            fname,
            fname.strip().lower(),
            size,
            mtime,
            md5_val,
            now,
        ))
    conn = get_connection()
    try:
        with conn:
            conn.executemany("""
                INSERT INTO local_files_cache (
                    abs_path_key, abs_path, rel_path, root_dir, filename, filename_lower,
                    file_size, mtime, md5, last_scanned
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(abs_path_key) DO UPDATE SET
                    abs_path=excluded.abs_path,
                    rel_path=excluded.rel_path,
                    root_dir=COALESCE(excluded.root_dir, local_files_cache.root_dir),
                    filename=excluded.filename,
                    filename_lower=excluded.filename_lower,
                    file_size=excluded.file_size,
                    mtime=excluded.mtime,
                    md5=COALESCE(excluded.md5, local_files_cache.md5),
                    last_scanned=excluded.last_scanned
            """, params)
    finally:
        conn.close()


def batch_update_local_md5(items: List[Tuple[str, str]]):
    """Batches MD5 updates for (abs_path, md5) pairs in a single transaction."""
    if not items:
        return
    now = datetime.now(timezone.utc).isoformat()
    params = [(md5_val, now, normalize_abs_key(abs_p)) for abs_p, md5_val in items]
    conn = get_connection()
    try:
        with conn:
            conn.executemany(
                "UPDATE local_files_cache SET md5 = ?, last_scanned = ? WHERE abs_path_key = ?",
                params,
            )
    finally:
        conn.close()


def update_local_file_md5(abs_path: str, md5: str):
    abs_key = normalize_abs_key(abs_path)
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("UPDATE local_files_cache SET md5 = ? WHERE abs_path_key = ?", (md5, abs_key))
        conn.commit()
    finally:
        conn.close()


def _is_within_any_root(abs_p: str, roots_with_real: List[Tuple[str, str]]) -> bool:
    if not abs_p:
        return False
    real_p = resolve_real_path(abs_p)
    for root_p, real_root in roots_with_real:
        if is_path_within(abs_p, root_p) and is_path_within(real_p, real_root):
            return True
    return False


def find_local_match(
    filename: str,
    file_size: int,
    md5: Optional[str] = None,
    matching_mode: str = "filename_only",
    exclude_root: Optional[str] = None,
    allowed_roots: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Pure read-only lookup for a local backup match.
    When matching_mode == 'md5' and md5 is missing/NULL, returns None (never falls back to filename_only).
    When `exclude_root` is provided, candidates residing inside `exclude_root` are ignored so a source
    folder never matches its own files as a backup.
    When `allowed_roots` is provided (or configured `local_backup_paths` is non-empty), candidates
    outside those roots (e.g. stale entries from removed backup folders) are ignored.
    """
    if matching_mode not in ("md5", "filename_and_size", "filename_only"):
        return None
    if matching_mode == "md5" and not md5:
        return None

    effective_roots: Optional[List[str]] = None
    if allowed_roots is not None:
        effective_roots = [clean_path(r) for r in allowed_roots if clean_path(r)]
        if not effective_roots:
            return None
    else:
        configured = get_local_backup_paths()
        if configured:
            effective_roots = configured

    roots_with_real: Optional[List[Tuple[str, str]]] = (
        [(r, resolve_real_path(r)) for r in effective_roots] if effective_roots is not None else None
    )

    conn = get_connection()
    try:
        cursor = conn.cursor()
        if matching_mode == "md5":
            cursor.execute("SELECT * FROM local_files_cache WHERE LOWER(md5) = LOWER(?)", (md5,))
        elif matching_mode == "filename_and_size":
            fname_lower = filename.strip().lower()
            cursor.execute(
                "SELECT * FROM local_files_cache WHERE filename_lower = ? AND file_size = ?",
                (fname_lower, file_size),
            )
        else:
            fname_lower = filename.strip().lower()
            cursor.execute("SELECT * FROM local_files_cache WHERE filename_lower = ?", (fname_lower,))
        rows = cursor.fetchall()
    finally:
        conn.close()

    clean_exclude = clean_path(exclude_root) if exclude_root else ""
    real_exclude = resolve_real_path(clean_exclude) if clean_exclude else ""
    for row in rows:
        abs_p = row["abs_path"]
        if not abs_p:
            continue
        if clean_exclude:
            if is_path_within(abs_p, clean_exclude) or is_path_within(resolve_real_path(abs_p), real_exclude):
                continue
        if roots_with_real is not None and not _is_within_any_root(abs_p, roots_with_real):
            continue
        try:
            if os.path.isfile(abs_p) and os.path.getsize(abs_p) > 0:
                return dict(row)
        except OSError:
            continue
    return None


def prune_stale_local_files(
    discovered_abs_paths: set[str],
    scanned_roots: List[str],
    scan_started_iso: Optional[str] = None,
) -> int:
    """
    Deletes any rows in local_files_cache whose abs_path no longer exists on disk,
    belongs to one of the scanned_roots (via os.path.commonpath) but was not discovered,
    or belongs to a removed/unconfigured backup directory (preserving rows written
    concurrently after scan_started_iso).
    """
    norm_scanned_roots = [clean_path(r) for r in scanned_roots if clean_path(r)]
    norm_scanned_keys = {normalize_abs_key(r) for r in norm_scanned_roots}
    norm_discovered = {normalize_abs_key(p) for p in discovered_abs_paths if p}
    configured_roots = get_local_backup_paths()
    active_roots_with_real: List[Tuple[str, str]] = [
        (r, resolve_real_path(r)) for r in (norm_scanned_roots + configured_roots) if r
    ]

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id, abs_path_key, abs_path, root_dir, last_scanned FROM local_files_cache")
        all_rows = cursor.fetchall()

        stale_ids: List[int] = []
        for r in all_rows:
            row_id = r["id"]
            abs_p = r["abs_path"]
            abs_key = r["abs_path_key"] or (normalize_abs_key(abs_p) if abs_p else "")
            r_dir = r["root_dir"]

            # Check 1: File physically missing from disk
            if not abs_p or not os.path.isfile(abs_p):
                stale_ids.append(row_id)
                continue

            # Check 2: Belongs to scanned directories, but not in discovered set
            in_scanned = False
            if r_dir and normalize_abs_key(r_dir) in norm_scanned_keys:
                in_scanned = True
            else:
                for s_root in norm_scanned_roots:
                    if is_path_within(abs_p, s_root):
                        in_scanned = True
                        break

            # Check 3: Removed from configured local_backup_paths (when backup paths are configured)
            outside_active = bool(configured_roots) and not _is_within_any_root(abs_p, active_roots_with_real)

            if (in_scanned and abs_key not in norm_discovered) or outside_active:
                if scan_started_iso and r["last_scanned"] and str(r["last_scanned"]) >= scan_started_iso:
                    continue
                stale_ids.append(row_id)

        if stale_ids:
            with conn:
                for i in range(0, len(stale_ids), 500):
                    chunk = stale_ids[i:i + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    conn.execute(f"DELETE FROM local_files_cache WHERE id IN ({placeholders})", chunk)

        return len(stale_ids)
    finally:
        conn.close()


def remove_stale_local_file_by_path(abs_path: str):
    """Purges a single local cache entry by normalized absolute path."""
    if not abs_path:
        return
    abs_key = normalize_abs_key(abs_path)
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "DELETE FROM local_files_cache WHERE abs_path_key = ? OR LOWER(abs_path) = ?",
            (abs_key, os.path.normpath(abs_path).lower()),
        )
        conn.commit()
    finally:
        conn.close()


def clear_local_cache(keep_non_mock: bool = False):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if keep_non_mock:
            cursor.execute("DELETE FROM local_files_cache WHERE LOWER(abs_path) LIKE '%mock_data%'")
        else:
            cursor.execute("DELETE FROM local_files_cache")
        conn.commit()
    finally:
        conn.close()


# Google Drive Cache Operations
def upsert_gdrive_file(
    id: str,
    name: str,
    size: int,
    md5_checksum: Optional[str],
    mime_type: Optional[str],
    parent_id: Optional[str],
    web_view_link: Optional[str],
    modified_time: Optional[str],
    crawl_id: Optional[str] = None,
):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        now = datetime.now(timezone.utc).isoformat()
        n_lower = name.strip().lower()
        cursor.execute("""
            INSERT INTO gdrive_files_cache (
                id, name, name_lower, size, md5_checksum, mime_type,
                parent_id, web_view_link, modified_time, crawl_id, last_indexed
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name=excluded.name,
                name_lower=excluded.name_lower,
                size=excluded.size,
                md5_checksum=excluded.md5_checksum,
                mime_type=excluded.mime_type,
                parent_id=excluded.parent_id,
                web_view_link=excluded.web_view_link,
                modified_time=excluded.modified_time,
                crawl_id=COALESCE(excluded.crawl_id, gdrive_files_cache.crawl_id),
                last_indexed=excluded.last_indexed
        """, (id, name, n_lower, size, md5_checksum, mime_type, parent_id, web_view_link, modified_time, crawl_id, now))
        conn.commit()
    finally:
        conn.close()


def batch_upsert_gdrive_files(files: List[Dict[str, Any]], crawl_id: Optional[str] = None):
    if not files:
        return
    now = datetime.now(timezone.utc).isoformat()
    params = []
    for f in files:
        name = f.get("name", "")
        n_lower = name.strip().lower()
        params.append((
            f.get("id"),
            name,
            n_lower,
            int(f.get("size", 0)) if f.get("size") is not None else 0,
            f.get("md5Checksum"),
            f.get("mimeType"),
            f.get("parentId"),
            f.get("webViewLink"),
            f.get("modifiedTime"),
            crawl_id,
            now,
        ))
    conn = get_connection()
    try:
        with conn:
            conn.executemany("""
                INSERT INTO gdrive_files_cache (
                    id, name, name_lower, size, md5_checksum, mime_type,
                    parent_id, web_view_link, modified_time, crawl_id, last_indexed
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    name_lower=excluded.name_lower,
                    size=excluded.size,
                    md5_checksum=excluded.md5_checksum,
                    mime_type=excluded.mime_type,
                    parent_id=excluded.parent_id,
                    web_view_link=excluded.web_view_link,
                    modified_time=excluded.modified_time,
                    crawl_id=excluded.crawl_id,
                    last_indexed=excluded.last_indexed
            """, params)
    finally:
        conn.close()


def finalize_gdrive_crawl(crawl_id: str) -> int:
    """
    Atomically prunes stale Google Drive cache rows that were not seen in the completed crawl_id.
    Preserves rows uploaded concurrently during the crawl (crawl_id IS NULL and last_indexed >= crawl start)
    only if needed, or deletes any row with crawl_id != ? or crawl_id IS NULL from older crawls.
    """
    conn = get_connection()
    try:
        with conn:
            cursor = conn.execute(
                "DELETE FROM gdrive_files_cache WHERE crawl_id IS NULL OR crawl_id != ?",
                (crawl_id,),
            )
            return cursor.rowcount
    finally:
        conn.close()


def find_gdrive_match(
    name: str,
    size: int,
    md5: Optional[str] = None,
    matching_mode: str = "filename_only",
) -> Optional[Dict[str, Any]]:
    """
    When matching_mode == 'md5' and md5 is missing/NULL, returns None (never falls back to filename_only).
    """
    if matching_mode not in ("md5", "filename_and_size", "filename_only"):
        return None
    if matching_mode == "md5" and not md5:
        return None

    conn = get_connection()
    try:
        cursor = conn.cursor()
        if matching_mode == "md5":
            cursor.execute("SELECT * FROM gdrive_files_cache WHERE LOWER(md5_checksum) = LOWER(?) LIMIT 1", (md5,))
        elif matching_mode == "filename_and_size":
            n_lower = name.strip().lower()
            cursor.execute(
                "SELECT * FROM gdrive_files_cache WHERE name_lower = ? AND size = ? LIMIT 1",
                (n_lower, size),
            )
        else:
            n_lower = name.strip().lower()
            cursor.execute("SELECT * FROM gdrive_files_cache WHERE name_lower = ? LIMIT 1", (n_lower,))
        row = cursor.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def clear_gdrive_cache():
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM gdrive_files_cache")
        conn.commit()
    finally:
        conn.close()


def get_gdrive_cache_count() -> int:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as cnt FROM gdrive_files_cache")
        row = cursor.fetchone()
        return row["cnt"] if row else 0
    finally:
        conn.close()


def get_local_cache_count() -> int:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as cnt FROM local_files_cache")
        row = cursor.fetchone()
        return row["cnt"] if row else 0
    finally:
        conn.close()


# Card Files & Scan Results
def clear_card_files_cache(card_path: Optional[str] = None):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if card_path:
            norm_card = normalize_abs_key(card_path)
            cursor.execute("DELETE FROM card_files_cache WHERE LOWER(card_path) = ?", (norm_card.lower(),))
        else:
            cursor.execute("DELETE FROM card_files_cache")
        conn.commit()
    finally:
        conn.close()


def save_card_scan_results(results: List[Dict[str, Any]], card_path: Optional[str] = None):
    if not card_path and results:
        card_path = results[0].get("card_path")
    if not card_path:
        return

    norm_card = normalize_abs_key(card_path)
    now = datetime.now(timezone.utc).isoformat()
    params = []
    for r in results:
        c_path = normalize_abs_key(r.get("card_path") or card_path)
        rel_p = normalize_rel_path(r.get("rel_path") or "")
        if not rel_p:
            continue
        params.append((
            c_path,
            rel_p,
            r.get("filename"),
            r.get("file_size"),
            r.get("extension"),
            r.get("mtime"),
            r.get("capture_date"),
            r.get("md5"),
            r.get("match_mode"),
            r.get("local_status"),
            r.get("local_path"),
            r.get("local_md5"),
            r.get("gdrive_status"),
            r.get("gdrive_id"),
            r.get("gdrive_link"),
            r.get("gdrive_md5"),
            r.get("overall_status"),
            now,
        ))

    conn = get_connection()
    try:
        with conn:
            conn.execute("DELETE FROM card_files_cache WHERE LOWER(card_path) = ?", (norm_card.lower(),))
            if params:
                conn.executemany("""
                    INSERT INTO card_files_cache (
                        card_path, rel_path, filename, file_size, extension, mtime,
                        capture_date, md5, match_mode, local_status, local_path, local_md5,
                        gdrive_status, gdrive_id, gdrive_link, gdrive_md5,
                        overall_status, last_scanned
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, params)
    finally:
        conn.close()


def update_card_file_status(
    rel_path: Optional[str] = None,
    card_path: Optional[str] = None,
    row_id: Optional[int] = None,
    md5: Any = _UNSET,
    match_mode: Any = _UNSET,
    local_status: Any = _UNSET,
    local_path: Any = _UNSET,
    local_md5: Any = _UNSET,
    gdrive_status: Any = _UNSET,
    gdrive_id: Any = _UNSET,
    gdrive_link: Any = _UNSET,
    gdrive_md5: Any = _UNSET,
    overall_status: Any = _UNSET,
) -> Optional[Dict[str, Any]]:
    """
    Updates a card_files_cache row strictly by row_id or (LOWER(card_path), LOWER(REPLACE(rel_path, '\\', '/'))).
    Uses _UNSET sentinel so passing None (e.g. local_path=None) writes SQL NULL.
    Returns the updated row dictionary (or None if no row matched).
    """
    updates: List[str] = []
    params: List[Any] = []

    field_map = [
        ("md5", md5),
        ("match_mode", match_mode),
        ("local_status", local_status),
        ("local_path", local_path),
        ("local_md5", local_md5),
        ("gdrive_status", gdrive_status),
        ("gdrive_id", gdrive_id),
        ("gdrive_link", gdrive_link),
        ("gdrive_md5", gdrive_md5),
        ("overall_status", overall_status),
    ]
    for col, val in field_map:
        if val is not _UNSET:
            updates.append(f"{col} = ?")
            params.append(val)

    if overall_status is _UNSET and (local_status is not _UNSET or gdrive_status is not _UNSET):
        eff_local = "?" if local_status is not _UNSET else "local_status"
        eff_gdrive = "?" if gdrive_status is not _UNSET else "gdrive_status"
        updates.append(
            f"overall_status = CASE "
            f"WHEN {eff_local} = 'MATCHED' AND {eff_gdrive} = 'MATCHED' THEN 'FULLY_BACKED_UP' "
            f"WHEN {eff_local} = 'MATCHED' THEN 'LOCAL_ONLY' "
            f"WHEN {eff_gdrive} = 'MATCHED' THEN 'CLOUD_ONLY' "
            f"ELSE 'NEW' END"
        )
        if local_status is not _UNSET:
            params.append(local_status)
        if gdrive_status is not _UNSET:
            params.append(gdrive_status)
        if local_status is not _UNSET:
            params.append(local_status)
        if gdrive_status is not _UNSET:
            params.append(gdrive_status)

    if not updates:
        return None

    conn = get_connection()
    try:
        cursor = conn.cursor()
        if row_id is not None:
            params.append(int(row_id))
            cursor.execute(f"UPDATE card_files_cache SET {', '.join(updates)} WHERE id = ?", tuple(params))
            conn.commit()
            cursor.execute(
                """SELECT id, card_path, rel_path, filename, local_status, local_path, local_md5,
                          gdrive_status, gdrive_id, gdrive_link, gdrive_md5, overall_status
                   FROM card_files_cache WHERE id = ? LIMIT 1""",
                (int(row_id),),
            )
            row = cursor.fetchone()
            return dict(row) if row else None
        elif card_path and rel_path:
            norm_card = normalize_abs_key(card_path).lower()
            rp_norm = normalize_rel_path(rel_path).lower()
            params.extend([norm_card, rp_norm])
            cursor.execute(
                f"""UPDATE card_files_cache
                    SET {', '.join(updates)}
                    WHERE LOWER(card_path) = ?
                      AND LOWER(REPLACE(rel_path, '\\', '/')) = ?""",
                tuple(params),
            )
            conn.commit()
            cursor.execute(
                """SELECT id, card_path, rel_path, filename, local_status, local_path, local_md5,
                          gdrive_status, gdrive_id, gdrive_link, gdrive_md5, overall_status
                   FROM card_files_cache
                   WHERE LOWER(card_path) = ?
                     AND LOWER(REPLACE(rel_path, '\\', '/')) = ?
                   LIMIT 1""",
                (norm_card, rp_norm),
            )
            row = cursor.fetchone()
            return dict(row) if row else None
        else:
            raise ValueError("update_card_file_status requires either row_id or both (card_path, rel_path).")
    finally:
        conn.close()


def record_gdrive_upload_match(
    drive_id: str,
    name: str,
    size: int,
    md5_checksum: str,
    mime_type: str,
    parent_id: str,
    web_view_link: Optional[str],
    modified_time: Optional[str],
    rel_path: str,
    card_path: str,
    row_id: Optional[int] = None,
    card_md5: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Atomically upserts a Google Drive file record and marks the matching card row as MATCHED
    in a single SQLite transaction, preserving local_status -> FULLY_BACKED_UP / CLOUD_ONLY.
    """
    if row_id is None and not (card_path and rel_path):
        raise ValueError("record_gdrive_upload_match requires either row_id or both (card_path, rel_path).")

    conn = get_connection()
    try:
        cursor = conn.cursor()
        now = datetime.now(timezone.utc).isoformat()
        n_lower = name.strip().lower()
        cursor.execute(
            """
            INSERT INTO gdrive_files_cache (
                id, name, name_lower, size, md5_checksum, mime_type,
                parent_id, web_view_link, modified_time, crawl_id, last_indexed
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
            ON CONFLICT(id) DO UPDATE SET
                name=excluded.name,
                name_lower=excluded.name_lower,
                size=excluded.size,
                md5_checksum=excluded.md5_checksum,
                mime_type=excluded.mime_type,
                parent_id=excluded.parent_id,
                web_view_link=excluded.web_view_link,
                modified_time=excluded.modified_time,
                crawl_id=COALESCE(excluded.crawl_id, gdrive_files_cache.crawl_id),
                last_indexed=excluded.last_indexed
            """,
            (drive_id, name, n_lower, size, md5_checksum, mime_type, parent_id, web_view_link, modified_time, now),
        )

        effective_card_md5 = card_md5.strip() if isinstance(card_md5, str) and card_md5.strip() else None
        set_clause = """
            gdrive_status = 'MATCHED',
            gdrive_id = ?,
            gdrive_link = ?,
            gdrive_md5 = ?,
            md5 = COALESCE(?, md5),
            overall_status = CASE
                WHEN local_status = 'MATCHED' THEN 'FULLY_BACKED_UP'
                ELSE 'CLOUD_ONLY'
            END
        """
        if row_id is not None:
            cursor.execute(
                f"UPDATE card_files_cache SET {set_clause} WHERE id = ?",
                (drive_id, web_view_link, md5_checksum, effective_card_md5, int(row_id)),
            )
            conn.commit()
            cursor.execute(
                """SELECT id, card_path, rel_path, filename, local_status, local_path, local_md5,
                          gdrive_status, gdrive_id, gdrive_link, gdrive_md5, overall_status
                   FROM card_files_cache WHERE id = ? LIMIT 1""",
                (int(row_id),),
            )
        else:
            norm_card = normalize_abs_key(card_path).lower()
            rp_norm = normalize_rel_path(rel_path).lower()
            cursor.execute(
                f"""UPDATE card_files_cache
                    SET {set_clause}
                    WHERE LOWER(card_path) = ?
                      AND LOWER(REPLACE(rel_path, '\\', '/')) = ?""",
                (drive_id, web_view_link, md5_checksum, effective_card_md5, norm_card, rp_norm),
            )
            conn.commit()
            cursor.execute(
                """SELECT id, card_path, rel_path, filename, local_status, local_path, local_md5,
                          gdrive_status, gdrive_id, gdrive_link, gdrive_md5, overall_status
                   FROM card_files_cache
                   WHERE LOWER(card_path) = ?
                     AND LOWER(REPLACE(rel_path, '\\', '/')) = ?
                   LIMIT 1""",
                (norm_card, rp_norm),
            )
        row = cursor.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_card_file_md5(row_id: int) -> Optional[str]:
    """Read-only lookup of card MD5 checksum for a card_files_cache row."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT md5 FROM card_files_cache WHERE id = ? LIMIT 1", (int(row_id),))
        row = cursor.fetchone()
        return row["md5"] if row else None
    finally:
        conn.close()


def get_verified_local_copy_path(row_id: int, card_candidate: str, expected_size: int) -> Optional[str]:
    """
    Checks if a verified local copy exists for row_id (by exact MD5 and byte size) so an
    active Google Drive upload worker can read from fast local storage instead of the card.
    """
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT md5, local_path, local_md5 FROM card_files_cache WHERE id = ? LIMIT 1",
            (int(row_id),),
        )
        row = cursor.fetchone()
    finally:
        conn.close()

    if not row:
        return None
    local_path = row["local_path"]
    card_md5 = (row["md5"] or "").strip().lower()
    local_md5 = (row["local_md5"] or "").strip().lower()
    if not local_path or not card_md5 or not local_md5 or card_md5 != local_md5:
        return None
    if not os.path.isfile(local_path):
        return None
    if normalize_abs_key(local_path) == normalize_abs_key(card_candidate):
        return None
    try:
        if os.path.getsize(local_path) != int(expected_size):
            return None
    except OSError:
        return None
    return local_path


def get_card_files_list(card_path: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if card_path:
            norm_card = normalize_abs_key(card_path).lower()
            cursor.execute("SELECT * FROM card_files_cache WHERE LOWER(card_path) = ? ORDER BY filename ASC", (norm_card,))
        else:
            cursor.execute("SELECT * FROM card_files_cache ORDER BY filename ASC")
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_card_scan_results(filter_status: Optional[str] = None, card_path: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        query = "SELECT * FROM card_files_cache"
        params: List[Any] = []
        conditions: List[str] = []

        if card_path:
            norm_card = normalize_abs_key(card_path).lower()
            conditions.append("LOWER(card_path) = ?")
            params.append(norm_card)

        if filter_status and filter_status != "ALL":
            conditions.append("overall_status = ?")
            params.append(filter_status)

        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY filename ASC"

        cursor.execute(query, tuple(params))
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_summary_stats(card_path: Optional[str] = None) -> Dict[str, Any]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        query = """
            SELECT 
                COUNT(*) as total_files,
                SUM(file_size) as total_bytes,
                SUM(CASE WHEN overall_status = 'FULLY_BACKED_UP' THEN 1 ELSE 0 END) as fully_backed_up,
                SUM(CASE WHEN overall_status = 'FULLY_BACKED_UP' THEN file_size ELSE 0 END) as fully_backed_up_bytes,
                SUM(CASE WHEN overall_status = 'LOCAL_ONLY' THEN 1 ELSE 0 END) as local_only,
                SUM(CASE WHEN overall_status = 'LOCAL_ONLY' THEN file_size ELSE 0 END) as local_only_bytes,
                SUM(CASE WHEN overall_status = 'CLOUD_ONLY' THEN 1 ELSE 0 END) as cloud_only,
                SUM(CASE WHEN overall_status = 'CLOUD_ONLY' THEN file_size ELSE 0 END) as cloud_only_bytes,
                SUM(CASE WHEN overall_status = 'NEW' THEN 1 ELSE 0 END) as new_count,
                SUM(CASE WHEN overall_status = 'NEW' THEN file_size ELSE 0 END) as new_bytes
            FROM card_files_cache
        """
        params: List[Any] = []
        if card_path:
            norm_card = normalize_abs_key(card_path).lower()
            query += " WHERE LOWER(card_path) = ?"
            params.append(norm_card)

        cursor.execute(query, tuple(params))
        row = cursor.fetchone()
    finally:
        conn.close()
    if row and row["total_files"]:
        return {
            "total_files": row["total_files"] or 0,
            "total_bytes": row["total_bytes"] or 0,
            "fully_backed_up": row["fully_backed_up"] or 0,
            "fully_backed_up_bytes": row["fully_backed_up_bytes"] or 0,
            "local_only": row["local_only"] or 0,
            "local_only_bytes": row["local_only_bytes"] or 0,
            "cloud_only": row["cloud_only"] or 0,
            "cloud_only_bytes": row["cloud_only_bytes"] or 0,
            "new_count": row["new_count"] or 0,
            "new_bytes": row["new_bytes"] or 0,
        }
    return {
        "total_files": 0,
        "total_bytes": 0,
        "fully_backed_up": 0,
        "fully_backed_up_bytes": 0,
        "local_only": 0,
        "local_only_bytes": 0,
        "cloud_only": 0,
        "cloud_only_bytes": 0,
        "new_count": 0,
        "new_bytes": 0,
    }


def delete_card_files(
    card_path: str,
    rel_paths: Optional[List[str]] = None,
    row_ids: Optional[List[int]] = None,
):
    """
    Removes records of deleted card files from card_files_cache strictly by row id
    or (LOWER(card_path), LOWER(REPLACE(rel_path, '\\', '/'))). Never matches bare filename.
    """
    if not rel_paths and not row_ids:
        return
    norm_card = normalize_abs_key(card_path).lower()
    conn = get_connection()
    try:
        with conn:
            if row_ids:
                clean_ids = [int(rid) for rid in row_ids if rid is not None]
                for i in range(0, len(clean_ids), 500):
                    chunk = clean_ids[i:i + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    conn.execute(
                        f"DELETE FROM card_files_cache WHERE LOWER(card_path) = ? AND id IN ({placeholders})",
                        (norm_card, *chunk),
                    )
            if rel_paths:
                norm_rels = list({normalize_rel_path(p).lower() for p in rel_paths if normalize_rel_path(p)})
                for i in range(0, len(norm_rels), 500):
                    chunk = norm_rels[i:i + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    conn.execute(
                        f"""DELETE FROM card_files_cache
                            WHERE LOWER(card_path) = ?
                              AND LOWER(REPLACE(rel_path, '\\', '/')) IN ({placeholders})""",
                        (norm_card, *chunk),
                    )
    finally:
        conn.close()


def add_log(level: str, message: str, details: Optional[str] = None):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO activity_logs (level, message, details) VALUES (?, ?, ?)", (level, message, details))
        conn.commit()
    finally:
        conn.close()


def get_recent_logs(limit: int = 50) -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM activity_logs ORDER BY id DESC LIMIT ?", (limit,))
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()
