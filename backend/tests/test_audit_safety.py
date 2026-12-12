import ast
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

import database
import gdrive
import main
import mock_generator
import scanner
import volume_detector
from conftest import write_media_file


# ----------------- 1. Google Drive Write-Only / Non-Destructive Guarantees ----------------- #

def test_gdrive_module_contains_no_destructive_api_calls_and_exact_scopes():
    assert set(gdrive.SCOPES) == {
        "https://www.googleapis.com/auth/drive.metadata.readonly",
        "https://www.googleapis.com/auth/drive.file",
    }

    src_path = Path(gdrive.__file__)
    source = src_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    forbidden_drive_attrs = {"delete", "update", "emptyTrash"}
    forbidden_http_attrs = {"delete", "patch"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in forbidden_http_attrs:
                raise AssertionError(f"Forbidden HTTP mutating call '.{attr}()' found at line {node.lineno}")
            if attr in forbidden_drive_attrs and isinstance(node.func.value, ast.Call):
                inner = node.func.value
                if isinstance(inner.func, ast.Attribute) and inner.func.attr == "files":
                    raise AssertionError(f"Forbidden Drive API call '.files().{attr}()' found at line {node.lineno}")
            if attr == "emptyTrash":
                raise AssertionError(f"Forbidden Drive API call '.emptyTrash()' found at line {node.lineno}")


def test_clean_and_verify_token_purges_overbroad_scopes(isolated_env):
    token_file = Path(gdrive.TOKEN_PATH)
    token_file.write_text(
        json.dumps({
            "token": "tok",
            "refresh_token": "ref",
            "scopes": [
                "https://www.googleapis.com/auth/drive.metadata.readonly",
                "https://www.googleapis.com/auth/drive.file",
                "https://www.googleapis.com/auth/drive",
            ],
        }),
        encoding="utf-8",
    )

    gdrive.clean_and_verify_token()
    assert not token_file.exists()
    assert gdrive.get_drive_credentials() is None


def test_parse_gdrive_folder_id_rejects_query_injection():
    assert gdrive.parse_gdrive_folder_id("folder_123-ABC") == "folder_123-ABC"
    assert (
        gdrive.parse_gdrive_folder_id("https://drive.google.com/drive/folders/1AbC_dEf-99?usp=sharing")
        == "1AbC_dEf-99"
    )
    assert gdrive.parse_gdrive_folder_id("foo' or '1'='1") == ""
    assert gdrive.parse_gdrive_folder_id("folder with spaces") == ""


def test_upload_rejects_non_https_resumable_location(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    database.set_gdrive_save_folder_id("folder123")

    monkeypatch.setattr(gdrive, "MULTIPART_MAX_BYTES", 1024)
    monkeypatch.setattr(gdrive, "CHUNKED_RESUMABLE_THRESHOLD", 64 * 1024)
    monkeypatch.setattr(gdrive.time, "sleep", lambda _s: None)

    vid_path = card_dir / "DCIM" / "100EOSR5" / "MED_HTTP.JPG"
    write_media_file(vid_path, b"http-reject-" + b"a" * 4096)
    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    creds = MagicMock(expired=False, refresh_token="ref", token="tok", scopes=list(gdrive.SCOPES))
    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {"files": []}
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: creds)
    monkeypatch.setattr(gdrive, "build", lambda *a, **k: mock_service)

    class _FakeResp:
        def __init__(self, code, headers=None, json_data=None, text=""):
            self.status_code = code
            self.headers = headers or {}
            self._json = json_data
            self.text = text

        def json(self):
            return self._json

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def close(self):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            return _FakeResp(200, headers={"Location": "http://insecure.example/upload"})

        def put(self, *args, **kwargs):
            raise AssertionError("PUT must never be called for non-HTTPS Location URL")

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert res["uploaded_count"] == 0
    assert len(res["errors"]) == 1
    assert "non-HTTPS" in res["errors"][0]


def test_medium_upload_refreshes_401_and_succeeds(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    database.set_gdrive_save_folder_id("folder123")

    monkeypatch.setattr(gdrive, "MULTIPART_MAX_BYTES", 1024)
    monkeypatch.setattr(gdrive, "CHUNKED_RESUMABLE_THRESHOLD", 64 * 1024)
    monkeypatch.setattr(gdrive, "_persist_credentials", lambda _c: None)

    payload = os.urandom(4096)
    img_path = card_dir / "DCIM" / "100EOSR5" / "MED_401.JPG"
    expected_md5 = write_media_file(img_path, payload)
    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    class _Creds:
        expired = False
        refresh_token = "ref_tok"
        token = "tok_1"
        scopes = list(gdrive.SCOPES)

        def refresh(self, _req):
            self.token = "tok_2"

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {"files": []}
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _Creds())
    monkeypatch.setattr(gdrive, "build", lambda *a, **k: mock_service)

    put_auths = []

    class _FakeResp:
        def __init__(self, code, headers=None, json_data=None, text=""):
            self.status_code = code
            self.headers = headers or {}
            self._json = json_data
            self.text = text

        def json(self):
            return self._json

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def close(self):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            return _FakeResp(200, headers={"Location": "https://upload.example/med/1"})

        def put(self, url, headers=None, data=None, timeout=None):
            auth = (headers or {}).get("Authorization", "")
            put_auths.append(auth)
            body = data.read()
            if auth == "Bearer tok_1":
                return _FakeResp(401, text="Unauthorized")
            assert len(body) == len(payload)
            return _FakeResp(
                200,
                json_data={
                    "id": "drv_med_401",
                    "name": "MED_401.JPG",
                    "size": str(len(payload)),
                    "md5Checksum": hashlib.md5(body).hexdigest(),
                },
            )

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert res["uploaded_count"] == 1
    assert res["uploaded_bytes"] == len(payload)
    assert res["errors"] == []
    assert put_auths == ["Bearer tok_1", "Bearer tok_2"]
    rows = database.get_card_files_list(str(card_dir))
    assert rows[0]["gdrive_md5"] == expected_md5


# ----------------- 2. Deletion Safety Guarantees ----------------- #

def test_delete_always_refuses_new_unbacked_file_even_with_allow_cloud_only(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])

    new_file = card_dir / "DCIM" / "100EOSR5" / "UNBACKED_NEW.JPG"
    write_media_file(new_file, b"unbacked-new-" * 100)

    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/UNBACKED_NEW.JPG",
            "filename": "UNBACKED_NEW.JPG",
            "file_size": new_file.stat().st_size,
            "extension": ".JPG",
            "mtime": new_file.stat().st_mtime,
            "local_status": "MISSING",
            "local_path": None,
            "gdrive_status": "MISSING",
            "gdrive_id": None,
            "overall_status": "NEW",
        }
    ], card_path=str(card_dir))

    res = scanner.delete_backed_up_files_from_card(
        str(card_dir),
        ["DCIM/100EOSR5/UNBACKED_NEW.JPG"],
        allow_cloud_only=True,
    )
    assert res["deleted_count"] == 0
    assert len(res["errors"]) == 1
    assert new_file.is_file()


