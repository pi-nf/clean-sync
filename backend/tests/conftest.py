import os
import sys
import hashlib
import pytest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import database
import gdrive
import main


TEST_TOKEN = "test-app-token-1234567890"


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """
    Completely isolates SQLite DB, settings.json, OAuth token/credentials,
    JobManager, and APP_TOKEN inside tmp_path so tests never touch real user state.
    """
    db_file = tmp_path / "test_sync_checker.db"
    settings_file = tmp_path / "test_settings.json"
    token_file = tmp_path / "test_token.json"
    creds_file = tmp_path / "test_credentials.json"

    monkeypatch.setattr(database, "DB_PATH", str(db_file))
    monkeypatch.setattr(database, "SETTINGS_PATH", str(settings_file))
    monkeypatch.setattr(gdrive, "TOKEN_PATH", str(token_file))
    monkeypatch.setattr(gdrive, "CREDENTIALS_PATH", str(creds_file))
    monkeypatch.setattr(main, "APP_TOKEN", TEST_TOKEN)
    monkeypatch.setattr(main, "job_manager", main.JobManager())
    main.clear_card_walk_cache()

    database.init_db()

    card_dir = tmp_path / "card_vol"
    backup_dir = tmp_path / "local_backup"
    card_dir.mkdir(parents=True, exist_ok=True)
    backup_dir.mkdir(parents=True, exist_ok=True)

    return {
        "tmp_path": tmp_path,
        "db_path": db_file,
        "settings_path": settings_file,
        "card_dir": card_dir,
        "backup_dir": backup_dir,
        "token": TEST_TOKEN,
    }


def write_media_file(path, payload: bytes) -> str:
    """Writes a >= 1024-byte media file and returns its hex MD5."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if len(payload) < 1024:
        payload = payload + (b"X" * (1024 - len(payload)))
    path.write_bytes(payload)
    return hashlib.md5(payload).hexdigest()
