import hashlib
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import database
import gdrive
import scanner
import volume_detector
from conftest import write_media_file


def test_volume_detector_detects_delayed_readiness_and_media_swap(isolated_env, monkeypatch):
    events = []
    svc = volume_detector.VolumeDetectorService(event_callback=lambda ev, info: events.append((ev, dict(info))))

    part_e = SimpleNamespace(mountpoint="E:\\", fstype="exFAT", opts="rw,removable")
    monkeypatch.setattr(volume_detector, "is_removable_drive", lambda mp, opts="": mp.upper().startswith("E:"))
    monkeypatch.setattr(volume_detector, "is_system_drive", lambda mp: False)
    monkeypatch.setattr(volume_detector, "is_drive_local_backup", lambda mp: False)

    # Poll 1: E:\ appears in partition list, but camera isn't in File Transfer mode yet (unready -> None)
    monkeypatch.setattr(svc, "_snapshot_partitions", lambda: {"e:\\": part_e})
    monkeypatch.setattr(volume_detector, "get_drive_info", lambda *a, **k: None)
    svc._poll_once()
    assert events == []
    assert svc.known_drives["e:\\"]["ready"] is False

    # Poll 2: User enables File Transfer on Osmo Nano -> drive becomes ready with media
    info_internal = {
        "mountpoint": "E:\\",
        "device": "E:\\",
        "label": "OsmoNano",
        "volume_serial": 1111,
        "is_removable": True,
        "has_dcim": True,
        "is_backup_dest": False,
        "total_bytes": 115_000_000_000,
    }
    monkeypatch.setattr(volume_detector, "get_drive_info", lambda *a, **k: dict(info_internal))
    svc._poll_once()
    assert len(events) == 1
    assert events[0][0] == "volume_mounted"
    assert events[0][1]["label"] == "OsmoNano"

    # Poll 3: User switches USB storage to Vision Dock SD card on the same E:\ drive letter
    info_sd = {
        "mountpoint": "E:\\",
        "device": "E:\\",
        "label": "SD_CARD",
        "volume_serial": 2222,
        "is_removable": True,
        "has_dcim": True,
        "is_backup_dest": False,
        "total_bytes": 256_000_000_000,
    }
    monkeypatch.setattr(volume_detector, "get_drive_info", lambda *a, **k: dict(info_sd))
    svc._poll_once()
    assert [e[0] for e in events] == ["volume_mounted", "volume_unmounted", "volume_mounted"]
    assert events[1][1]["volume_serial"] == 1111
    assert events[2][1]["volume_serial"] == 2222
    assert events[2][1]["label"] == "SD_CARD"


def test_check_has_camera_structure_accepts_media_without_dcim_on_removable(isolated_env):
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])

    export_card = isolated_env["tmp_path"] / "osmo_sd_export"
    media_file = export_card / "EXPORT" / "DJI_0001.MP4"
    write_media_file(media_file, b"mp4-content-" + b"x" * 2048)

    assert volume_detector.check_has_camera_structure(str(export_card)) is True

    # Backup directory itself must still be rejected even if it contains media
    write_media_file(backup_dir / "EXPORT" / "DJI_0002.MP4", b"bkp-" + b"y" * 2048)
    assert volume_detector.check_has_camera_structure(str(backup_dir)) is False


