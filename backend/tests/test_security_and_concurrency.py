import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import database
import volume_detector
import scanner
import main


# ----------------- Path Containment & Drive Detection ----------------- #

def test_windows_drive_root_overlap_rejected():
    # D:\ vs D:\Photos must be detected as overlapping in both directions
    assert database.paths_overlap(r"D:\\", r"D:\Photos")
    assert database.paths_overlap(r"D:\Photos", r"D:\\")
    assert volume_detector.is_drive_local_backup(r"D:\\", local_paths=[r"D:\Photos"])
    assert volume_detector.is_drive_local_backup(r"D:\Photos\2026", local_paths=[r"D:\\"])

    with pytest.raises(ValueError):
        volume_detector.validate_card_path_against_backups(r"D:\\", local_paths=[r"D:\Photos"])

    with pytest.raises(ValueError):
        volume_detector.validate_card_path_against_backups(r"D:\Photos\2026", local_paths=[r"D:\Photos"])

    # Unrelated drive E:\ is allowed
    assert not database.paths_overlap(r"E:\\", r"D:\Photos")
    assert volume_detector.validate_card_path_against_backups(r"E:\\", local_paths=[r"D:\Photos"]).upper() == "E:\\"


def test_path_traversal_rejected_in_thumbnail_and_file_actions(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    # 1. /api/thumbnail rejects ../ traversal
    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    r_thumb = client.get(
        "/api/thumbnail",
        params={"rel_path": "../../secret.txt", "token": isolated_env["token"]},
    )
    assert r_thumb.status_code == 400

    # 2. copy_files_to_local rejects ../ traversal
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "../escape.JPG",
            "filename": "escape.JPG",
            "file_size": 2048,
            "extension": ".JPG",
            "mtime": 1700000000.0,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        }
    ], card_path=str(card_dir))

    res_copy = scanner.copy_files_to_local(str(card_dir), str(backup_dir))
    assert res_copy["copied_count"] == 0
    assert any("Blocked unsafe" in e for e in res_copy["errors"])

    # 3. delete_backed_up_files_from_card rejects ../ traversal
    res_del = scanner.delete_backed_up_files_from_card(str(card_dir), ["../escape.JPG"])
    assert res_del["deleted_count"] == 0
    assert any("Blocked unsafe" in e for e in res_del["errors"])


# ----------------- Concurrency & JobManager 409 Busy ----------------- #

def test_job_manager_returns_409_busy_when_locked(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    assert main.job_manager.try_acquire("scan", "Simulated active scan") is True
    try:
        client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        headers = {"X-App-Token": isolated_env["token"]}

        r_scan = client.post("/api/scan", json={}, headers=headers)
        assert r_scan.status_code == 409

        r_copy = client.post("/api/actions/copy-to-local", json={}, headers=headers)
        assert r_copy.status_code == 409

        r_del = client.post("/api/actions/delete-from-card", json={"files": ["DCIM/100EOSR5/A.JPG"]}, headers=headers)
        assert r_del.status_code == 409
    finally:
        main.job_manager.release()


# ----------------- API Auth, Host/Origin, Thumbnail & WebSocket ----------------- #

def test_api_auth_host_origin_and_websocket(isolated_env):
    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    valid_headers = {"X-App-Token": isolated_env["token"]}

    # 1. Missing or invalid X-App-Token -> 401
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/status", headers={"X-App-Token": "wrong-token"}).status_code == 401
    assert client.post("/api/settings", json={}, headers={"X-App-Token": "wrong-token"}).status_code == 401
    assert client.get("/api/thumbnail", params={"rel_path": "DCIM/A.JPG"}).status_code == 401

    # Valid token works
    assert client.get("/api/status", headers=valid_headers).status_code == 200

    # 2. Invalid Host header -> 403
    assert client.get("/api/status", headers={"Host": "evil.example.com", "X-App-Token": isolated_env["token"]}).status_code == 403

    # 3. Cross-origin Origin on mutating endpoint -> 403
    r_bad_origin = client.post(
        "/api/settings",
        json={},
        headers={"Origin": "https://evil.example.com", "X-App-Token": isolated_env["token"]},
    )
    assert r_bad_origin.status_code == 403

    # Same-origin Origin on mutating endpoint -> 200
    r_good_origin = client.post(
        "/api/settings",
        json={},
        headers={"Origin": "http://127.0.0.1:8000", "X-App-Token": isolated_env["token"]},
    )
    assert r_good_origin.status_code == 200

    # 4. WebSocket rejects missing/invalid token and bad Origin, accepts valid token
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws"):
            pass

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws?token=wrong-token"):
            pass

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/ws?token={isolated_env['token']}",
            headers={"Host": "127.0.0.1:8000", "Origin": "https://evil.example.com"},
        ):
            pass

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/ws?token={isolated_env['token']}",
            headers={"Host": "evil.example.com"},
        ):
            pass

    with client.websocket_connect(
        f"/ws?token={isolated_env['token']}",
        headers={"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000"},
    ) as ws:
        ws.send_text("ping")
        assert ws.receive_text() == "pong"


