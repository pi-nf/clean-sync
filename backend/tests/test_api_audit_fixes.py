import hashlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from fastapi.testclient import TestClient

import database
import gdrive
import main
import scanner
from conftest import write_media_file


class _FakeResponse:
    def __init__(self, status_code: int, json_data=None, headers=None, text: str = ""):
        self.status_code = status_code
        self._json_data = json_data
        self.headers = headers or {}
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")

    def json(self):
        return self._json_data


def _read_all_from_reader(reader) -> bytes:
    chunks = []
    while True:
        chunk = reader.read(128 * 1024)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def test_upload_does_not_skip_unverified_filename_only_cloud_match(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    database.set_gdrive_save_folder_id("folder123")

    old_drive_md5 = hashlib.md5(b"OLD_SHOOT_FILE" * 200).hexdigest()
    database.upsert_gdrive_file(
        id="drv_old_1",
        name="IMG_0001.JPG",
        size=2400,
        md5_checksum=old_drive_md5,
        mime_type="image/jpeg",
        parent_id="folder123",
        web_view_link="https://drive.google.com/file/d/drv_old_1/view",
        modified_time="2026-01-01T00:00:00Z",
    )

    new_payload = b"NEW_SHOOT_FILE_DIFFERENT_BYTES" * 120
    new_path = card_dir / "DCIM" / "100EOSR5" / "IMG_0001.JPG"
    new_md5 = write_media_file(new_path, new_payload)

    # Scan in default filename_only mode -> marks IMG_0001.JPG as gdrive_status='MATCHED' without MD5
    results = scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_only")
    assert results[0]["gdrive_status"] == "MATCHED"
    assert results[0]["md5"] is None

    class _DummyCreds:
        expired = False
        refresh_token = None
        token = "tok"

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {
        "files": [
            {
                "id": "drv_old_1",
                "name": "IMG_0001.JPG",
                "size": "2400",
                "md5Checksum": old_drive_md5,
                "mimeType": "image/jpeg",
                "ownedByMe": True,
            }
        ]
    }
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _DummyCreds())
    monkeypatch.setattr(gdrive, "build", lambda *a, **k: mock_service)

    uploaded = []

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            _read_all_from_reader(data)
            uploaded.append(url)
            return _FakeResponse(
                200,
                {
                    "id": "drv_new_upload",
                    "name": "IMG_0001.JPG",
                    "size": str(len(new_payload)),
                    "md5Checksum": new_md5,
                },
            )

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert len(uploaded) == 1
    assert res["uploaded_count"] == 1
    assert res["errors"] == []

    rows = database.get_card_files_list(str(card_dir))
    assert rows[0]["gdrive_id"] == "drv_new_upload"
    assert rows[0]["gdrive_md5"] == new_md5

    # Now that card md5 == gdrive_md5, a second upload run must skip it cleanly
    res2 = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert res2["uploaded_count"] == 0
    assert res2["total_files"] == 0