def test_walk_safe_does_not_prune_non_symlink_dirs_on_duplicate_inode(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    vid = card_dir / "DCIM" / "DJI_001" / "DJI_0019_D.MP4"
    write_media_file(vid, b"osmo-video-" + b"a" * 2048)

    real_stat = os.stat

    class _FakeStat:
        def __init__(self, orig):
            self.st_dev = 3959239608
            self.st_ino = 4841760  # Same synthetic inode on every dir
            self.st_size = orig.st_size
            self.st_mtime = orig.st_mtime
            self.st_mode = orig.st_mode
            self.st_file_attributes = 0  # Non-reparse normal directory

    monkeypatch.setattr(scanner.os, "stat", lambda p, *a, **kw: _FakeStat(real_stat(p, *a, **kw)))

    found_files = []
    for _root, _dirs, files in scanner._walk_safe(str(card_dir)):
        found_files.extend(files)

    assert "DJI_0019_D.MP4" in found_files


def test_upload_speed_does_not_drop_to_zero_during_chunk_commit_pause(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    database.set_gdrive_save_folder_id("folder123")

    monkeypatch.setattr(gdrive, "MULTIPART_MAX_BYTES", 64 * 1024)
    monkeypatch.setattr(gdrive, "CHUNKED_RESUMABLE_THRESHOLD", 128 * 1024)
    monkeypatch.setattr(gdrive, "RESUMABLE_CHUNK_SIZE", 256 * 1024)

    total_size = 512 * 1024
    payload = os.urandom(total_size)
    vid_path = card_dir / "DCIM" / "100EOSR5" / "SPEED_TEST.MP4"
    write_media_file(vid_path, payload)

    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    class _DummyCreds:
        expired = False
        refresh_token = None
        token = "tok"

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {"files": []}
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _DummyCreds())
    monkeypatch.setattr(gdrive, "build", lambda *a, **k: mock_service)

    clock = [1000.0]
    monkeypatch.setattr(gdrive.time, "time", lambda: clock[0])

    class _FakeResp:
        def __init__(self, code, json_data=None, headers=None):
            self.status_code = code
            self._json = json_data
            self.headers = headers or {}
            self.text = json.dumps(json_data) if json_data is not None else ""

        def json(self):
            return self._json

    server_buf = bytearray()

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            return _FakeResp(200, {}, headers={"Location": "https://upload.example/sess"})

        def put(self, url, headers=None, data=None, timeout=None, allow_redirects=None):
            # Advance clock 1s while reading chunk 1, then simulate a 4.5s commit pause before chunk 2
            chunks = []
            while True:
                c = data.read(128 * 1024)
                if not c:
                    break
                clock[0] += 0.5
                chunks.append(c)
            server_buf.extend(b"".join(chunks))
            if len(server_buf) < total_size:
                # 4.5s pause exceeds the old 3s window; new 8s/12s window must keep speed > 0
                clock[0] += 4.5
                return _FakeResp(308, headers={"Range": f"bytes=0-{len(server_buf) - 1}"})
            return _FakeResp(
                200,
                {
                    "id": "drv_spd_1",
                    "name": "SPEED_TEST.MP4",
                    "size": str(len(server_buf)),
                    "md5Checksum": hashlib.md5(server_buf).hexdigest(),
                },
            )

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    events = []
    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir), progress_callback=events.append)
    assert res["uploaded_count"] == 1
    assert res["errors"] == []

    # Active transfer progress events after chunk 1 completes should maintain non-zero speed
    active_speeds = [
        e["speed_mb_s"]
        for e in events
        if e.get("type") == "gdrive_upload_progress" and e.get("uploaded_bytes", 0) >= 256 * 1024
    ]
    assert active_speeds
    assert all(s > 0.0 for s in active_speeds)


def test_upload_queue_drains_multiple_folders_sequentially_and_deduplicates(isolated_env, monkeypatch):
    import threading
    import time
    from fastapi.testclient import TestClient
    import main

    backup_dir = isolated_env["backup_dir"]
    folder_a = backup_dir / "ShootA"
    folder_b = backup_dir / "ShootB"
    write_media_file(folder_a / "A.JPG", b"shoot-a-" + b"1" * 2048)
    write_media_file(folder_b / "B.JPG", b"shoot-b-" + b"2" * 2048)

    database.set_local_backup_paths([str(backup_dir)])
    database.set_staging_paths([str(folder_a), str(folder_b)])
    database.set_staging_path(str(folder_a))
    database.set_active_source_mode("staging")
    scanner.scan_card_and_match(str(folder_a), [str(backup_dir)], matching_mode="filename_and_size", allow_backup_overlap=True)
    # Leave folder_b unscanned to verify worker auto-scans queued folders on drain

    monkeypatch.setattr(main, "get_auth_status", lambda: {"authenticated": True, "user_email": "u@example.com"})
    monkeypatch.setattr(main, "re_evaluate_card_files", lambda *a, **k: [])

    started_a = threading.Event()
    release_a = threading.Event()
    done_all = threading.Event()
    uploaded_paths = []

    def _fake_upload(files_to_upload=None, card_path=None, progress_callback=None, cancel_event=None, graceful_stop_event=None):
        uploaded_paths.append(os.path.normpath(card_path))
        if os.path.normpath(card_path) == os.path.normpath(str(folder_a)):
            started_a.set()
            assert release_a.wait(timeout=5.0)
        else:
            done_all.set()
        return {"uploaded_count": 1, "total_files": 1, "uploaded_bytes": 2048, "total_bytes": 2048, "errors": [], "cancelled": False}

    monkeypatch.setattr(main, "upload_files_to_gdrive", _fake_upload)

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    r1 = client.post("/api/actions/upload-queue", json={"card_path": str(folder_a)}, headers=headers)
    assert r1.status_code == 200
    assert r1.json()["started"] is True
    assert started_a.wait(timeout=5.0)

    r2 = client.post("/api/actions/upload-queue", json={"card_path": str(folder_b)}, headers=headers)
    assert r2.status_code == 200
    assert r2.json()["started"] is False
    assert r2.json()["queued"] is True
    assert r2.json()["already_queued"] is False
    assert len(r2.json()["queue"]) == 1

    # Duplicate enqueue of folder_b must deduplicate
    r3 = client.post("/api/actions/upload-queue", json={"card_path": str(folder_b)}, headers=headers)
    assert r3.status_code == 200
    assert r3.json()["queued"] is False
    assert r3.json()["already_queued"] is True

    q_get = client.get("/api/actions/upload-queue", headers=headers)
    assert q_get.status_code == 200
    assert q_get.json()["is_uploading"] is True
    assert len(q_get.json()["queue"]) == 1

    release_a.set()
    assert done_all.wait(timeout=5.0)
    for _ in range(40):
        if not main.job_manager.is_active("upload_drive"):
            break
        time.sleep(0.05)

    assert uploaded_paths == [os.path.normpath(str(folder_a)), os.path.normpath(str(folder_b))]
    assert main.job_manager.get_upload_queue() == []
    assert len(database.get_card_files_list(str(folder_b))) == 1