# ----------------- Regression Tests: Card Sync & System-Drive Purge ----------------- #

def test_scan_with_explicit_card_path_updates_active_card_for_files(isolated_env):
    import time
    from conftest import write_media_file

    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    # Explicitly leave cfx_path empty before scanning
    database.set_setting("cfx_path", "")

    write_media_file(card_dir / "DCIM" / "100EOSR5" / "IMG_0001.JPG", b"card-photo-1")

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    r_scan = client.post("/api/scan", json={"card_path": str(card_dir)}, headers=headers)
    assert r_scan.status_code == 200

    # Wait for background scan thread to finish
    deadline = time.time() + 10.0
    while time.time() < deadline:
        st = client.get("/api/status", headers=headers).json()
        if not st["busy"]:
            break
        time.sleep(0.05)

    assert database.normalize_abs_key(database.get_setting("cfx_path", "")) == database.normalize_abs_key(str(card_dir))

    r_files = client.get("/api/files", headers=headers)
    assert r_files.status_code == 200
    files = r_files.json()["files"]
    assert len(files) == 1
    assert files[0]["filename"] == "IMG_0001.JPG"


def test_purge_invalid_card_cache_preserves_valid_system_drive_subfolder(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])

    # Save a valid card cache entry inside a subfolder on the system drive (tmp_path is on C:\)
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/IMG_0002.JPG",
            "filename": "IMG_0002.JPG",
            "file_size": 2048,
            "extension": ".JPG",
            "mtime": 1700000000.0,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        }
    ], card_path=str(card_dir))

    # Also insert an invalid entry at the system drive root itself
    sys_drive_root = database.clean_path(database.os.environ.get("SystemDrive", "C:") + "\\")
    database.save_card_scan_results([
        {
            "card_path": sys_drive_root,
            "rel_path": "DCIM/BAD.JPG",
            "filename": "BAD.JPG",
            "file_size": 2048,
            "extension": ".JPG",
            "mtime": 1700000000.0,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        }
    ], card_path=sys_drive_root)

    database.purge_invalid_card_cache()

    # Valid subfolder on C: is preserved; C:\ root is purged
    remaining_valid = database.get_card_scan_results(card_path=str(card_dir))
    remaining_root = database.get_card_scan_results(card_path=sys_drive_root)
    assert len(remaining_valid) == 1
    assert remaining_valid[0]["filename"] == "IMG_0002.JPG"
    assert len(remaining_root) == 0


# ----------------- Concurrent Copy + Upload, Atomic Status & WAV Support ----------------- #