def test_index_gdrive_excludes_shortcuts_docs_non_owned_and_trashed_roots(isolated_env, monkeypatch):
    class _DummyCreds:
        expired = False
        refresh_token = None
        token = "tok"

    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _DummyCreds())

    fake_files = [
        # Shortcut with no size/md5
        {
            "id": "shortcut_1",
            "name": "SHORTCUT.CR3",
            "mimeType": "application/vnd.google-apps.shortcut",
            "ownedByMe": True,
            "trashed": False,
        },
        # Google Doc ending with .JPG
        {
            "id": "gdoc_1",
            "name": "NOTES.JPG",
            "mimeType": "application/vnd.google-apps.document",
            "ownedByMe": True,
            "trashed": False,
        },
        # Explicitly shared non-owned file
        {
            "id": "shared_1",
            "name": "SHARED.JPG",
            "size": "4096",
            "md5Checksum": "a" * 32,
            "mimeType": "image/jpeg",
            "ownedByMe": False,
            "trashed": False,
        },
        # Valid owned file missing md5Checksum
        {
            "id": "nomd5_1",
            "name": "NOMD5.JPG",
            "size": "4096",
            "mimeType": "image/jpeg",
            "ownedByMe": True,
            "trashed": False,
        },
        # Valid owned media file
        {
            "id": "valid_1",
            "name": "REAL_001.CR3",
            "size": "25000",
            "md5Checksum": "b" * 32,
            "mimeType": "application/octet-stream",
            "parents": ["root_ok"],
            "ownedByMe": True,
            "trashed": False,
        },
    ]

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {"files": fake_files}
    monkeypatch.setattr(gdrive, "build", lambda *a, **k: mock_service)

    res = gdrive.index_gdrive(search_entire_drive=True)
    assert res["total_files"] == 1
    assert mock_service.close.called

    matched = database.find_gdrive_match("REAL_001.CR3", 25000, matching_mode="filename_only")
    assert matched is not None
    assert matched["id"] == "valid_1"
    assert database.find_gdrive_match("SHORTCUT.CR3", 0, matching_mode="filename_only") is None
    assert database.find_gdrive_match("NOTES.JPG", 0, matching_mode="filename_only") is None
    assert database.find_gdrive_match("SHARED.JPG", 4096, matching_mode="filename_only") is None
    assert database.find_gdrive_match("NOMD5.JPG", 4096, matching_mode="filename_only") is None

    # Folder mode skips trashed configured root folders
    mock_service.reset_mock()
    mock_service.files.return_value.get.return_value.execute.return_value = {
        "id": "trashed_root",
        "name": "Old Folder",
        "mimeType": "application/vnd.google-apps.folder",
        "trashed": True,
    }
    res_trashed = gdrive.index_gdrive(folder_ids=["trashed_root"], search_entire_drive=False)
    assert res_trashed["total_files"] == 0
    assert not mock_service.files.return_value.list.called


def test_live_verifier_rejects_non_owned_and_workspace_items(isolated_env, monkeypatch):
    class _DummyCreds:
        expired = False
        refresh_token = None
        token = "tok"
        valid = True

    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _DummyCreds())
    md5_val = "c" * 32
    responses = {
        "gd_shared": {
            "id": "gd_shared",
            "name": "SHARED.JPG",
            "size": "4096",
            "md5Checksum": md5_val,
            "trashed": False,
            "mimeType": "image/jpeg",
            "ownedByMe": False,
        },
        "gd_shortcut": {
            "id": "gd_shortcut",
            "name": "LINK.JPG",
            "size": "4096",
            "md5Checksum": md5_val,
            "trashed": False,
            "mimeType": "application/vnd.google-apps.shortcut",
            "ownedByMe": True,
        },
        "gd_owned": {
            "id": "gd_owned",
            "name": "OWNED.JPG",
            "size": "4096",
            "md5Checksum": md5_val,
            "trashed": False,
            "mimeType": "image/jpeg",
            "ownedByMe": True,
        },
    }

    def fake_get(self, url, params=None, headers=None, timeout=None):
        fid = url.rsplit("/", 1)[-1]
        return _FakeResponse(200, responses[fid])

    monkeypatch.setattr(requests.Session, "get", fake_get)

    with gdrive.GDriveLiveVerifier() as verifier:
        ok_shared, err_shared = verifier.verify_file("gd_shared", 4096, md5_val)
        assert ok_shared is False
        assert "not owned" in err_shared

        ok_shortcut, err_shortcut = verifier.verify_file("gd_shortcut", 4096, md5_val)
        assert ok_shortcut is False
        assert "not a downloadable binary file" in err_shortcut

        ok_owned, err_owned = verifier.verify_file("gd_owned", 4096, md5_val)
        assert ok_owned is True
        assert err_owned is None


def test_job_manager_blocks_scan_when_target_is_in_upload_queue_and_vice_versa(isolated_env, monkeypatch):
    backup_dir = isolated_env["backup_dir"]
    folder_a = backup_dir / "FolderA"
    folder_b = backup_dir / "FolderB"
    folder_c = backup_dir / "FolderC"
    for f in (folder_a, folder_b, folder_c):
        write_media_file(f / "IMG.JPG", b"queue-scan-guard-" + b"x" * 1024)

    database.set_local_backup_paths([str(backup_dir)])
    database.set_staging_paths([str(folder_a), str(folder_b), str(folder_c)])
    monkeypatch.setattr(main, "get_auth_status", lambda: {"authenticated": True})

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    assert main.job_manager.try_acquire("upload_drive", "Uploading A", target_path=str(folder_a)) is True
    try:
        r_q = client.post("/api/actions/upload-queue", json={"card_path": str(folder_b)}, headers=headers)
        assert r_q.status_code == 200
        assert r_q.json()["queued"] is True

        # Scan for queued folder_b MUST be rejected with 409
        r_scan_b = client.post("/api/scan", json={"card_path": str(folder_b)}, headers=headers)
        assert r_scan_b.status_code == 409

        # Disjoint folder_c can still acquire scan
        assert main.job_manager.try_acquire("scan", "Scanning C", target_path=str(folder_c)) is True
        # Enqueuing folder_c while folder_c is being scanned MUST be rejected with 409
        r_q_c = client.post("/api/actions/upload-queue", json={"card_path": str(folder_c)}, headers=headers)
        assert r_q_c.status_code == 409
        main.job_manager.release("scan")
    finally:
        main.job_manager.release()