def test_upload_queue_remove_and_clear_endpoints(isolated_env, monkeypatch):
    from fastapi.testclient import TestClient
    import main

    backup_dir = isolated_env["backup_dir"]
    folder_a = backup_dir / "Q_A"
    folder_b = backup_dir / "Q_B"
    folder_c = backup_dir / "Q_C"
    for f in (folder_a, folder_b, folder_c):
        write_media_file(f / "IMG.JPG", b"q-" + b"x" * 2048)

    database.set_local_backup_paths([str(backup_dir)])
    database.set_staging_paths([str(folder_a), str(folder_b), str(folder_c)])
    monkeypatch.setattr(main, "get_auth_status", lambda: {"authenticated": True, "user_email": "u@example.com"})

    assert main.job_manager.try_acquire("upload_drive", "Active A", target_path=str(folder_a)) is True
    try:
        client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        headers = {"X-App-Token": isolated_env["token"]}

        rb = client.post("/api/actions/upload-queue", json={"card_path": str(folder_b)}, headers=headers).json()
        rc = client.post("/api/actions/upload-queue", json={"card_path": str(folder_c)}, headers=headers).json()
        assert len(rc["queue"]) == 2
        id_b = rb["queue"][0]["id"]

        r_del = client.delete(f"/api/actions/upload-queue/{id_b}", headers=headers)
        assert r_del.status_code == 200
        assert r_del.json()["removed"] is True
        assert len(r_del.json()["queue"]) == 1
        assert os.path.normpath(r_del.json()["queue"][0]["card_path"]) == os.path.normpath(str(folder_c))

        r_clr = client.post("/api/actions/upload-queue/clear", headers=headers)
        assert r_clr.status_code == 200
        assert r_clr.json()["cleared"] == 1
        assert r_clr.json()["queue"] == []
    finally:
        main.job_manager.release("upload_drive")


def test_upload_queue_stops_draining_on_cancel(isolated_env, monkeypatch):
    import threading
    import time
    from fastapi.testclient import TestClient
    import main

    backup_dir = isolated_env["backup_dir"]
    folder_a = backup_dir / "CancelA"
    folder_b = backup_dir / "CancelB"
    write_media_file(folder_a / "A.JPG", b"ca-" + b"1" * 2048)
    write_media_file(folder_b / "B.JPG", b"cb-" + b"2" * 2048)

    database.set_local_backup_paths([str(backup_dir)])
    database.set_staging_paths([str(folder_a), str(folder_b)])
    scanner.scan_card_and_match(str(folder_a), [str(backup_dir)], matching_mode="filename_and_size", allow_backup_overlap=True)
    monkeypatch.setattr(main, "get_auth_status", lambda: {"authenticated": True, "user_email": "u@example.com"})
    monkeypatch.setattr(main, "re_evaluate_card_files", lambda *a, **k: [])

    started_a = threading.Event()
    release_a = threading.Event()
    uploaded_paths = []

    def _fake_upload(files_to_upload=None, card_path=None, progress_callback=None, cancel_event=None, graceful_stop_event=None):
        uploaded_paths.append(os.path.normpath(card_path))
        started_a.set()
        release_a.wait(timeout=5.0)
        return {"uploaded_count": 0, "total_files": 1, "uploaded_bytes": 0, "total_bytes": 2048, "errors": [], "cancelled": True}

    monkeypatch.setattr(main, "upload_files_to_gdrive", _fake_upload)

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    client.post("/api/actions/upload-queue", json={"card_path": str(folder_a)}, headers=headers)
    assert started_a.wait(timeout=5.0)
    client.post("/api/actions/upload-queue", json={"card_path": str(folder_b)}, headers=headers)
    assert len(main.job_manager.get_upload_queue()) == 1

    r_cancel = client.post("/api/jobs/cancel", json={"job_type": "upload_drive", "mode": "force"}, headers=headers)
    assert r_cancel.status_code == 200
    assert main.job_manager.get_upload_queue() == []

    release_a.set()
    for _ in range(40):
        if not main.job_manager.is_active("upload_drive"):
            break
        time.sleep(0.05)

    assert uploaded_paths == [os.path.normpath(str(folder_a))]