def test_delete_blocks_hardlink_samefile_and_outside_backup_dir_and_zero_byte(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    outside_dir = isolated_env["tmp_path"] / "outside_unconfigured"
    outside_dir.mkdir(parents=True, exist_ok=True)
    database.set_local_backup_paths([str(backup_dir)])

    # 1. Local path outside configured local_backup_paths must be blocked
    card_out = card_dir / "DCIM" / "100EOSR5" / "OUTSIDE.JPG"
    outside_copy = outside_dir / "OUTSIDE.JPG"
    md5_out = write_media_file(card_out, b"outside-copy-" * 100)
    write_media_file(outside_copy, b"outside-copy-" * 100)

    # 2. Zero-byte file on card must be blocked even if 0-byte copy exists in backup_dir
    card_zero = card_dir / "DCIM" / "100EOSR5" / "ZERO.JPG"
    backup_zero = backup_dir / "ZERO.JPG"
    card_zero.write_bytes(b"")
    backup_zero.write_bytes(b"")

    rows = [
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/OUTSIDE.JPG",
            "filename": "OUTSIDE.JPG",
            "file_size": card_out.stat().st_size,
            "extension": ".JPG",
            "mtime": card_out.stat().st_mtime,
            "md5": md5_out,
            "local_status": "MATCHED",
            "local_path": str(outside_copy),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/ZERO.JPG",
            "filename": "ZERO.JPG",
            "file_size": 0,
            "extension": ".JPG",
            "mtime": card_zero.stat().st_mtime,
            "local_status": "MATCHED",
            "local_path": str(backup_zero),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        },
    ]

    # 3. Hardlink between card file and backup_dir file (same physical inode) must be blocked
    card_hard = card_dir / "DCIM" / "100EOSR5" / "HARDLINK.JPG"
    backup_hard = backup_dir / "HARDLINK.JPG"
    md5_hard = write_media_file(card_hard, b"hardlink-same-inode-" * 100)
    hardlink_created = False
    try:
        os.link(card_hard, backup_hard)
        hardlink_created = True
    except OSError:
        hardlink_created = False

    if hardlink_created:
        rows.append({
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/HARDLINK.JPG",
            "filename": "HARDLINK.JPG",
            "file_size": card_hard.stat().st_size,
            "extension": ".JPG",
            "mtime": card_hard.stat().st_mtime,
            "md5": md5_hard,
            "local_status": "MATCHED",
            "local_path": str(backup_hard),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        })

    database.save_card_scan_results(rows, card_path=str(card_dir))

    res = scanner.delete_backed_up_files_from_card(
        str(card_dir),
        [r["rel_path"] for r in rows],
        allow_cloud_only=False,
    )
    assert res["deleted_count"] == 0
    assert card_out.is_file()
    assert card_zero.is_file()
    if hardlink_created:
        assert card_hard.is_file()
        assert any("points inside the card itself" in e for e in res["errors"])
    assert any("outside configured local backup directories" in e for e in res["errors"])
    assert any("0-byte" in e for e in res["errors"])