def test_chunked_resumable_308_without_range_fails_bounded_and_rolls_back(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    database.set_gdrive_save_folder_id("folder123")

    monkeypatch.setattr(gdrive, "MULTIPART_MAX_BYTES", 32 * 1024)
    monkeypatch.setattr(gdrive, "CHUNKED_RESUMABLE_THRESHOLD", 64 * 1024)
    monkeypatch.setattr(gdrive, "RESUMABLE_CHUNK_SIZE", 128 * 1024)
    monkeypatch.setattr(gdrive.time, "sleep", lambda _s: None)

    total_size = 256 * 1024
    write_media_file(card_dir / "DCIM" / "100EOSR5" / "NO_RANGE_308.MP4", os.urandom(total_size))
    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    class _DummyCreds:
        expired = False
        refresh_token = None
        token = "tok"

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {"files": []}
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _DummyCreds())
    monkeypatch.setattr(gdrive, "build", lambda *a, **k: mock_service)

    put_calls = 0

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            return _FakeResponse(200, {}, headers={"Location": "https://upload.example/resumable/norange"})

        def put(self, url, headers=None, data=None, timeout=None, allow_redirects=None):
            nonlocal put_calls
            put_calls += 1
            if data is not None:
                _read_all_from_reader(data)
            # 308 missing Range header -> must not infinite loop
            return _FakeResponse(308, headers={})

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    events = []
    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir), progress_callback=events.append)
    assert res["uploaded_count"] == 0
    assert res["uploaded_bytes"] == 0
    assert len(res["errors"]) == 1
    assert put_calls < 20
    final_ev = [e for e in events if e.get("type") == "gdrive_upload_progress"][-1]
    assert final_ev["percent"] < 100.0


def test_chunked_resumable_308_missing_range_after_chunk1_recovers_with_exact_bytes(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    database.set_gdrive_save_folder_id("folder123")

    monkeypatch.setattr(gdrive, "MULTIPART_MAX_BYTES", 32 * 1024)
    monkeypatch.setattr(gdrive, "CHUNKED_RESUMABLE_THRESHOLD", 64 * 1024)
    monkeypatch.setattr(gdrive, "RESUMABLE_CHUNK_SIZE", 128 * 1024)
    monkeypatch.setattr(gdrive.time, "sleep", lambda _s: None)

    total_size = 256 * 1024
    payload = os.urandom(total_size)
    expected_md5 = write_media_file(card_dir / "DCIM" / "100EOSR5" / "RECOVER_308.MP4", payload)
    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    class _DummyCreds:
        expired = False
        refresh_token = None
        token = "tok"

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {"files": []}
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _DummyCreds())
    monkeypatch.setattr(gdrive, "build", lambda *a, **k: mock_service)

    server_buf = bytearray()
    injected_missing_range = False

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            return _FakeResponse(200, {}, headers={"Location": "https://upload.example/resumable/recover308"})

        def put(self, url, headers=None, data=None, timeout=None, allow_redirects=None):
            nonlocal injected_missing_range
            cr = headers["Content-Range"]
            if cr == f"bytes */{total_size}":
                return _FakeResponse(308, headers={"Range": f"bytes=0-{len(server_buf) - 1}"})

            chunk_bytes = _read_all_from_reader(data)
            start_b = int(cr.split("bytes ")[1].split("-")[0])
            assert start_b == len(server_buf)

            # On chunk 2's first attempt, return 308 with missing Range without committing chunk 2
            if start_b == 128 * 1024 and not injected_missing_range:
                injected_missing_range = True
                return _FakeResponse(308, headers={})

            server_buf.extend(chunk_bytes)
            if len(server_buf) < total_size:
                return _FakeResponse(308, headers={"Range": f"bytes=0-{len(server_buf) - 1}"})

            return _FakeResponse(
                200,
                {
                    "id": "drv_rec_308",
                    "name": "RECOVER_308.MP4",
                    "size": str(len(server_buf)),
                    "md5Checksum": hashlib.md5(server_buf).hexdigest(),
                },
            )

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert injected_missing_range is True
    assert res["uploaded_count"] == 1
    assert res["uploaded_bytes"] == total_size
    assert res["errors"] == []
    assert bytes(server_buf) == payload
    assert hashlib.md5(server_buf).hexdigest() == expected_md5