def test_graceful_stop_recalculates_eta_and_remaining_to_inflight_files_only(isolated_env, monkeypatch):
    import threading

    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    database.set_setting("gdrive_upload_workers", 1)
    database.set_gdrive_save_folder_id("folder123")

    monkeypatch.setattr(gdrive, "MULTIPART_MAX_BYTES", 64 * 1024)
    monkeypatch.setattr(gdrive, "CHUNKED_RESUMABLE_THRESHOLD", 128 * 1024)
    monkeypatch.setattr(gdrive, "RESUMABLE_CHUNK_SIZE", 512 * 1024)

    inflight_size = 1024 * 1024   # 1 MB (largest -> starts first)
    queued_size = 512 * 1024      # 512 KB (queued second -> skipped on graceful stop)
    inflight_payload = os.urandom(inflight_size)
    queued_payload = os.urandom(queued_size)
    write_media_file(card_dir / "DCIM" / "100EOSR5" / "INFLIGHT_FIRST.MP4", inflight_payload)
    write_media_file(card_dir / "DCIM" / "100EOSR5" / "QUEUED_SECOND.MP4", queued_payload)

    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    class _DummyCreds:
        expired = False
        refresh_token = None
        token = "tok"

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {"files": []}
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _DummyCreds())
    monkeypatch.setattr(gdrive, "build", lambda *a, **k: mock_service)

    clock = [2000.0]
    monkeypatch.setattr(gdrive.time, "time", lambda: clock[0])

    graceful_ev = threading.Event()
    server_buf = bytearray()

    class _FakeResp:
        def __init__(self, code, json_data=None, headers=None):
            self.status_code = code
            self._json = json_data
            self.headers = headers or {}
            self.text = json.dumps(json_data) if json_data is not None else ""

        def json(self):
            return self._json

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            return _FakeResp(200, {}, headers={"Location": "https://upload.example/grace-sess"})

        def put(self, url, headers=None, data=None, timeout=None, allow_redirects=None):
            chunks = []
            while True:
                c = data.read(128 * 1024)
                if not c:
                    break
                clock[0] += 0.5
                chunks.append(c)
            server_buf.extend(b"".join(chunks))
            if len(server_buf) < inflight_size:
                # Chunk 1 done -> user requests graceful stop while INFLIGHT_FIRST.MP4 still has 512 KB left
                graceful_ev.set()
                return _FakeResp(308, headers={"Range": f"bytes=0-{len(server_buf) - 1}"})
            return _FakeResp(
                200,
                {
                    "id": "drv_inflight",
                    "name": "INFLIGHT_FIRST.MP4",
                    "size": str(len(server_buf)),
                    "md5Checksum": hashlib.md5(server_buf).hexdigest(),
                },
            )

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    events = []
    res = gdrive.upload_files_to_gdrive(
        card_path=str(card_dir),
        progress_callback=events.append,
        graceful_stop_event=graceful_ev,
    )

    assert res["cancelled"] is True
    assert res["uploaded_count"] == 1
    assert res["uploaded_bytes"] == inflight_size
    assert res["errors"] == []

    # Active progress events after chunk 1 (during graceful stop) must scope totals strictly to INFLIGHT_FIRST.MP4
    post_stop_active = [
        e for e in events
        if e.get("type") == "gdrive_upload_progress"
        and 512 * 1024 < e.get("uploaded_bytes", 0) < inflight_size
    ]
    assert post_stop_active
    for ev in post_stop_active:
        assert ev["total_bytes"] == inflight_size
        assert ev["total_files"] == 1
        assert ev["file_index"] == 0
        assert ev["file_list"] == ["INFLIGHT_FIRST.MP4"]
        assert ev["eta_seconds"] <= 2


def test_external_storage_descriptor_and_is_removable_drive(isolated_env, monkeypatch):
    import ctypes
    import sys

    # Pure descriptor classification checks
    assert volume_detector._is_external_storage_descriptor({
        "bus_type": 7,
        "removable_media": False,
        "media_removable": False,
        "media_hotplug": False,
        "device_hotplug": True,
    }) is True
    assert volume_detector._is_external_storage_descriptor({
        "bus_type": 17,
        "removable_media": False,
        "media_removable": False,
        "media_hotplug": False,
        "device_hotplug": True,
    }) is True
    assert volume_detector._is_external_storage_descriptor({
        "bus_type": 17,
        "removable_media": False,
        "media_removable": False,
        "media_hotplug": False,
        "device_hotplug": False,
    }) is False
    assert volume_detector._is_external_storage_descriptor({
        "bus_type": 11,
        "removable_media": False,
        "media_removable": False,
        "media_hotplug": False,
        "device_hotplug": True,
    }) is False
    assert volume_detector._is_external_storage_descriptor(None) is False

    # End-to-end is_removable_drive checks with mocked Win32 APIs
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes.windll.kernel32, "GetDriveTypeW", lambda root: volume_detector.DRIVE_FIXED)
    monkeypatch.setattr(volume_detector, "is_system_drive", lambda mp: mp.upper().startswith("C:"))

    descriptors = {
        "C:\\": {"bus_type": 7, "removable_media": False, "device_hotplug": True},
        "E:\\": {"bus_type": 7, "removable_media": False, "device_hotplug": True},
        "G:\\": {"bus_type": 17, "removable_media": False, "device_hotplug": True},
        "D:\\": {"bus_type": 17, "removable_media": False, "device_hotplug": False},
        "H:\\": {"bus_type": 11, "removable_media": False, "device_hotplug": True},
    }
    monkeypatch.setattr(
        volume_detector,
        "_query_windows_storage_device",
        lambda mp: descriptors.get(volume_detector._drive_root(mp)),
    )

    assert volume_detector.is_removable_drive("C:\\") is False
    assert volume_detector.is_removable_drive("E:\\") is True
    assert volume_detector.is_removable_drive("G:\\") is True
    assert volume_detector.is_removable_drive("D:\\") is False
    assert volume_detector.is_removable_drive("H:\\") is False