def test_delete_and_copy_endpoints_reject_mismatched_source_with_409(isolated_env):
    card_dir = isolated_env["card_dir"]
    other_card = isolated_env["tmp_path"] / "other_card"
    other_card.mkdir(parents=True, exist_ok=True)
    backup_dir = isolated_env["backup_dir"]

    card_file = card_dir / "DCIM" / "100EOSR5" / "MISMATCH.JPG"
    write_media_file(card_file, b"mismatch-source-" * 100)
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    r_del_card = client.post(
        "/api/actions/delete-from-card",
        json={
            "files": ["DCIM/100EOSR5/MISMATCH.JPG"],
            "card_path": str(other_card),
            "source_mode": "card",
        },
        headers=headers,
    )
    assert r_del_card.status_code == 409

    r_del_mode = client.post(
        "/api/actions/delete-from-card",
        json={
            "files": ["DCIM/100EOSR5/MISMATCH.JPG"],
            "card_path": str(card_dir),
            "source_mode": "staging",
        },
        headers=headers,
    )
    assert r_del_mode.status_code == 409

    r_copy_mismatch = client.post(
        "/api/actions/copy-to-local",
        json={
            "files": ["DCIM/100EOSR5/MISMATCH.JPG"],
            "card_path": str(other_card),
        },
        headers=headers,
    )
    assert r_copy_mismatch.status_code == 409
    assert card_file.is_file()