def test_job_manager_allows_concurrent_copy_and_upload_only(isolated_env, monkeypatch):
    import gdrive

    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    monkeypatch.setattr(gdrive, "get_auth_status", lambda: {"authenticated": True})
    monkeypatch.setattr(main, "get_auth_status", lambda: {"authenticated": True})

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    assert main.job_manager.try_acquire("copy", "Copying") is True
    try:
        # Duplicate copy is rejected with 409
        assert client.post("/api/actions/copy-to-local", json={}, headers=headers).status_code == 409
        # Scan and delete are rejected while copy is active
        assert client.post("/api/scan", json={}, headers=headers).status_code == 409
        assert client.post(
            "/api/actions/delete-from-card",
            json={"files": ["DCIM/100EOSR5/A.JPG"]},
            headers=headers,
        ).status_code == 409

        # Concurrent upload_drive IS allowed alongside copy
        assert main.job_manager.try_acquire("upload_drive", "Uploading") is True
        st = client.get("/api/status", headers=headers).json()
        assert st["busy"] is True
        assert {j["type"] for j in st["active_jobs"]} == {"copy", "upload_drive"}

        # Duplicate upload_drive is rejected with 409
        assert client.post("/api/actions/upload-to-gdrive", json={}, headers=headers).status_code == 409
    finally:
        main.job_manager.release()

    # Exclusive job blocks copy and upload_drive
    assert main.job_manager.try_acquire("scan", "Scanning") is True
    try:
        assert main.job_manager.try_acquire("copy", "Copy") is False
        assert main.job_manager.try_acquire("upload_drive", "Upload") is False
    finally:
        main.job_manager.release()


def test_atomic_overall_status_concurrent_local_and_cloud_updates(isolated_env):
    card_dir = isolated_env["card_dir"]
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/DJI_001/CLIP_01.MP4",
            "filename": "CLIP_01.MP4",
            "file_size": 4096,
            "extension": ".MP4",
            "mtime": 1700000000.0,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/DJI_001/CLIP_02.MP4",
            "filename": "CLIP_02.MP4",
            "file_size": 4096,
            "extension": ".MP4",
            "mtime": 1700000000.0,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
    ], card_path=str(card_dir))

    # Order 1: local first, then cloud
    database.update_card_file_status(
        rel_path="DCIM/DJI_001/CLIP_01.MP4",
        card_path=str(card_dir),
        local_status="MATCHED",
        local_path="/tmp/CLIP_01.MP4",
    )
    row1_mid = database.get_card_scan_results(card_path=str(card_dir))[0]
    assert row1_mid["overall_status"] == "LOCAL_ONLY"

    database.update_card_file_status(
        rel_path="DCIM/DJI_001/CLIP_01.MP4",
        card_path=str(card_dir),
        gdrive_status="MATCHED",
        gdrive_id="drv_1",
    )

    # Order 2: cloud first, then local
    database.update_card_file_status(
        rel_path="DCIM/DJI_001/CLIP_02.MP4",
        card_path=str(card_dir),
        gdrive_status="MATCHED",
        gdrive_id="drv_2",
    )
    row2_mid = database.get_card_scan_results(card_path=str(card_dir))[1]
    assert row2_mid["overall_status"] == "CLOUD_ONLY"

    database.update_card_file_status(
        rel_path="DCIM/DJI_001/CLIP_02.MP4",
        card_path=str(card_dir),
        local_status="MATCHED",
        local_path="/tmp/CLIP_02.MP4",
    )

    rows = {r["filename"]: r for r in database.get_card_scan_results(card_path=str(card_dir))}
    assert rows["CLIP_01.MP4"]["overall_status"] == "FULLY_BACKED_UP"
    assert rows["CLIP_02.MP4"]["overall_status"] == "FULLY_BACKED_UP"