def test_format_hardware_label():
    assert volume_detector._format_hardware_label("PGYTECH", "USB3.1 Gen2") == "PGYTECH USB3.1 Gen2"
    assert volume_detector._format_hardware_label("SanDisk", "SanDisk Extreme Pro") == "SanDisk Extreme Pro"
    assert volume_detector._format_hardware_label("Generic", "STORAGE DEVICE") == ""
    assert volume_detector._format_hardware_label("", "Mass Storage Device") == ""


def test_volume_detector_tracks_two_simultaneous_external_drives(isolated_env, monkeypatch):
    events = []
    svc = volume_detector.VolumeDetectorService(
        event_callback=lambda ev, info: events.append((ev, dict(info)))
    )

    part_e = SimpleNamespace(mountpoint="E:\\", fstype="exFAT", opts="rw,fixed")
    part_f = SimpleNamespace(mountpoint="F:\\", fstype="exFAT", opts="rw,removable")

    monkeypatch.setattr(
        volume_detector,
        "is_removable_drive",
        lambda mp, opts="": mp.upper().startswith(("E:", "F:")),
    )
    monkeypatch.setattr(volume_detector, "is_system_drive", lambda mp: False)
    monkeypatch.setattr(volume_detector, "is_drive_local_backup", lambda mp: False)

    drive_infos = {
        "E:\\": {
            "mountpoint": "E:\\",
            "device": "E:\\",
            "label": "PGYTECH USB3.1 Gen2",
            "volume_serial": 1001,
            "is_removable": True,
            "has_dcim": True,
            "is_backup_dest": False,
            "total_bytes": 512_000_000_000,
        },
        "F:\\": {
            "mountpoint": "F:\\",
            "device": "F:\\",
            "label": "OsmoNano",
            "volume_serial": 2002,
            "is_removable": True,
            "has_dcim": True,
            "is_backup_dest": False,
            "total_bytes": 256_000_000_000,
        },
    }
    monkeypatch.setattr(
        volume_detector,
        "get_drive_info",
        lambda mp, *a, **k: dict(drive_infos[mp]) if mp in drive_infos else None,
    )

    # Poll 1: Both E:\ (fixed-USB reader) and F:\ (removable-USB) mount
    monkeypatch.setattr(svc, "_snapshot_partitions", lambda: {"e:\\": part_e, "f:\\": part_f})
    svc._poll_once()

    mounted = sorted((e[1]["mountpoint"], e[1]["label"]) for e in events if e[0] == "volume_mounted")
    assert mounted == [("E:\\", "PGYTECH USB3.1 Gen2"), ("F:\\", "OsmoNano")]
    assert "e:\\" in svc.known_drives
    assert "f:\\" in svc.known_drives

    # Poll 2: Unmount F:\ while E:\ stays mounted
    events.clear()
    monkeypatch.setattr(svc, "_snapshot_partitions", lambda: {"e:\\": part_e})
    svc._poll_once()

    assert len(events) == 1
    assert events[0][0] == "volume_unmounted"
    assert events[0][1]["mountpoint"] == "F:\\"
    assert "f:\\" not in svc.known_drives
    assert "e:\\" in svc.known_drives


def test_switching_cfx_path_preserves_mounted_card_cache_and_clears_unmounted(isolated_env):
    from fastapi.testclient import TestClient
    import main

    backup_dir = isolated_env["backup_dir"]
    card_a = isolated_env["tmp_path"] / "card_a"
    card_b = isolated_env["tmp_path"] / "card_b"
    write_media_file(card_a / "DCIM" / "100EOSR5" / "A001.JPG", b"card-a-" + b"1" * 2048)
    write_media_file(card_b / "DCIM" / "100EOSR5" / "B001.JPG", b"card-b-" + b"2" * 2048)

    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_a))
    scanner.scan_card_and_match(str(card_a), [str(backup_dir)], matching_mode="filename_and_size")
    scanner.scan_card_and_match(str(card_b), [str(backup_dir)], matching_mode="filename_and_size")

    assert len(database.get_card_files_list(card_path=str(card_a))) == 1
    assert len(database.get_card_files_list(card_path=str(card_b))) == 1

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    # Switching between two still-mounted cards preserves card_a's cached scan results
    r1 = client.post("/api/settings", json={"cfx_path": str(card_b)}, headers=headers)
    assert r1.status_code == 200
    assert len(database.get_card_files_list(card_path=str(card_a))) == 1
    assert len(database.get_card_files_list(card_path=str(card_b))) == 1

    # Remove card_b from disk (unmounted) and switch back to card_a -> unmounted card_b cache is cleared
    os.remove(card_b / "DCIM" / "100EOSR5" / "B001.JPG")
    os.rmdir(card_b / "DCIM" / "100EOSR5")
    os.rmdir(card_b / "DCIM")
    os.rmdir(card_b)

    r2 = client.post("/api/settings", json={"cfx_path": str(card_a)}, headers=headers)
    assert r2.status_code == 200
    assert len(database.get_card_files_list(card_path=str(card_a))) == 1
    assert len(database.get_card_files_list(card_path=str(card_b))) == 0