def test_chunked_resumable_308_missing_range_repeated_after_chunk1_terminates_and_rolls_back(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    database.set_gdrive_save_folder_id("folder123")

    monkeypatch.setattr(gdrive, "MULTIPART_MAX_BYTES", 32 * 1024)
    monkeypatch.setattr(gdrive, "CHUNKED_RESUMABLE_THRESHOLD", 64 * 1024)
    monkeypatch.setattr(gdrive, "RESUMABLE_CHUNK_SIZE", 128 * 1024)
    monkeypatch.setattr(gdrive.time, "sleep", lambda _s: None)

    total_size = 256 * 1024
    write_media_file(card_dir / "DCIM" / "100EOSR5" / "STUCK_308.MP4", os.urandom(total_size))
    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    class _DummyCreds:
        expired = False
        refresh_token = None
        token = "tok"

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {"files": []}
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _DummyCreds())
    monkeypatch.setattr(gdrive, "build", lambda *a, **k: mock_service)

    put_calls = 0

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            return _FakeResponse(200, {}, headers={"Location": "https://upload.example/resumable/stuck308"})

        def put(self, url, headers=None, data=None, timeout=None, allow_redirects=None):
            nonlocal put_calls
            put_calls += 1
            cr = headers["Content-Range"]
            if cr == f"bytes */{total_size}":
                return _FakeResponse(308, headers={"Range": f"bytes=0-{128 * 1024 - 1}"})
            chunk_bytes = _read_all_from_reader(data)
            start_b = int(cr.split("bytes ")[1].split("-")[0])
            if start_b == 0:
                return _FakeResponse(308, headers={"Range": f"bytes=0-{len(chunk_bytes) - 1}"})
            # Chunk 2 keeps returning 308 without Range even though probe says 128 KB committed
            return _FakeResponse(308, headers={})

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert res["uploaded_count"] == 0
    assert res["uploaded_bytes"] == 0
    assert len(res["errors"]) == 1
    assert put_calls < 25