def test_wav_media_supported_in_scan_copy_and_gdrive(isolated_env):
    import gdrive
    from conftest import write_media_file

    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    wav_file = card_dir / "DCIM" / "DJI_001" / "DJI_20261201230236_0001_D.WAV"
    wav_md5 = write_media_file(wav_file, b"RIFF-WAV-AUDIO-TEST-DATA")

    assert gdrive.is_media_filename("DJI_20261201230236_0001_D.WAV", 2048) is True
    assert gdrive.get_media_mimetype("DJI_20261201230236_0001_D.WAV") == "audio/wav"

    results = scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="md5")
    assert len(results) == 1
    assert results[0]["filename"] == "DJI_20261201230236_0001_D.WAV"
    assert results[0]["extension"] == ".WAV"
    assert results[0]["md5"] == wav_md5

    copy_res = scanner.copy_files_to_local(str(card_dir), str(backup_dir))
    assert copy_res["copied_count"] == 1
    assert copy_res["errors"] == []
    assert (backup_dir / "DCIM" / "DJI_001" / "DJI_20261201230236_0001_D.WAV").is_file()


def test_file_status_updated_event_and_return_row(isolated_env):
    from conftest import write_media_file

    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    img = card_dir / "DCIM" / "100EOSR5" / "LIVE_01.JPG"
    write_media_file(img, b"live-icon-update-test")
    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    events = []
    res = scanner.copy_files_to_local(
        str(card_dir),
        str(backup_dir),
        progress_callback=lambda ev: events.append(ev),
    )
    assert res["copied_count"] == 1

    status_events = [e for e in events if e.get("type") == "file_status_updated"]
    assert len(status_events) == 1
    assert status_events[0]["file"]["filename"] == "LIVE_01.JPG"
    assert status_events[0]["file"]["local_status"] == "MATCHED"
    assert status_events[0]["file"]["overall_status"] == "LOCAL_ONLY"


def test_quick_dump_staging_folder_validation_and_scan(isolated_env):
    from conftest import write_media_file

    backup_dir = isolated_env["backup_dir"]
    staging_dir = backup_dir / "QuickDump"
    staging_dir.mkdir(parents=True, exist_ok=True)
    database.set_local_backup_paths([str(backup_dir)])

    # Bare drive root must be rejected as a staging folder
    drive_root = database.clean_path(database.os.path.splitdrive(str(staging_dir))[0] + "\\")
    with pytest.raises(ValueError):
        volume_detector.validate_staging_path(drive_root)

    # Subfolder inside backup_dir is valid for Quick Dump staging
    validated = volume_detector.validate_staging_path(str(staging_dir))
    assert validated == database.clean_path(str(staging_dir))
    database.set_staging_path(validated)
    database.set_active_source_mode("staging")

    write_media_file(staging_dir / "CLIP_A.MP4", b"quick-dump-mp4")
    write_media_file(staging_dir / "CLIP_A.WAV", b"quick-dump-wav")
    # Independent backup copy outside staging_dir matches as local backup, while files inside staging_dir never match themselves
    independent_copy = backup_dir / "Archive" / "CLIP_A.WAV"
    write_media_file(independent_copy, b"quick-dump-wav")
    scanner.scan_all_local_backup_directories([str(backup_dir)], compute_hashes=False)

    results = scanner.scan_card_and_match(
        validated,
        [str(backup_dir)],
        matching_mode="filename_and_size",
        allow_backup_overlap=True,
    )
    assert len(results) == 2
    by_name = {r["filename"]: r for r in results}
    assert set(by_name.keys()) == {"CLIP_A.MP4", "CLIP_A.WAV"}
    assert by_name["CLIP_A.MP4"]["local_status"] == "MISSING"
    assert by_name["CLIP_A.MP4"]["local_path"] is None
    assert by_name["CLIP_A.MP4"]["overall_status"] == "NEW"
    assert by_name["CLIP_A.WAV"]["local_status"] == "MATCHED"
    assert database.clean_path(by_name["CLIP_A.WAV"]["local_path"]) == database.clean_path(str(independent_copy))
    assert by_name["CLIP_A.WAV"]["overall_status"] == "LOCAL_ONLY"

    # Purge must preserve configured staging_path even though it sits inside backup_dir
    database.purge_invalid_card_cache()
    cached = database.get_card_scan_results(card_path=validated)
    assert len(cached) == 2