def test_volume_detector_retries_transient_non_removable_on_new_mount(isolated_env, monkeypatch):
    events = []
    svc = volume_detector.VolumeDetectorService(
        event_callback=lambda ev, info: events.append((ev, dict(info)))
    )

    part_e = SimpleNamespace(mountpoint="E:\\", fstype="exFAT", opts="rw,fixed")
    monkeypatch.setattr(svc, "_snapshot_partitions", lambda: {"e:\\": part_e})
    monkeypatch.setattr(volume_detector, "is_system_drive", lambda mp: False)
    monkeypatch.setattr(volume_detector, "is_drive_local_backup", lambda mp: False)

    # Poll 1: USB descriptor query transiently fails during PnP init -> returns False
    probe_results = iter([False, True])
    monkeypatch.setattr(volume_detector, "is_removable_drive", lambda mp, opts="": next(probe_results))
    monkeypatch.setattr(
        volume_detector,
        "get_drive_info",
        lambda mp, *a, **k: {
            "mountpoint": "E:\\",
            "device": "E:\\",
            "label": "PGYTECH USB3.1 Gen2",
            "volume_serial": 3003,
            "is_removable": True,
            "has_dcim": True,
            "is_backup_dest": False,
            "total_bytes": 512_000_000_000,
        },
    )

    svc._poll_once()
    assert events == []
    assert svc.known_drives["e:\\"]["is_removable"] is False
    assert svc.known_drives["e:\\"]["probe_retries"] == 0

    # Poll 2: Descriptor now succeeds -> emits volume_mounted
    svc._poll_once()
    assert len(events) == 1
    assert events[0][0] == "volume_mounted"
    assert events[0][1]["mountpoint"] == "E:\\"
    assert svc.known_drives["e:\\"]["is_removable"] is True


def test_on_volume_event_clears_stale_path_and_adopts_new_card(isolated_env, monkeypatch):
    import main

    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("auto_scan_on_mount", "false")

    broadcasts = []

    def _capture_broadcast(msg):
        broadcasts.append((dict(msg), database.get_setting("cfx_path", "")))

    monkeypatch.setattr(main, "broadcast_sync", _capture_broadcast)
    monkeypatch.setattr(main, "list_all_drives", lambda: [])
    monkeypatch.setattr(main, "is_system_drive", lambda mp: False)
    monkeypatch.setattr(main, "is_drive_local_backup", lambda mp, *a, **k: False)

    # 1. Unmounting active F:\ with no fallback clears cfx_path to ""
    stale_f = str(isolated_env["tmp_path"] / "unmounted_f")
    database.set_setting("cfx_path", stale_f)
    main.on_volume_event("volume_unmounted", {"mountpoint": stale_f, "is_removable": True, "has_dcim": True})

    assert database.get_setting("cfx_path", "") == ""
    assert [m["type"] for m, _ in broadcasts] == ["volume_unmounted", "active_card_updated", "scan_completed"]
    assert broadcasts[1][0]["path"] == ""

    # 2. Mounting an empty/non-DCIM removable drive E:\ while cfx_path points to unmounted F:\ adopts E:\
    #    and persists cfx_path BEFORE broadcasting volume_mounted
    broadcasts.clear()
    empty_card_e = isolated_env["tmp_path"] / "empty_card_e"
    empty_card_e.mkdir()
    database.set_setting("cfx_path", stale_f)

    main.on_volume_event(
        "volume_mounted",
        {"mountpoint": str(empty_card_e), "is_removable": True, "has_dcim": False},
    )
    assert database.normalize_abs_key(database.get_setting("cfx_path", "")) == database.normalize_abs_key(str(empty_card_e))
    assert broadcasts[0][0]["type"] == "volume_mounted"
    assert database.normalize_abs_key(broadcasts[0][1]) == database.normalize_abs_key(str(empty_card_e))
    assert broadcasts[1][0]["type"] == "active_card_updated"

    # 3. If cfx_path is an idle non-camera removable drive F:\, mounting a DCIM card E:\ switches to E:\
    broadcasts.clear()
    idle_f = isolated_env["tmp_path"] / "idle_f"
    idle_f.mkdir()
    cam_card_e = isolated_env["tmp_path"] / "cam_card_e"
    write_media_file(cam_card_e / "DCIM" / "100EOSR5" / "C001.JPG", b"cam-" + b"9" * 2048)
    database.set_setting("cfx_path", str(idle_f))

    main.on_volume_event(
        "volume_mounted",
        {"mountpoint": str(cam_card_e), "is_removable": True, "has_dcim": True},
    )
    assert database.normalize_abs_key(database.get_setting("cfx_path", "")) == database.normalize_abs_key(str(cam_card_e))
    assert [m["type"] for m, _ in broadcasts] == ["volume_mounted", "active_card_updated"]


