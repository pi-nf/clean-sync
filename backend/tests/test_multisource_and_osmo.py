from unittest.mock import patch

from fastapi.testclient import TestClient

import database
import main
import scanner
import volume_detector
from tests.conftest import write_media_file


def test_job_manager_allows_simultaneous_copies_across_two_sources(isolated_env):
    card_a = isolated_env["tmp_path"] / "card_a"
    card_b = isolated_env["tmp_path"] / "card_b"
    card_a.mkdir()
    card_b.mkdir()

    jm = main.job_manager
    assert jm.try_acquire("copy", "Copy A", target_path=str(card_a)) is True
    # Different source succeeds simultaneously
    assert jm.try_acquire("copy", "Copy B", target_path=str(card_b)) is True
    # Duplicate on same source is rejected
    assert jm.try_acquire("copy", "Copy A dup", target_path=str(card_a)) is False
    # Smart sync on card_a is blocked while copy on card_a is active
    assert jm.try_acquire("smart_sync", "Smart A", target_path=str(card_a)) is False
    # Concurrent upload_drive + scan on a third path are still allowed
    card_c = isolated_env["tmp_path"] / "card_c"
    card_c.mkdir()
    assert jm.try_acquire("upload_drive", "Upload", target_path=str(card_c)) is True
    # Global exclusive job is blocked while copies are active
    assert jm.try_acquire("local_scan", "Local index") is False

    jobs = jm.get_active_jobs()
    assert len(jobs) == 3

    jm.release(main.make_job_id("copy", str(card_a)))
    assert jm.is_active("copy") is True
    jm.release(main.make_job_id("copy", str(card_b)))
    jm.release("upload_drive")
    assert jm.is_active() is False


def test_api_allows_simultaneous_downloads_from_two_sources(isolated_env, monkeypatch):
    card_a = isolated_env["tmp_path"] / "card_a"
    card_b = isolated_env["tmp_path"] / "card_b"
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_local_save_path(str(backup_dir))
    database.set_setting("cfx_path", str(card_a))

    write_media_file(card_a / "DCIM" / "100A" / "CLIP_A.MP4", b"A" * 2048)
    write_media_file(card_b / "DCIM" / "100B" / "CLIP_B.MP4", b"B" * 2048)

    scanner.scan_card_and_match(str(card_a), [str(backup_dir)])
    scanner.scan_card_and_match(str(card_b), [str(backup_dir)])

    import threading
    barrier = threading.Event()

    def slow_copy(card_path, target_local_dir=None, **kwargs):
        barrier.wait(timeout=3.0)
        return {
            "copied_count": 1,
            "total_files": 1,
            "copied_bytes": 2048,
            "total_bytes": 2048,
            "disk_full": False,
            "skipped_no_space_count": 0,
            "errors": [],
            "cancelled": False,
        }

    monkeypatch.setattr(main, "copy_files_to_local", slow_copy)
    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    try:
        r1 = client.post("/api/actions/copy-to-local", json={"card_path": str(card_a)}, headers=headers)
        assert r1.status_code == 200
        # Second source with allow_any_source=True runs simultaneously!
        r2 = client.post(
            "/api/actions/copy-to-local",
            json={"card_path": str(card_b), "allow_any_source": True},
            headers=headers,
        )
        assert r2.status_code == 200
        # Same source a second time returns 409
        r_dup = client.post(
            "/api/actions/copy-to-local",
            json={"card_path": str(card_a), "allow_any_source": True},
            headers=headers,
        )
        assert r_dup.status_code == 409
    finally:
        barrier.set()


def test_osmo_lowres_preview_scan_and_clean_preserves_unbacked_media(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    # 1. Active unbacked-up MP4 + its LRF/THM/SCR (MUST be preserved)
    active_mp4 = card_dir / "DCIM" / "DJI_001" / "DJI_0100.MP4"
    active_wav = card_dir / "DCIM" / "DJI_001" / "DJI_0100.WAV"
    active_lrf = card_dir / "DCIM" / "DJI_001" / "DJI_0100.LRF"
    active_thm = card_dir / "MISC" / "THM" / "DJI_001" / "DJI_0100.THM"
    write_media_file(active_mp4, b"active-mp4-" * 200)
    write_media_file(active_wav, b"active-wav-" * 150)
    write_media_file(active_lrf, b"active-lrf-" * 120)
    write_media_file(active_thm, b"active-thm-" * 100)

    # 2. Orphaned LRF / THM / SCR (parent MP4 already removed from card -> MUST be cleaned)
    orphan_lrf = card_dir / "DCIM" / "DJI_001" / "DJI_0050.LRF"
    orphan_thm = card_dir / "MISC" / "THM" / "DJI_001" / "DJI_0050.THM"
    orphan_scr = card_dir / "MISC" / "THM" / "DJI_001" / "DJI_0050.SCR"
    write_media_file(orphan_lrf, b"orphan-lrf-" * 150)
    write_media_file(orphan_thm, b"orphan-thm-" * 100)
    write_media_file(orphan_scr, b"orphan-scr-" * 100)

    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)])
    pscan = scanner.scan_lowres_previews(str(card_dir))
    assert pscan["orphaned_count"] == 3
    assert pscan["cleanable_count"] == 3

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}
    resp = client.post("/api/actions/clean-previews", json={"card_path": str(card_dir)}, headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["result"]["deleted_count"] == 3

    assert not orphan_lrf.exists()
    assert not orphan_thm.exists()
    assert not orphan_scr.exists()
    assert active_mp4.exists()
    assert active_wav.exists()
    assert active_lrf.exists()
    assert active_thm.exists()


def test_volume_detector_fast_poll_avoids_recursing_ready_drives(monkeypatch):
    svc = volume_detector.VolumeDetectorService()
    key = database.normalize_abs_key("E:\\")
    svc.known_drives[key] = {
        "mountpoint": "E:\\",
        "device": "E:\\",
        "label": "OsmoNano",
        "volume_serial": 12345,
        "is_removable": True,
        "has_dcim": True,
        "ready": True,
        "total_bytes": 100000,
        "used_bytes": 50000,
        "free_bytes": 50000,
        "percent_used": 50.0,
    }

    class FakePart:
        mountpoint = "E:\\"
        fstype = "exFAT"
        opts = "rw,removable"

    class FakeUsage:
        total = 100000
        used = 50000
        free = 50000
        percent = 50.0

    monkeypatch.setattr(svc, "_snapshot_partitions", lambda: {key: FakePart()})
    monkeypatch.setattr(volume_detector, "is_system_drive", lambda p: False)
    monkeypatch.setattr(volume_detector, "is_drive_local_backup", lambda p: False)
    monkeypatch.setattr(volume_detector, "get_volume_serial", lambda p: 12345)
    monkeypatch.setattr(volume_detector.psutil, "disk_usage", lambda p: FakeUsage())

    def forbid_call(*args, **kwargs):
        raise AssertionError("Should not re-walk DCIM or query storage property on ready drive")

    monkeypatch.setattr(volume_detector, "check_has_camera_structure", forbid_call)
    monkeypatch.setattr(volume_detector, "_query_windows_storage_device", forbid_call)

    svc._poll_once()

    # Paused drive should skip disk_usage and serial checks completely
    svc.pause_drive("E:\\")
    monkeypatch.setattr(volume_detector.psutil, "disk_usage", forbid_call)
    svc._poll_once()