def test_cancel_endpoint_and_cooperative_copy_cancel(isolated_env):
    import threading
    from conftest import write_media_file

    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    img = card_dir / "DCIM" / "100EOSR5" / "CANCEL_01.JPG"
    write_media_file(img, b"cancel-copy-test")
    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    assert main.job_manager.try_acquire("copy", "Test copy") is True
    try:
        ev = main.job_manager.get_cancel_event("copy")
        assert ev is not None and not ev.is_set()
        r = client.post("/api/jobs/cancel", json={"job_type": "copy"}, headers=headers)
        assert r.status_code == 200
        assert r.json()["cancelled"] is True
        assert ev.is_set()
    finally:
        main.job_manager.release("copy")

    cancel_ev = threading.Event()
    cancel_ev.set()
    res = scanner.copy_files_to_local(str(card_dir), str(backup_dir), cancel_event=cancel_ev)
    assert res["cancelled"] is True
    assert res["copied_count"] == 0
    assert res["errors"] == []
    assert list(backup_dir.rglob("*.part")) == []


def test_gdrive_upload_staging_same_path_does_not_double_hash(isolated_env, monkeypatch):
    import threading
    from unittest.mock import MagicMock
    import gdrive
    from conftest import write_media_file

    backup_dir = isolated_env["backup_dir"]
    staging_dir = backup_dir / "QuickDump"
    staging_dir.mkdir(parents=True, exist_ok=True)
    database.set_local_backup_paths([str(backup_dir)])
    database.set_staging_path(str(staging_dir))
    database.set_active_source_mode("staging")
    database.set_gdrive_save_folder_id("folder123")

    mp4 = staging_dir / "DUMP_01.MP4"
    write_media_file(mp4, b"staging-upload-no-double-hash")
    scanner.scan_card_and_match(
        str(staging_dir),
        [str(backup_dir)],
        matching_mode="filename_and_size",
        allow_backup_overlap=True,
    )

    class _DummyCreds:
        expired = False
        refresh_token = None
        token = "tok"

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {"files": []}
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _DummyCreds())
    monkeypatch.setattr(gdrive, "build", lambda *args, **kwargs: mock_service)

    hash_calls = 0

    def _forbid_upfront_hash(*args, **kwargs):
        nonlocal hash_calls
        hash_calls += 1
        return "0" * 32

    monkeypatch.setattr(gdrive, "_compute_file_md5", _forbid_upfront_hash)

    cancel_ev = threading.Event()
    cancel_ev.set()
    res = gdrive.upload_files_to_gdrive(card_path=str(staging_dir), cancel_event=cancel_ev)
    assert hash_calls == 0
    assert res["cancelled"] is True
    assert res["uploaded_count"] == 0