def test_resolve_effective_card_path_ignores_unmounted_f_and_prefers_dcim(isolated_env, monkeypatch):
    import main

    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(isolated_env["tmp_path"] / "missing_f"))

    empty_e = isolated_env["tmp_path"] / "empty_e"
    cam_g = isolated_env["tmp_path"] / "cam_g"
    empty_e.mkdir()
    cam_g.mkdir()

    monkeypatch.setattr(main, "is_system_drive", lambda mp: False)
    monkeypatch.setattr(main, "is_drive_local_backup", lambda mp, *a, **k: False)

    # Prefers mounted removable drive with has_dcim=True over empty removable drive
    monkeypatch.setattr(
        main,
        "list_all_drives",
        lambda: [
            {"mountpoint": str(empty_e), "is_removable": True, "has_dcim": False},
            {"mountpoint": str(cam_g), "is_removable": True, "has_dcim": True},
        ],
    )
    assert database.normalize_abs_key(main._resolve_effective_card_path()) == database.normalize_abs_key(str(cam_g))

    # Falls back to mounted removable drive with has_dcim=False when no DCIM drive exists
    monkeypatch.setattr(
        main,
        "list_all_drives",
        lambda: [
            {"mountpoint": str(empty_e), "is_removable": True, "has_dcim": False},
        ],
    )
    assert database.normalize_abs_key(main._resolve_effective_card_path()) == database.normalize_abs_key(str(empty_e))


def test_upload_caps_inflight_progress_below_100_while_finalizing_and_uses_tight_timeout(isolated_env, monkeypatch):
    import time

    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    database.set_gdrive_save_folder_id("folder123")

    monkeypatch.setattr(gdrive, "MULTIPART_MAX_BYTES", 64 * 1024)
    monkeypatch.setattr(gdrive, "CHUNKED_RESUMABLE_THRESHOLD", 128 * 1024)
    monkeypatch.setattr(gdrive, "RESUMABLE_CHUNK_SIZE", 512 * 1024)

    total_size = 512 * 1024
    payload = os.urandom(total_size)
    write_media_file(card_dir / "DCIM" / "100EOSR5" / "FINALIZE_TEST.MP4", payload)
    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    class _DummyCreds:
        expired = False
        refresh_token = None
        token = "tok"

    mock_service = MagicMock()
    mock_service.files.return_value.list.return_value.execute.return_value = {"files": []}
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _DummyCreds())
    monkeypatch.setattr(gdrive, "build", lambda *a, **k: mock_service)

    put_timeouts = []
    server_buf = bytearray()

    class _FakeResp:
        def __init__(self, code, json_data=None, headers=None):
            self.status_code = code
            self._json = json_data
            self.headers = headers or {}
            self.text = json.dumps(json_data) if json_data is not None else ""

        def json(self):
            return self._json

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            return _FakeResp(200, {}, headers={"Location": "https://upload.example/fin-sess"})

        def put(self, url, headers=None, data=None, timeout=None, allow_redirects=None):
            put_timeouts.append(timeout)
            while True:
                c = data.read(128 * 1024)
                if not c:
                    break
                server_buf.extend(c)
            # Simulate Drive server taking >0.4s to commit & compute MD5 after all bytes are sent
            time.sleep(0.55)
            return _FakeResp(
                200,
                {
                    "id": "drv_fin_1",
                    "name": "FINALIZE_TEST.MP4",
                    "size": str(len(server_buf)),
                    "md5Checksum": hashlib.md5(server_buf).hexdigest(),
                },
            )

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    events = []
    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir), progress_callback=events.append)
    assert res["uploaded_count"] == 1
    assert res["errors"] == []

    # Tightened read timeout (30, 180) instead of 1800/7200
    assert put_timeouts
    assert put_timeouts[-1] == (gdrive.UPLOAD_CONNECT_TIMEOUT_SECONDS, gdrive.UPLOAD_CHUNK_READ_TIMEOUT_SECONDS)
    assert put_timeouts[-1][1] <= 180

    finalizing_events = [
        e for e in events
        if e.get("type") == "gdrive_upload_progress"
        and e.get("uploaded_bytes") == total_size
        and "Finalizing" in (e.get("current_file") or "")
    ]
    assert finalizing_events
    for ev in finalizing_events:
        assert ev["percent"] <= 99.4
        assert ev["file_percents"]["FINALIZE_TEST.MP4"] <= 99.4

    progress_events = [e for e in events if e.get("type") == "gdrive_upload_progress"]
    assert progress_events[-1]["percent"] == 100.0