def test_protected_system_subpaths_rejected_as_card_and_staging():
    if os.name != "nt":
        pytest.skip("Windows-specific system directory path checks")
    sys_drive = os.environ.get("SystemDrive", "C:") + "\\"
    for protected in (
        os.path.join(sys_drive, "Windows", "System32"),
        os.path.join(sys_drive, "Program Files", "SomeApp"),
    ):
        with pytest.raises(ValueError):
            volume_detector.validate_card_path_against_backups(protected, local_paths=[])
        with pytest.raises(ValueError):
            volume_detector.validate_staging_path(protected)


# ----------------- 3. Concurrency, Lock Leaks & Mock Persistence Isolation ----------------- #

def test_upload_queue_busy_does_not_leak_lock_and_release_clears_queue(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    monkeypatch.setattr(main, "get_auth_status", lambda: {"authenticated": True})

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    # While 'scan' on the SAME card is active, upload-queue must return 409 and NOT acquire upload_drive
    assert main.job_manager.try_acquire("scan", "Active scan", target_path=str(card_dir)) is True
    try:
        r_busy = client.post("/api/actions/upload-queue", json={"card_path": str(card_dir)}, headers=headers)
        assert r_busy.status_code == 409
        assert not main.job_manager.is_active("upload_drive")
    finally:
        main.job_manager.release("scan")

    # Releasing upload_drive must clear any remaining queued items
    other_card = isolated_env["tmp_path"] / "other_queued_card"
    other_card.mkdir(parents=True, exist_ok=True)
    assert main.job_manager.try_acquire("upload_drive", "Active upload", target_path=str(card_dir)) is True
    added, already = main.job_manager.enqueue_upload({
        "id": "q1",
        "card_path": str(other_card),
        "label": "Other Card",
        "is_staging": False,
        "files": None,
        "file_count": 1,
        "queued_at": "2026-12-07T00:00:00Z",
    })
    assert added is True and already is False
    assert len(main.job_manager.get_upload_queue()) == 1
    main.job_manager.release("upload_drive")
    assert main.job_manager.get_upload_queue() == []


def test_mock_generator_preserves_real_persisted_settings_json(isolated_env, monkeypatch):
    real_backup = str(isolated_env["backup_dir"])
    database.set_local_backup_paths([real_backup])
    database.set_gdrive_folder_ids(["real_drive_folder_123"])

    settings_file = isolated_env["settings_path"]
    assert settings_file.is_file()
    before_json = json.loads(settings_file.read_text(encoding="utf-8"))
    assert real_backup in json.loads(before_json["local_backup_paths"])
    assert "real_drive_folder_123" in json.loads(before_json["gdrive_folder_ids"])

    mock_root = isolated_env["tmp_path"] / "mock_data"
    monkeypatch.setattr(mock_generator, "MOCK_CFX_DIR", str(mock_root / "cfx_card"))
    monkeypatch.setattr(mock_generator, "MOCK_LOCAL_DIR", str(mock_root / "local_backup"))
    monkeypatch.setattr(
        mock_generator,
        "SAMPLE_FILES",
        [{"name": "_MG_1001.JPG", "size": 2048, "type": "fully_backed_up"}],
    )

    mock_generator.generate_mock_environment()

    after_json = json.loads(settings_file.read_text(encoding="utf-8"))
    assert after_json["local_backup_paths"] == before_json["local_backup_paths"]
    assert after_json["gdrive_folder_ids"] == before_json["gdrive_folder_ids"]


def test_auth_revoke_and_shutdown_blocked_during_active_jobs(isolated_env):
    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    assert main.job_manager.try_acquire("upload_drive", "Uploading") is True
    try:
        assert client.post("/api/gdrive/revoke", headers=headers).status_code == 409
        assert client.post("/api/system/shutdown", headers=headers).status_code == 409
    finally:
        main.job_manager.release("upload_drive")

    assert main.job_manager.try_acquire("delete", "Deleting") is True
    try:
        assert client.post("/api/system/shutdown", headers=headers).status_code == 409
    finally:
        main.job_manager.release("delete")