def test_graceful_vs_force_stop_and_copy_finishes_inflight_file(isolated_env):
    import threading
    from conftest import write_media_file

    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    f1 = card_dir / "DCIM" / "100EOSR5" / "GRACE_01.JPG"
    f2 = card_dir / "DCIM" / "100EOSR5" / "GRACE_02.JPG"
    write_media_file(f1, b"graceful-file-1-" + b"a" * 1024)
    write_media_file(f2, b"graceful-file-2-" + b"b" * 1024)
    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    # 1. JobManager graceful vs force cancel events
    assert main.job_manager.try_acquire("upload_drive", "Test upload") is True
    try:
        force_ev = main.job_manager.get_cancel_event("upload_drive")
        graceful_ev = main.job_manager.get_graceful_stop_event("upload_drive")
        assert force_ev is not None and not force_ev.is_set()
        assert graceful_ev is not None and not graceful_ev.is_set()

        assert main.job_manager.request_cancel("upload_drive", mode="graceful") is True
        assert graceful_ev.is_set()
        assert not force_ev.is_set()

        assert main.job_manager.request_cancel("upload_drive", mode="force") is True
        assert graceful_ev.is_set()
        assert force_ev.is_set()
    finally:
        main.job_manager.release("upload_drive")

    # 2. POST /api/jobs/cancel supports graceful and force modes
    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}
    assert main.job_manager.try_acquire("copy", "Test copy cancel modes") is True
    try:
        copy_force_ev = main.job_manager.get_cancel_event("copy")
        copy_graceful_ev = main.job_manager.get_graceful_stop_event("copy")

        r_grace = client.post(
            "/api/jobs/cancel",
            json={"job_type": "copy", "mode": "graceful"},
            headers=headers,
        )
        assert r_grace.status_code == 200
        assert r_grace.json()["cancelled"] is True
        assert copy_graceful_ev is not None and copy_graceful_ev.is_set()
        assert copy_force_ev is not None and not copy_force_ev.is_set()

        r_force = client.post(
            "/api/jobs/cancel",
            json={"job_type": "copy", "mode": "force"},
            headers=headers,
        )
        assert r_force.status_code == 200
        assert r_force.json()["cancelled"] is True
        assert copy_force_ev.is_set()
    finally:
        main.job_manager.release("copy")

    # 3. copy_files_to_local finishes in-flight file when graceful_stop_event is set mid-first-file
    graceful_copy_ev = threading.Event()
    force_copy_ev = threading.Event()

    def _trigger_graceful_on_first_progress(payload):
        if payload.get("current_file") and not graceful_copy_ev.is_set():
            graceful_copy_ev.set()

    res = scanner.copy_files_to_local(
        str(card_dir),
        str(backup_dir),
        progress_callback=_trigger_graceful_on_first_progress,
        cancel_event=force_copy_ev,
        graceful_stop_event=graceful_copy_ev,
    )
    assert res["cancelled"] is True
    assert res["copied_count"] == 1
    assert res["errors"] == []
    assert list(backup_dir.rglob("*.part")) == []


def test_multiple_staging_sources_and_concurrent_different_source_scan(isolated_env):
    from conftest import write_media_file

    backup_dir = isolated_env["backup_dir"]
    staging_a = backup_dir / "DumpA"
    staging_b = backup_dir / "DumpB"
    staging_a.mkdir(parents=True, exist_ok=True)
    staging_b.mkdir(parents=True, exist_ok=True)

    database.set_local_backup_paths([str(backup_dir)])
    database.set_staging_paths([str(staging_a), str(staging_b)])
    stored_paths = database.get_staging_paths()
    assert len(stored_paths) == 2
    assert {database.normalize_abs_path(p) for p in stored_paths} == {
        database.normalize_abs_path(str(staging_a)),
        database.normalize_abs_path(str(staging_b)),
    }

    write_media_file(staging_a / "CLIP_A.MP4", b"staging-a-data")
    write_media_file(staging_b / "CLIP_B.MP4", b"staging-b-data")
    scanner.scan_card_and_match(
        str(staging_a), [str(backup_dir)], matching_mode="filename_and_size", allow_backup_overlap=True
    )
    scanner.scan_card_and_match(
        str(staging_b), [str(backup_dir)], matching_mode="filename_and_size", allow_backup_overlap=True
    )

    database.purge_invalid_card_cache()
    assert len(database.get_card_files_list(str(staging_a))) == 1
    assert len(database.get_card_files_list(str(staging_b))) == 1

    # JobManager allows scan on a different target_path concurrently with upload_drive,
    # while rejecting same-target scan and legacy untargeted scan.
    assert main.job_manager.try_acquire("upload_drive", "Upload A", target_path=str(staging_a)) is True
    try:
        assert main.job_manager.try_acquire("scan", "Scan A", target_path=str(staging_a)) is False
        assert main.job_manager.try_acquire("scan", "Scan legacy") is False
        assert main.job_manager.try_acquire("scan", "Scan B", target_path=str(staging_b)) is True
        main.job_manager.release("scan")
    finally:
        main.job_manager.release("upload_drive")