def test_scan_card_and_match_retries_transient_empty_walk_on_populated_card(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    write_media_file(card_dir / "DCIM" / "DJI_001" / "DJI_0001.MP4", b"dji-mp4-" + b"a" * 2048)

    monkeypatch.setattr(scanner, "CARD_SETTLE_RETRY_DELAYS", (0.01,))
    real_discover = scanner._discover_card_files
    attempts = [0]

    def _flaky_discover(cp):
        attempts[0] += 1
        if attempts[0] == 1:
            return [], ["WinError 21: The device is not ready"], {}
        return real_discover(cp)

    monkeypatch.setattr(scanner, "_discover_card_files", _flaky_discover)

    results = scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")
    assert attempts[0] == 2
    assert len(results) == 1
    assert results[0]["filename"] == "DJI_0001.MP4"


def test_check_has_camera_structure_deep_nested_and_expanded_extensions(isolated_env):
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])

    card_root = isolated_env["tmp_path"] / "deep_card"
    deep_dir = card_root / "FOOTAGE" / "DAY1" / "CAM_A"
    for idx in range(60):
        write_media_file(deep_dir / f"A_{idx:03d}.LRF", b"lrf-" + b"x" * 2048)
    write_media_file(deep_dir / "Z_0001.INSV", b"insv-" + b"v" * 2048)

    assert volume_detector.check_has_camera_structure(str(card_root)) is True

    for valid_name in ("P100.RW2", "P101.ORF", "CLIP.MTS", "VR.INSV", "VOICE.M4A"):
        assert scanner.is_camera_media_file(valid_name) is True
    for ignored_name in ("PROXY.LRF", "THUMB.THM", "SCREEN.SCR", "FILE0000.CHK"):
        assert scanner.is_camera_media_file(ignored_name) is False


def test_auto_scan_runs_concurrently_with_upload_on_other_folder_and_on_unmount_fallback(isolated_env, monkeypatch):
    import threading
    import main

    backup_dir = isolated_env["backup_dir"]
    staging_folder = backup_dir / "StagingUpload"
    card_e = isolated_env["tmp_path"] / "card_e_unmounted"
    card_h = isolated_env["tmp_path"] / "card_h_osmo"
    write_media_file(staging_folder / "STG.JPG", b"stg-" + b"1" * 2048)
    write_media_file(card_h / "DCIM" / "DJI_001" / "H001.MP4", b"osmo-" + b"2" * 2048)

    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("auto_scan_on_mount", "true")
    monkeypatch.setattr(main, "broadcast_sync", lambda _msg: None)
    monkeypatch.setattr(main, "is_system_drive", lambda _mp: False)
    monkeypatch.setattr(main, "is_drive_local_backup", lambda _mp, *a, **k: False)

    scanned_paths = []
    scan_ran = threading.Event()

    def _fake_scan_worker(cp, *a, **k):
        try:
            scanned_paths.append(cp)
            scan_ran.set()
        finally:
            main.job_manager.release("scan")

    monkeypatch.setattr(main, "_run_scan_worker", _fake_scan_worker)

    # 1. Active upload_drive on staging_folder must NOT block concurrent auto-scan of newly mounted card_h
    database.set_setting("cfx_path", "")
    assert main.job_manager.try_acquire("upload_drive", "Uploading staging", target_path=str(staging_folder)) is True
    try:
        main.on_volume_event(
            "volume_mounted",
            {"mountpoint": str(card_h), "is_removable": True, "has_dcim": True},
        )
        assert scan_ran.wait(timeout=3.0)
        assert database.normalize_abs_key(scanned_paths[-1]) == database.normalize_abs_key(str(card_h))
    finally:
        for _ in range(20):
            if not main.job_manager.is_active("scan"):
                break
            import time
            time.sleep(0.02)
        main.job_manager.release("upload_drive")

    # 2. Unmounting card_e falls back to unscanned card_h and triggers auto-scan for card_h
    scanned_paths.clear()
    scan_ran.clear()
    database.clear_card_files_cache(str(card_h))
    database.set_setting("cfx_path", str(card_e))
    monkeypatch.setattr(
        main,
        "list_all_drives",
        lambda: [{"mountpoint": str(card_h), "is_removable": True, "has_dcim": True}],
    )

    main.on_volume_event(
        "volume_unmounted",
        {"mountpoint": str(card_e), "is_removable": True, "has_dcim": True},
    )
    assert scan_ran.wait(timeout=3.0)
    assert database.normalize_abs_key(database.get_setting("cfx_path", "")) == database.normalize_abs_key(str(card_h))
    assert database.normalize_abs_key(scanned_paths[-1]) == database.normalize_abs_key(str(card_h))
    for _ in range(20):
        if not main.job_manager.is_active("scan"):
            break
        import time
        time.sleep(0.02)