def test_action_upload_to_gdrive_releases_lock_if_worker_setup_fails(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    monkeypatch.setattr(main, "get_auth_status", lambda: {"authenticated": True})
    monkeypatch.setattr(
        main,
        "_start_upload_queue_worker",
        lambda _item: (_ for _ in ()).throw(RuntimeError("worker start boom")),
    )

    client = TestClient(main.app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)
    headers = {"X-App-Token": isolated_env["token"]}
    r = client.post("/api/actions/upload-to-gdrive", json={}, headers=headers)
    assert r.status_code == 500
    assert main.job_manager.is_active("upload_drive") is False


def test_thumbnail_and_settings_reject_system_subpaths_and_unmounted_arbitrary_paths(isolated_env, monkeypatch):
    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    if os.name == "nt":
        sys_drive = os.environ.get("SystemDrive", "C:") + "\\"
        win_sys32 = os.path.join(sys_drive, "Windows", "System32")

        r_set_bk = client.post("/api/settings", json={"local_backup_paths": [win_sys32]}, headers=headers)
        assert r_set_bk.status_code == 400

        r_set_save = client.post("/api/settings", json={"local_save_path": win_sys32}, headers=headers)
        assert r_set_save.status_code == 400

        r_thumb_sys = client.get(
            "/api/thumbnail",
            params={"card_path": win_sys32, "rel_path": "drivers/etc/hosts", "token": isolated_env["token"]},
        )
        assert r_thumb_sys.status_code == 400

    unmounted_other = isolated_env["tmp_path"] / "arbitrary_dir"
    unmounted_other.mkdir(parents=True, exist_ok=True)
    write_media_file(unmounted_other / "SECRET.JPG", b"secret-photo-" * 100)
    monkeypatch.setattr(main, "get_drive_info", lambda _p: {"mountpoint": _p, "is_removable": False})

    r_thumb_other = client.get(
        "/api/thumbnail",
        params={"card_path": str(unmounted_other), "rel_path": "SECRET.JPG", "token": isolated_env["token"]},
    )
    assert r_thumb_other.status_code == 400


def test_run_py_process_identification_and_port_5173_cleanup(monkeypatch):
    root_dir = Path(__file__).resolve().parents[2]
    if str(root_dir) not in sys.path:
        sys.path.insert(0, str(root_dir))
    import run

    class _FakeProc:
        def __init__(self, cmdline, cwd):
            self._cmdline = cmdline
            self._cwd = cwd

        def cmdline(self):
            return self._cmdline

        def cwd(self):
            return self._cwd

    import psutil

    # Unrelated tool whose cwd happens to be ROOT_DIR must NOT match
    monkeypatch.setattr(
        psutil,
        "Process",
        lambda _pid: _FakeProc(["python", "-m", "http.server", "8000"], run.ROOT_DIR),
    )
    assert run._is_cfx_process(9999) is False

    # Vite dev server inside FRONTEND_DIR matches only when allow_vite=True
    monkeypatch.setattr(
        psutil,
        "Process",
        lambda _pid: _FakeProc(["node", "node_modules/vite/bin/vite.js"], run.FRONTEND_DIR),
    )
    assert run._is_cfx_process(9999, allow_vite=False) is False
    assert run._is_cfx_process(9999, allow_vite=True) is True


def test_upload_queue_worker_finally_does_not_release_next_job_or_swapped_manager(isolated_env, monkeypatch):
    import threading
    import time

    backup_dir = isolated_env["backup_dir"]
    folder_a = backup_dir / "RaceA"
    folder_b = backup_dir / "RaceB"
    write_media_file(folder_a / "A.JPG", b"race-a-" + b"1" * 2048)
    write_media_file(folder_b / "B.JPG", b"race-b-" + b"2" * 2048)

    database.set_local_backup_paths([str(backup_dir)])
    database.set_staging_paths([str(folder_a), str(folder_b)])
    scanner.scan_card_and_match(str(folder_a), [str(backup_dir)], matching_mode="filename_and_size", allow_backup_overlap=True)

    popped_released = threading.Event()
    allow_post_loop_finish = threading.Event()

    def _fake_upload(**_kwargs):
        return {"uploaded_count": 1, "total_files": 1, "uploaded_bytes": 2048, "total_bytes": 2048, "errors": [], "cancelled": False}

    def _slow_resolve():
        # Pop has already released upload_drive by the time post-loop _resolve_active_source runs
        popped_released.set()
        assert allow_post_loop_finish.wait(timeout=5.0)
        return str(folder_a), "staging"

    monkeypatch.setattr(main, "upload_files_to_gdrive", _fake_upload)
    monkeypatch.setattr(main, "_resolve_active_source", _slow_resolve)
    monkeypatch.setattr(main, "broadcast_sync", lambda _msg: None)

    old_jm = main.job_manager
    assert old_jm.try_acquire("upload_drive", "Uploading A", target_path=str(folder_a)) is True
    first_item = main._build_upload_queue_item(str(folder_a), True, "RaceA", None)
    main._start_upload_queue_worker(first_item)

    assert popped_released.wait(timeout=5.0)
    # Wait briefly for pop_next_upload_or_release to finish releasing on old_jm
    for _ in range(40):
        if not old_jm.is_active("upload_drive"):
            break
        time.sleep(0.01)

    # Simulate both: (a) a newly started upload_drive on old_jm AND (b) a swapped main.job_manager
    assert old_jm.try_acquire("upload_drive", "New Upload B", target_path=str(folder_b)) is True
    new_jm = main.JobManager()
    assert new_jm.try_acquire("upload_drive", "Swapped Job", target_path=str(folder_b)) is True
    monkeypatch.setattr(main, "job_manager", new_jm)

    allow_post_loop_finish.set()
    time.sleep(0.15)

    # Exiting worker's finally block must NOT have released either upload_drive job
    assert old_jm.is_active("upload_drive") is True
    assert new_jm.is_active("upload_drive") is True
    old_jm.release()
    new_jm.release()

